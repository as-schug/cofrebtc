"""O serviço: vende chaves com data marcada e revela as privadas no bloco escolhido.

Ciclo de um pedido:
  1. aguardando  — o cliente escolheu o bloco N e recebeu a cobrança.
  2. pago        — pagamento visto antes do bloco N; o cliente recebe o recibo
                   (chave pública + promessa assinada).
  3. publicado   — quando o bloco N existe, a chave privada sai no arquivo do
                   bloco e o resumo desse arquivo vai para um OP_RETURN.
  Outros: expirado (não pagou a tempo), pago_tarde (pagou depois do bloco N:
  não recebe recibo e precisa de reembolso manual).

O serviço CONHECE as chaves privadas desde o início. Quem usa sabe disso e
combina a chave com um segredo próprio (ver chaves.combinar).
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Mapping, Optional

from . import chaves, fila
from .cadeia import Cadeia
from .pagamentos import FormaDePagamento

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    id TEXT PRIMARY KEY,
    bloco INTEGER NOT NULL,
    forma TEXT NOT NULL,
    cobranca_id TEXT NOT NULL,
    cobranca TEXT NOT NULL,
    sats INTEGER NOT NULL,
    estado TEXT NOT NULL,
    criado INTEGER NOT NULL,
    expira INTEGER NOT NULL,
    pago_em INTEGER,
    na_cadeia INTEGER NOT NULL DEFAULT 0,
    elo_chave INTEGER
);
CREATE INDEX IF NOT EXISTS pedidos_bloco ON pedidos (bloco, estado);
CREATE TABLE IF NOT EXISTS publicacoes (
    bloco INTEGER PRIMARY KEY,
    arquivo TEXT NOT NULL,
    quantidade INTEGER NOT NULL,
    resumo TEXT NOT NULL,
    txid TEXT,
    criado INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fila (
    seq INTEGER PRIMARY KEY,
    bloco INTEGER NOT NULL,
    txid TEXT NOT NULL,
    vout INTEGER NOT NULL,
    hex TEXT NOT NULL,
    altura INTEGER,
    criado INTEGER NOT NULL,
    tipo TEXT NOT NULL DEFAULT 'publicacao'
);
"""


class ErroPedido(ValueError):
    pass


def carregar_mestre(caminho: Path) -> bytes:
    """Lê o segredo mestre; cria um novo se o arquivo não existe.

    Perder este arquivo = não conseguir publicar as chaves já vendidas.
    """
    if caminho.exists():
        mestre = bytes.fromhex(caminho.read_text(encoding="utf-8").strip())
        if len(mestre) != 32:
            raise ValueError(f"{caminho}: o segredo mestre deve ter 32 bytes")
        return mestre
    caminho.parent.mkdir(parents=True, exist_ok=True)
    mestre = secrets.token_bytes(32)
    caminho.write_text(mestre.hex() + "\n", encoding="utf-8")
    return mestre


