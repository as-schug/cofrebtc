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

from . import chaves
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
    pago_em INTEGER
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
    return db


class Cofre:
    def __init__(self, db: sqlite3.Connection, mestre: bytes, cadeia: Cadeia,
                 formas: Mapping[str, FormaDePagamento], preco_sats: int,
                 margem_blocos: int = 6, horizonte_blocos: int = 52_560, validade_s: int = 3600,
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
        self.relogio = relogio
        self.servico = chaves.secp.xonly(chaves.chave_do_servico(mestre)).hex()
        self._trava = threading.RLock()

    # ---------- consultas ----------

    def info(self) -> dict:
        altura = self.cadeia.altura()
        return {"servico": self.servico, "altura": altura, "preco_sats": self.preco_sats,
                "formas": sorted(self.formas), "bloco_minimo": altura + self.margem_blocos,
                "bloco_maximo": altura + self.horizonte_blocos, "versao": chaves.VERSAO}

    def _linha(self, pid: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM pedidos WHERE id = ?", (pid,)).fetchone()
        if row is None:
            raise KeyError(pid)
        return row

    def _publico(self, row: sqlite3.Row) -> dict:
        d = {"id": row["id"], "bloco": row["bloco"], "forma": row["forma"], "cobranca": row["cobranca"],
             "sats": row["sats"], "estado": row["estado"], "expira": row["expira"]}
        if row["estado"] in ("pago", "publicado"):
            d["recibo"] = chaves.recibo(self.mestre, row["bloco"], bytes.fromhex(row["id"]))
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

    def criar_pedido(self, bloco: int, forma: str) -> dict:
        if forma not in self.formas:
            raise ErroPedido(f"forma de pagamento desconhecida: {forma}")
        altura = self.cadeia.altura()
        if not isinstance(bloco, int) or bloco < altura + self.margem_blocos:
            raise ErroPedido(f"o bloco precisa ser pelo menos {altura + self.margem_blocos}")
        if bloco > altura + self.horizonte_blocos:
            raise ErroPedido(f"o bloco pode ser no máximo {altura + self.horizonte_blocos}")
        pid = secrets.token_bytes(chaves.TAM_ID).hex()
        cob = self.formas[forma].cobrar(self.preco_sats, f"cofrebtc bloco {bloco} pedido {pid[:8]}",
                                        self.validade_s)
        agora = int(self.relogio())
        with self._trava:
            self.db.execute("INSERT INTO pedidos (id, bloco, forma, cobranca_id, cobranca, sats, estado, criado, expira)"
                            " VALUES (?, ?, ?, ?, ?, ?, 'aguardando', ?, ?)",
                            (pid, bloco, forma, cob.id, cob.texto, self.preco_sats, agora, agora + self.validade_s))
            self.db.commit()
            return self._publico(self._linha(pid))

    def _atualizar(self, row: sqlite3.Row, altura: int) -> None:
        """Confere o pagamento de um pedido que ainda espera."""
        if row["estado"] not in ("aguardando", "expirado"):
            return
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
            return feitos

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

    def _ancorar(self, bloco: int, arq: dict) -> None:
        try:
            txid = self.cadeia.ancorar(chaves.marca(bloco, len(arq["chaves"]), bytes.fromhex(arq["resumo"])))
        except Exception:  # noqa: BLE001 — tenta de novo no próximo tick
            return
        self.db.execute("UPDATE publicacoes SET txid = ? WHERE bloco = ?", (txid, bloco))
        self.db.commit()

    def publicacao(self, bloco: int) -> Optional[dict]:
        with self._trava:
            row = self.db.execute("SELECT * FROM publicacoes WHERE bloco = ?", (bloco,)).fetchone()
            if row is None:
                return None
            d = json.loads(row["arquivo"])
            d["ancora"] = {"txid": row["txid"], **(self._bloco_da_tx(row["txid"]) or {})}
            return d

    def _bloco_da_tx(self, txid: Optional[str]) -> Optional[dict]:
        if not txid:
            return None
        try:
            return self.cadeia.bloco_da_tx(txid)
        except Exception:  # noqa: BLE001
            return None

    def publicacoes(self) -> list[dict]:
        with self._trava:
            return [{"bloco": r["bloco"], "quantidade": r["quantidade"], "resumo": r["resumo"], "txid": r["txid"]}
                    for r in self.db.execute("SELECT * FROM publicacoes ORDER BY bloco DESC LIMIT 100")]
