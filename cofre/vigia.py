"""Vigia: segue a fila de publicações de um serviço na blockchain e dá alertas.

    python -m cofre.vigia --servidor URL --bitcoin-pasta PASTA --estado vigia.json \
        [--servico HEX] [--recibo recibo.json ...] [--espelho URL ...] [--uma-vez]

Bloco a bloco, ele:
  - acha o início da fila (seq 0) e depois cada transação que gasta o fio atual;
  - confere a marca (id do serviço, seq seguinte) e se o elo saiu DEPOIS do bloco
    prometido (antes = chave revelada cedo);
  - baixa o arquivo do bloco (do servidor ou de espelhos) e confere assinatura,
    chaves e resumo contra a marca;
  - lê as chaves gravadas na própria blockchain (elos CBC2), para quem pediu essa opção;
  - para os recibos que você pediu para vigiar, avisa quando a chave sai (no arquivo ou
    na blockchain), quando o bloco passou sem ela (calote) e quando a chave prometida na
    blockchain não foi gravada;
  - avisa de marcas com o id do serviço que não fazem parte da fila (falsificações).

Precisa de um bitcoind (v25+) que responda getblock com verbosidade 3. Não trata
reorganizações da cadeia: use uma margem de confirmações no --atraso.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import chaves, fila, secp
from .cadeia import elo_da_tx
from .nos import BitcoinRPC, conectar_no


@dataclass
class Evento:
    tipo: str   # elo, chave_na_cadeia, arquivo_ok, recibo_ok |
    #             alerta_cedo, alerta_arquivo, alerta_calote, alerta_cadeia, alerta_falsa, alerta_fila
    texto: str
    dados: dict = field(default_factory=dict)

    @property
    def alerta(self) -> bool:
        return self.tipo.startswith("alerta")


def _estado_novo(servico: str, altura: int) -> dict:
    return {"servico": servico, "altura": altura, "seq": -1, "fio": None, "quebrada": False,
            "elos": [], "pendentes": [], "recibos": {}, "chaves_cadeia": {}}


class Vigia:
    def __init__(self, rpc: BitcoinRPC, servico: str, baixar: Callable[[int], Optional[dict]],
                 estado: Optional[dict] = None, desde: int = 0, tolerancia: int = 6, atraso: int = 0) -> None:
        self.rpc = rpc
        self.servico = servico
        self.xonly = bytes.fromhex(servico)
        secp.ponto_xonly(self.xonly)  # valida a chave
        self.id = fila.servico_id(self.xonly)
        self.script = fila.script_fila(self.xonly)
        self.baixar = baixar
        self.tolerancia = tolerancia  # blocos depois do prometido até considerar calote
        self.atraso = atraso          # confirmações antes de olhar um bloco
        self.e = estado or _estado_novo(servico, desde - 1)
        if self.e["servico"] != servico:
            raise ValueError("o estado gravado é de outro serviço")
        self.e.setdefault("chaves_cadeia", {})  # estados gravados por versões anteriores

    # ---------- recibos ----------

    def vigiar_recibo(self, recibo: dict) -> None:
        chaves.conferir_recibo(recibo, self.servico)
        self.e["recibos"].setdefault(recibo["pedido"], {"bloco": recibo["bloco"],
                                                        "chave_publica": recibo["chave_publica"],
                                                        "estado": "esperando",
                                                        "na_cadeia": bool(recibo.get("na_cadeia")),
                                                        "cadeia": None})

    # ---------- passo ----------

    def passo(self) -> list[Evento]:
        ev: list[Evento] = []
        topo = self.rpc.getblockcount() - self.atraso
        while self.e["altura"] < topo:
            h = self.e["altura"] + 1
            bloco = self.rpc.getblock(self.rpc.getblockhash(h), 3)
            for tx in bloco["tx"][1:]:  # a primeira é a coinbase
                self._olhar(tx, h, ev)
            self.e["altura"] = h
        self._recibos_pela_cadeia(ev)
        self._conferir_arquivos(ev)
        self._calotes(topo, ev)
        return ev

    def _olhar(self, tx: dict, h: int, ev: list[Evento]) -> None:
        fio = tuple(self.e["fio"]) if self.e["fio"] else None
        gasta_fio = fio is not None and any((i.get("txid"), i.get("vout")) == fio for i in tx["vin"])
        elo = elo_da_tx(tx, self.script, h)
        nosso = elo is not None and elo.marca.servico_id == self.id
        if gasta_fio:
            if not nosso:
                self.e.update(fio=None, quebrada=True)
                ev.append(Evento("alerta_fila", f"o fio da fila foi gasto sem marca válida (tx {tx['txid']}): "
                                                "fila interrompida", {"txid": tx["txid"], "altura": h}))
                return
            if elo.marca.seq != self.e["seq"] + 1:
                ev.append(Evento("alerta_fila", f"elo com seq {elo.marca.seq}, esperado {self.e['seq'] + 1}",
                                 {"txid": tx["txid"]}))
            self._aceitar(elo, ev)
        elif nosso and self.e["seq"] == -1 and elo.marca.inicio and elo.gasta:
            self._aceitar(elo, ev)  # início da fila: gasta do endereço da fila, então é do serviço
        elif nosso:
            ev.append(Evento("alerta_falsa", f"marca com o id do serviço fora da fila (tx {tx['txid']}, "
                                             f"bloco {h}): ignore", {"txid": tx["txid"], "altura": h}))

    def _aceitar(self, elo, ev: list[Evento]) -> None:
        m = elo.marca
        self.e["seq"] = m.seq
        self.e["fio"] = list(elo.fio) if elo.fio else None
        if isinstance(m, fila.MarcaChave):
            self._aceitar_chave(elo, ev)
            return
        reg = {"seq": m.seq, "bloco": m.bloco, "quantidade": m.quantidade, "resumo": m.resumo.hex(),
               "txid": elo.txid, "altura": elo.altura}
        self.e["elos"] = (self.e["elos"] + [reg])[-500:]
        if m.inicio:
            ev.append(Evento("elo", f"início da fila no bloco {elo.altura} (tx {elo.txid})", reg))
        else:
            ev.append(Evento("elo", f"elo {m.seq}: bloco {m.bloco}, {m.quantidade} chave(s), "
                                    f"confirmado no bloco {elo.altura}", reg))
            if elo.altura <= m.bloco:
                ev.append(Evento("alerta_cedo", f"chaves do bloco {m.bloco} gravadas no bloco {elo.altura}: "
                                                "reveladas ANTES da hora", reg))
            self.e["pendentes"].append({**reg, "avisado": False})
        if elo.fio is None:
            self.e["quebrada"] = True
            ev.append(Evento("alerta_fila", f"elo {m.seq} não deixou fio na saída 0: fila encerrada", reg))

    def _aceitar_chave(self, elo, ev: list[Evento]) -> None:
        m = elo.marca
        pub = m.chave_publica.hex()
        reg = {"seq": m.seq, "bloco": m.bloco, "tipo": "chave", "chave_publica": pub,
               "txid": elo.txid, "altura": elo.altura}
        self.e["elos"] = (self.e["elos"] + [reg])[-500:]
        self.e["chaves_cadeia"][pub] = reg
        ev.append(Evento("chave_na_cadeia", f"elo {m.seq}: chave do bloco {m.bloco} gravada na blockchain "
                                            f"no bloco {elo.altura}", reg))
        if elo.altura <= m.bloco:
            ev.append(Evento("alerta_cedo", f"chave do bloco {m.bloco} gravada no bloco {elo.altura}: "
                                            "revelada ANTES da hora", reg))
        if elo.fio is None:
            self.e["quebrada"] = True
            ev.append(Evento("alerta_fila", f"elo {m.seq} não deixou fio na saída 0: fila encerrada", reg))

    def _recibos_pela_cadeia(self, ev: list[Evento]) -> None:
        """Recibos cuja chave apareceu gravada na blockchain (não depende do arquivo do site)."""
        for pedido, r in self.e["recibos"].items():
            if r.get("cadeia") == "ok":
                continue
            reg = self.e["chaves_cadeia"].get(r["chave_publica"])
            if reg is None:
                continue
            atrasada = r.get("cadeia") == "faltando"
            r["cadeia"] = "ok"
            if r["estado"] != "ok" or atrasada:
                tarde = r["estado"] == "calote" or atrasada
                r["estado"] = "ok"
                ev.append(Evento("recibo_ok", f"pedido {pedido[:8]}…: chave lida da blockchain (elo {reg['seq']}, "
                                              f"bloco {reg['altura']})" + (" (com atraso)" if tarde else ""),
                                 {"pedido": pedido, "bloco": r["bloco"], "seq": reg["seq"]}))

    def _conferir_arquivos(self, ev: list[Evento]) -> None:
        restantes = []
        for p in self.e["pendentes"]:
            try:
                arq = self.baixar(p["bloco"])
            except Exception:  # noqa: BLE001
                arq = None
            if arq is None:
                if not p["avisado"]:
                    ev.append(Evento("alerta_arquivo", f"arquivo do bloco {p['bloco']} indisponível; tento de novo",
                                     p))
                    p["avisado"] = True
                restantes.append(p)
                continue
            try:
                resumo = chaves.conferir_publicacao(arq, self.servico)
                if resumo.hex() != p["resumo"] or len(arq["chaves"]) != p["quantidade"]:
                    raise ValueError("resumo ou quantidade diferente da marca na cadeia")
            except (ValueError, KeyError) as e:
                if not p["avisado"]:
                    ev.append(Evento("alerta_arquivo", f"arquivo do bloco {p['bloco']} inválido: {e}", p))
                    p["avisado"] = True
                restantes.append(p)
                continue
            ev.append(Evento("arquivo_ok", f"bloco {p['bloco']}: arquivo confere com a marca "
                                           f"({len(arq['chaves'])} chave(s))", {"bloco": p["bloco"]}))
            self._recibos_do_bloco(p["bloco"], arq, ev)
        self.e["pendentes"] = restantes

    def _recibos_do_bloco(self, bloco: int, arq: dict, ev: list[Evento]) -> None:
        for pedido, r in self.e["recibos"].items():
            if r["bloco"] != bloco or r["estado"] == "ok":
                continue
            k = chaves.privada_do_pedido(arq, pedido)
            if k is not None and secp.publica(k).hex() == r["chave_publica"]:
                tarde = r["estado"] == "calote"
                r["estado"] = "ok"
                ev.append(Evento("recibo_ok", f"pedido {pedido[:8]}…: chave revelada no bloco {bloco}"
                                 + (" (com atraso)" if tarde else ""), {"pedido": pedido, "bloco": bloco}))
            elif r["estado"] != "calote":
                r["estado"] = "calote"
                ev.append(Evento("alerta_calote", f"pedido {pedido[:8]}…: a publicação do bloco {bloco} saiu "
                                                  "SEM a chave dele", {"pedido": pedido, "bloco": bloco}))

    def _calotes(self, topo: int, ev: list[Evento]) -> None:
        for pedido, r in self.e["recibos"].items():
            if r.get("na_cadeia") and r.get("cadeia") is None and topo >= r["bloco"] + self.tolerancia:
                r["cadeia"] = "faltando"
                ev.append(Evento("alerta_cadeia", f"pedido {pedido[:8]}…: o recibo promete a chave gravada na "
                                                  f"blockchain e ela não apareceu até o bloco {topo}",
                                 {"pedido": pedido, "bloco": r["bloco"]}))
            if r["estado"] == "esperando" and topo >= r["bloco"] + self.tolerancia:
                r["estado"] = "calote"
                ev.append(Evento("alerta_calote", f"pedido {pedido[:8]}…: bloco {r['bloco']} passou há "
                                                  f"{topo - r['bloco']} blocos e a chave não saiu",
                                 {"pedido": pedido, "bloco": r["bloco"]}))


# ---------------- linha de comando ----------------

def _get(url: str) -> Optional[dict]:
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def baixador(fontes: list[str]) -> Callable[[int], Optional[dict]]:
    def baixar(bloco: int) -> Optional[dict]:
        for f in fontes:
            try:
                arq = _get(f"{f.rstrip('/')}/api/blocos/{bloco}")
            except Exception:  # noqa: BLE001 — tenta o próximo espelho
                continue
            if arq is not None:
                return arq
        return None
    return baixar


def gravar_estado(caminho: Path, estado: dict) -> None:
    tmp = caminho.with_suffix(caminho.suffix + ".tmp")
    tmp.write_text(json.dumps(estado, indent=1), encoding="utf-8")
    os.replace(tmp, caminho)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="vigia da fila de publicações do cofrebtc")
    ap.add_argument("--servidor", required=True, help="URL do serviço (arquivos e descoberta)")
    ap.add_argument("--espelho", action="append", default=[], help="outra fonte dos arquivos")
    ap.add_argument("--bitcoin-pasta", required=True)
    ap.add_argument("--rede", default="regtest", choices=["regtest", "signet", "testnet4", "test", "main"])
    ap.add_argument("--rpc-porta", type=int, help="padrão: a porta da rede escolhida")
    ap.add_argument("--estado", default="vigia.json")
    ap.add_argument("--servico", help="chave do serviço (x-only, hex); sem ela, confia na que o servidor informar")
    ap.add_argument("--recibo", action="append", default=[], help="recibo para vigiar")
    ap.add_argument("--desde", type=int, help="altura onde começar a procurar o início da fila")
    ap.add_argument("--tolerancia", type=int, default=6)
    ap.add_argument("--atraso", type=int, default=0, help="confirmações antes de olhar um bloco")
    ap.add_argument("--intervalo", type=float, default=5)
    ap.add_argument("--uma-vez", action="store_true")
    a = ap.parse_args(argv)
    for f in (sys.stdout, sys.stderr):
        if hasattr(f, "reconfigure") and (f.encoding or "").lower() != "utf-8":
            f.reconfigure(encoding="utf-8")

    caminho = Path(a.estado)
    estado = json.loads(caminho.read_text(encoding="utf-8")) if caminho.exists() else None
    info = _get(f"{a.servidor.rstrip('/')}/api/info")
    servico = a.servico or (estado or {}).get("servico") or info["servico"]
    if not a.servico and not estado:
        print(f"aviso: usando a chave informada pelo servidor ({servico}); prefira fixá-la com --servico",
              file=sys.stderr)
    desde = a.desde if a.desde is not None else (info.get("fila") or {}).get("inicio_altura")
    if estado is None and desde is None:
        sys.exit("não sei onde a fila começa: informe --desde")

    rpc = conectar_no(a.bitcoin_pasta, a.rede, a.rpc_porta)
    v = Vigia(rpc, servico, baixador([a.servidor] + a.espelho), estado, desde or 0, a.tolerancia, a.atraso)
    for r in a.recibo:
        v.vigiar_recibo(json.loads(Path(r).read_text(encoding="utf-8")))
    while True:
        for e in v.passo():
            print(("[ALERTA] " if e.alerta else "[ok] ") + e.texto, flush=True)
        gravar_estado(caminho, v.e)
        if a.uma_vez:
            return 0
        time.sleep(a.intervalo)


if __name__ == "__main__":
    raise SystemExit(main())