def conectar(caminho: str) -> sqlite3.Connection:
    db = sqlite3.connect(caminho, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(ESQUEMA)
    # Bancos criados por versões anteriores: acrescenta as colunas novas.
    for tabela, coluna, tipo in (("pedidos", "na_cadeia", "INTEGER NOT NULL DEFAULT 0"),
                                 ("pedidos", "elo_chave", "INTEGER"),
                                 ("fila", "tipo", "TEXT NOT NULL DEFAULT 'publicacao'")):
        if coluna not in {r[1] for r in db.execute(f"PRAGMA table_info({tabela})")}:
            db.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {tipo}")
    db.commit()
    return db


class Cofre:
    def __init__(self, db: sqlite3.Connection, mestre: bytes, cadeia: Cadeia,
                 formas: Mapping[str, FormaDePagamento], preco_sats: int,
                 margem_blocos: int = 6, horizonte_blocos: int = 52_560, validade_s: int = 3600,
                 taxa_cadeia_sats: Optional[int] = 2000,
                 relogio: Callable[[], float] = time.time) -> None:
        if preco_sats <= 0:
            raise ValueError("o preço deve ser positivo")
        self.db = db
        self.mestre = mestre
        self.cadeia = cadeia
        self.formas = dict(formas)
        self.preco_sats = preco_sats
        self.margem_blocos = margem_blocos        # bloco N precisa estar pelo menos isso à frente
        self.horizonte_blocos = horizonte_blocos  # e no máximo isso (52.560 ≈ 1 ano)
        self.validade_s = validade_s
        self.taxa_cadeia_sats = taxa_cadeia_sats  # adicional para gravar a chave na cadeia; None = sem a opção
        self.relogio = relogio
        self._xonly = chaves.secp.xonly(chaves.chave_do_servico(mestre))
        self.servico = self._xonly.hex()
        self._trava = threading.RLock()

    # ---------- consultas ----------

    def info(self) -> dict:
        altura = self.cadeia.altura()
        return {"servico": self.servico, "altura": altura, "preco_sats": self.preco_sats,
                "formas": sorted(self.formas), "bloco_minimo": altura + self.margem_blocos,
                "bloco_maximo": altura + self.horizonte_blocos, "versao": chaves.VERSAO,
                "taxa_cadeia_sats": self.taxa_cadeia_sats, "fila": self._info_fila()}

    def _info_fila(self) -> dict:
        d = {"endereco": self.cadeia.endereco_fila(), "script": fila.script_fila(self._xonly)}
        with self._trava:
            row = self.db.execute("SELECT txid, altura FROM fila WHERE seq = 0").fetchone()
        if row:
            d.update(inicio=row["txid"], inicio_altura=row["altura"])
        return d

    def _linha(self, pid: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM pedidos WHERE id = ?", (pid,)).fetchone()
        if row is None:
            raise KeyError(pid)
        return row

    def _publico(self, row: sqlite3.Row) -> dict:
        d = {"id": row["id"], "bloco": row["bloco"], "forma": row["forma"], "cobranca": row["cobranca"],
             "sats": row["sats"], "estado": row["estado"], "expira": row["expira"],
             "na_cadeia": bool(row["na_cadeia"])}
        if row["estado"] in ("pago", "publicado"):
            d["recibo"] = chaves.recibo(self.mestre, row["bloco"], bytes.fromhex(row["id"]), bool(row["na_cadeia"]))
        if row["elo_chave"] is not None:
            elo = self.db.execute("SELECT seq, txid, altura FROM fila WHERE seq = ?", (row["elo_chave"],)).fetchone()
            d["chave_na_cadeia"] = {"seq": elo["seq"], "txid": elo["txid"], "altura": elo["altura"]}
        if row["estado"] == "publicado":
            d["publicacao"] = f"/api/blocos/{row['bloco']}"
        if row["estado"] == "pago_tarde":
            d["aviso"] = "pago depois do bloco escolhido: sem recibo; peça o reembolso"
        return d

    def pedido(self, pid: str) -> dict:
        with self._trava:
            self._atualizar(self._linha(pid), self.cadeia.altura())
            return self._publico(self._linha(pid))

    # ---------- pedidos ----------

    def criar_pedido(self, bloco: int, forma: str, na_cadeia: bool = False) -> dict:
        if forma not in self.formas:
            raise ErroPedido(f"forma de pagamento desconhecida: {forma}")
        if not isinstance(na_cadeia, bool):
            raise ErroPedido("na_cadeia deve ser true ou false")
        if na_cadeia and self.taxa_cadeia_sats is None:
            raise ErroPedido("este serviço não oferece gravar a chave na blockchain")
        sats = self.preco_sats + (self.taxa_cadeia_sats if na_cadeia else 0)
        altura = self.cadeia.altura()
        if not isinstance(bloco, int) or bloco < altura + self.margem_blocos:
            raise ErroPedido(f"o bloco precisa ser pelo menos {altura + self.margem_blocos}")
        if bloco > altura + self.horizonte_blocos:
            raise ErroPedido(f"o bloco pode ser no máximo {altura + self.horizonte_blocos}")
        pid = secrets.token_bytes(chaves.TAM_ID).hex()
        cob = self.formas[forma].cobrar(sats, f"cofrebtc bloco {bloco} pedido {pid[:8]}", self.validade_s)
        agora = int(self.relogio())
        with self._trava:
            self.db.execute("INSERT INTO pedidos (id, bloco, forma, cobranca_id, cobranca, sats, estado, criado, expira,"
                            " na_cadeia) VALUES (?, ?, ?, ?, ?, ?, 'aguardando', ?, ?, ?)",
                            (pid, bloco, forma, cob.id, cob.texto, sats, agora, agora + self.validade_s,
                             int(na_cadeia)))
            self.db.commit()
            return self._publico(self._linha(pid))

    def _atualizar(self, row: sqlite3.Row, altura: int) -> None:
        """Confere o pagamento de um pedido que ainda espera."""
        if row["estado"] not in ("aguardando", "expirado") or row["forma"] not in self.formas:
            return  # forma de pagamento desligada nesta execução: confere quando voltar
        recebido = self.formas[row["forma"]].recebido(row["cobranca_id"])
        if recebido >= row["sats"]:
            # Pago com o bloco N já existindo: a chave pode já ter sido revelada.
            estado = "pago" if altura < row["bloco"] else "pago_tarde"
            self.db.execute("UPDATE pedidos SET estado = ?, pago_em = ? WHERE id = ?",
                            (estado, int(self.relogio()), row["id"]))
        elif row["estado"] == "aguardando" and (self.relogio() > row["expira"] or altura >= row["bloco"]):
            self.db.execute("UPDATE pedidos SET estado = 'expirado' WHERE id = ?", (row["id"],))
        self.db.commit()

    # ---------- publicação ----------

    def tick(self) -> list[int]:
        """Confere pagamentos e publica os blocos que já chegaram. Devolve os publicados."""
        with self._trava:
            altura = self.cadeia.altura()  # uma leitura só: pagamento e publicação usam a mesma
            self._cuidar_da_fila()
            # Pagamentos on-chain ainda podem chegar depois de a cobrança vencer; olha até
            # o bloco passar para marcar pago_tarde (e avisar do reembolso).
            for row in self.db.execute("SELECT * FROM pedidos WHERE estado = 'aguardando'"
                                       " OR (estado = 'expirado' AND bloco + 144 > ?)", (altura,)).fetchall():
                self._atualizar(row, altura)
            feitos = []
            for (bloco,) in self.db.execute(
                    "SELECT DISTINCT bloco FROM pedidos WHERE estado = 'pago' AND bloco <= ? ORDER BY bloco",
                    (altura,)).fetchall():
                self._publicar(bloco)
                feitos.append(bloco)
            for row in self.db.execute("SELECT bloco, arquivo FROM publicacoes WHERE txid IS NULL").fetchall():
                self._ancorar(row["bloco"], json.loads(row["arquivo"]))
            self._gravar_chaves()
            return feitos

    def _gravar_chaves(self) -> None:
        """Um elo CBC2 por chave de pedido que pediu a gravação, depois do elo da publicação."""
        for row in self.db.execute(
                "SELECT p.id, p.bloco FROM pedidos p JOIN publicacoes b ON b.bloco = p.bloco"
                " WHERE p.estado = 'publicado' AND p.na_cadeia = 1 AND p.elo_chave IS NULL"
                " AND b.txid IS NOT NULL ORDER BY p.bloco, p.id").fetchall():
            ultimo = self._ultimo_elo()
            k = chaves.chave_privada(self.mestre, row["bloco"], bytes.fromhex(row["id"]))
            marca = fila.MarcaChave(fila.servico_id(self._xonly), ultimo["seq"] + 1, row["bloco"], k)
            if not self._novo_elo(marca, (ultimo["txid"], ultimo["vout"]), "chave"):
                return  # sem saldo ou nó fora do ar: continua no próximo tick
            self.db.execute("UPDATE pedidos SET elo_chave = ? WHERE id = ?", (marca.seq, row["id"]))
            self.db.commit()

    def _publicar(self, bloco: int) -> None:
        if self.db.execute("SELECT 1 FROM publicacoes WHERE bloco = ?", (bloco,)).fetchone():
            # Só acontece se a cadeia "voltou" (reorganização) depois da publicação: o
            # arquivo já saiu sem esses pedidos, então eles viram reembolso.
            self.db.execute("UPDATE pedidos SET estado = 'pago_tarde' WHERE bloco = ? AND estado = 'pago'", (bloco,))
            self.db.commit()
            return
        ids = [r["id"] for r in self.db.execute(
            "SELECT id FROM pedidos WHERE bloco = ? AND estado = 'pago'", (bloco,)).fetchall()]
        arq = chaves.arquivo_publicacao(self.mestre, bloco, [bytes.fromhex(i) for i in ids])
        # Primeiro grava o arquivo (é o que revela as chaves); a marca na cadeia vem depois
        # e é tentada de novo a cada tick se falhar (sem saldo, nó fora do ar...).
        self.db.execute("INSERT INTO publicacoes (bloco, arquivo, quantidade, resumo, criado) VALUES (?, ?, ?, ?, ?)",
                        (bloco, chaves.json_canonico(arq), len(ids), arq["resumo"], int(self.relogio())))
        self.db.executemany("UPDATE pedidos SET estado = 'publicado' WHERE id = ?", [(i,) for i in ids])
        self.db.commit()
        self._ancorar(bloco, arq)

    # ---------- fila na cadeia ----------

    def _ultimo_elo(self) -> Optional[sqlite3.Row]:
        return self.db.execute("SELECT * FROM fila ORDER BY seq DESC LIMIT 1").fetchone()

    def _novo_elo(self, marca, fio: Optional[tuple[str, int]], tipo: str = "publicacao") -> Optional[str]:
        """Monta e assina o elo, grava ANTES de transmitir (se cair no meio, o próximo tick
        retransmite o mesmo elo em vez de criar um segundo que gaste o mesmo fio)."""
        try:
            hex_tx, txid, vout = self.cadeia.montar(marca.codificar(), fio)
        except Exception:  # noqa: BLE001 — sem saldo, nó fora do ar...: tenta no próximo tick
            return None
        self.db.execute("INSERT INTO fila (seq, bloco, txid, vout, hex, criado, tipo) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (marca.seq, marca.bloco, txid, vout, hex_tx, int(self.relogio()), tipo))
        self.db.commit()
        self._transmitir(hex_tx)
        return txid

    def _transmitir(self, hex_tx: str) -> None:
        try:
            self.cadeia.transmitir(hex_tx)
        except Exception:  # noqa: BLE001
            pass

    def _cuidar_da_fila(self) -> None:
        """Começa a fila se preciso, anota confirmações e retransmite elos pendentes."""
        if self._ultimo_elo() is None:
            self._novo_elo(fila.marca_inicio(self._xonly), None)
        for row in self.db.execute("SELECT * FROM fila WHERE altura IS NULL ORDER BY seq").fetchall():
            b = self._bloco_da_tx(row["txid"])
            if b:
                self.db.execute("UPDATE fila SET altura = ? WHERE seq = ?", (b["altura"], row["seq"]))
                self.db.commit()
            else:
                self._transmitir(row["hex"])

    def _ancorar(self, bloco: int, arq: dict) -> None:
        ultimo = self._ultimo_elo()
        if ultimo is None:
            return  # a fila ainda não começou: tenta no próximo tick
        marca = fila.Marca(fila.servico_id(self._xonly), ultimo["seq"] + 1, bloco, len(arq["chaves"]),
                           bytes.fromhex(arq["resumo"]))
        txid = self._novo_elo(marca, (ultimo["txid"], ultimo["vout"]))
        if txid:
            self.db.execute("UPDATE publicacoes SET txid = ? WHERE bloco = ?", (txid, bloco))
            self.db.commit()

    def publicacao(self, bloco: int) -> Optional[dict]:
        with self._trava:
            row = self.db.execute("SELECT * FROM publicacoes WHERE bloco = ?", (bloco,)).fetchone()
            if row is None:
                return None
            d = json.loads(row["arquivo"])
            seq = self.db.execute("SELECT seq FROM fila WHERE txid = ?", (row["txid"],)).fetchone()
            d["ancora"] = {"txid": row["txid"], "seq": seq[0] if seq else None,
                           **(self._bloco_da_tx(row["txid"]) or {})}
            # Fora do conteúdo assinado: onde estão as chaves que também foram para a cadeia.
            d["chaves_na_cadeia"] = [
                {"pedido": r["id"], "seq": r["seq"], "txid": r["txid"]}
                for r in self.db.execute("SELECT p.id, f.seq, f.txid FROM pedidos p JOIN fila f ON f.seq = p.elo_chave"
                                         " WHERE p.bloco = ? ORDER BY f.seq", (bloco,))]
            return d

    def _bloco_da_tx(self, txid: Optional[str]) -> Optional[dict]:
        if not txid:
            return None
        try:
            return self.cadeia.bloco_da_tx(txid)
        except Exception:  # noqa: BLE001
            return None

    def elos(self) -> list[dict]:
        with self._trava:
            return [{"seq": r["seq"], "bloco": r["bloco"], "txid": r["txid"], "altura": r["altura"],
                     "tipo": "inicio" if r["seq"] == 0 else r["tipo"]}
                    for r in self.db.execute("SELECT * FROM fila ORDER BY seq DESC LIMIT 100")]

    def publicacoes(self) -> list[dict]:
        with self._trava:
            linhas = self.db.execute("SELECT p.*, f.seq FROM publicacoes p LEFT JOIN fila f ON f.txid = p.txid"
                                     " ORDER BY p.bloco DESC LIMIT 100").fetchall()
            elos_chave: dict[int, list[int]] = {}
            for r in self.db.execute("SELECT bloco, elo_chave FROM pedidos WHERE elo_chave IS NOT NULL"
                                     " ORDER BY elo_chave"):
                elos_chave.setdefault(r["bloco"], []).append(r["elo_chave"])
            return [{"bloco": r["bloco"], "quantidade": r["quantidade"], "resumo": r["resumo"], "txid": r["txid"],
                     "seq": r["seq"], "elos_chave": elos_chave.get(r["bloco"], [])} for r in linhas]
