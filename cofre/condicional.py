"""Pagamento Lightning que só pode ser RECEBIDO depois do bloco N.

A Lightning sozinha sabe dizer "devolva se não for recebido até o bloco T", mas não
"não deixe receber antes do bloco N". O cofre preenche essa lacuna:

  1. Alguém compra uma chave do cofre para o bloco N. O recibo traz, assinado, um
     hash de pagamento H = sha256(preimagem), em que a preimagem sai da chave privada.
  2. Quem vai receber (o "recebedor") cria uma *hold invoice* com o hash H. O nó dele
     aceita o pagamento, mas não consegue concluí-lo: não conhece a preimagem.
  3. Quem paga confere que a invoice usa o H do recibo e que o prazo dela passa do
     bloco N, e paga. O dinheiro fica "pendurado" no caminho.
  4. No bloco N o cofre revela a chave; dela sai a preimagem; o recebedor conclui.
  5. Se o cofre não revelar até o prazo da invoice, o pagamento volta sozinho.

Limites: o dinheiro fica preso em cada canal da rota até o bloco N, por isso os nós
limitam o prazo (o LND recusa rotas acima de ~2016 blocos). Serve para horas ou dias,
não meses. E vale a fragilidade de sempre: o cofre conhece a preimagem desde o início.

    python -m cofre.condicional receber --recibo r.json --sats 5000 --lnd-pasta P --lnd-porta 8081
    python -m cofre.condicional conferir --recibo r.json --invoice lnbcrt... --lnd-pasta P --lnd-porta 8082
    python -m cofre.condicional liberar --recibo r.json --servidor URL --lnd-pasta P --lnd-porta 8081 [--aguardar]
    python -m cofre.condicional estado --recibo r.json --lnd-pasta P --lnd-porta 8081
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from . import chaves, secp
from .nos import REDES, ErroLnd, LndREST, conectar_no

MARGEM_PADRAO = 40   # blocos entre o bloco N e o prazo da invoice
MARGEM_MINIMA = 12   # o LND cancela HTLCs pendurados alguns blocos antes do prazo
CLTV_MINIMO_LND = 25  # o LND recusa invoices com prazo final menor que isso


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


# ---------------- lado de quem recebe ----------------

def criar_invoice(lnd: LndREST, recibo: dict, sats: int, altura: int, margem: int = MARGEM_PADRAO,
                  validade_s: int = 3600, descricao: str = "") -> dict:
    """Hold invoice com o hash do recibo, com prazo que passa do bloco N."""
    chaves.conferir_recibo(recibo)
    h = chaves.conferir_hash_pagamento(recibo)
    if altura >= recibo["bloco"]:
        raise ValueError("o bloco do recibo já chegou: não faz sentido travar o recebimento")
    if margem < MARGEM_MINIMA:
        raise ValueError(f"margem mínima: {MARGEM_MINIMA} blocos")
    cltv = max(recibo["bloco"] - altura + margem, CLTV_MINIMO_LND)
    r = lnd.post("/v2/invoices/hodl", {
        "hash": _b64(h), "value": str(sats), "cltv_expiry": str(cltv), "expiry": str(validade_s),
        "memo": descricao or f"recebível só depois do bloco {recibo['bloco']} (cofrebtc)"})
    return {"invoice": r["payment_request"], "hash": h.hex(), "bloco": recibo["bloco"],
            "cltv_expiry": cltv, "prazo_aproximado": altura + cltv}


def estado(lnd: LndREST, h: bytes) -> str:
    """OPEN (esperando pagamento), ACCEPTED (pago e pendurado), SETTLED ou CANCELED."""
    return lnd.get(f"/v1/invoice/{h.hex()}").get("state", "OPEN")


def liberar(lnd: LndREST, recibo: dict, privada: int) -> None:
    """Conclui o recebimento com a preimagem que sai da chave revelada."""
    if secp.publica(privada).hex() != recibo["chave_publica"]:
        raise ValueError("a chave revelada não corresponde à do recibo")
    pre = chaves.preimagem(privada)
    if hashlib.sha256(pre).hexdigest() != recibo["hash_pagamento"]:
        # A chave é a certa mas o hash assinado não bate: o cofre mentiu no recibo.
        raise ValueError("a preimagem da chave revelada não bate com o hash assinado no recibo: "
                         "guarde o recibo como prova")
    lnd.post("/v2/invoices/settle", {"preimage": _b64(pre)})


# ---------------- lado de quem paga ----------------

def conferir_invoice(lnd: LndREST, recibo: dict, invoice: str, altura: int,
                     margem_minima: int = MARGEM_MINIMA) -> dict:
    """Antes de pagar: a invoice usa o hash do recibo e o prazo dela passa do bloco N?"""
    chaves.conferir_recibo(recibo)
    h = chaves.conferir_hash_pagamento(recibo)
    d = lnd.get(f"/v1/payreq/{invoice}")
    if d["payment_hash"] != h.hex():
        raise ValueError("a invoice NÃO usa o hash do recibo: o recebedor poderia receber a qualquer hora")
    prazo = altura + int(d["cltv_expiry"])
    if prazo < recibo["bloco"] + margem_minima:
        raise ValueError(f"o prazo da invoice (bloco ~{prazo}) é curto demais para o bloco {recibo['bloco']}: "
                         "o pagamento voltaria antes da liberação")
    return {"sats": int(d.get("num_satoshis", 0)), "bloco": recibo["bloco"], "prazo_aproximado": prazo,
            "destino": d.get("destination")}


# ---------------- obter a chave revelada ----------------

def chave_revelada(recibo: dict, servidor: Optional[str], rpc=None) -> Optional[int]:
    """Do arquivo do servidor ou, se o recibo prometeu, da blockchain."""
    from .cliente import chave_da_cadeia, publicacao_conferida

    k = None
    if servidor:
        try:
            arq = publicacao_conferida(servidor, recibo["bloco"], recibo["servico"], rpc)
            k = chaves.privada_do_pedido(arq, recibo["pedido"])
        except (SystemExit, OSError):
            k = None
    if k is None and rpc is not None and recibo.get("na_cadeia"):
        k = chave_da_cadeia(rpc, bytes.fromhex(recibo["chave_publica"]), recibo["bloco"] + 1)
    return k


def aguardar_e_liberar(lnd: LndREST, recibo: dict, obter: Callable[[], Optional[int]],
                       intervalo: float = 5, limite_s: float = 0) -> bool:
    inicio = time.time()
    while True:
        k = obter()
        if k is not None:
            liberar(lnd, recibo, k)
            return True
        if limite_s and time.time() - inicio > limite_s:
            return False
        time.sleep(intervalo)


# ---------------- linha de comando ----------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="pagamento Lightning recebível só depois do bloco N")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for nome in ("receber", "conferir", "liberar", "estado"):
        p = sub.add_parser(nome)
        p.add_argument("--recibo", required=True)
        p.add_argument("--lnd-pasta", required=True)
        p.add_argument("--lnd-porta", type=int, required=True)
        p.add_argument("--rede", default="regtest", choices=list(REDES))
        p.add_argument("--bitcoin-pasta", help="para saber a altura e ler a chave da blockchain")
        p.add_argument("--rpc-porta", type=int)
        if nome == "receber":
            p.add_argument("--sats", type=int, required=True)
            p.add_argument("--margem", type=int, default=MARGEM_PADRAO)
        if nome == "conferir":
            p.add_argument("--invoice", required=True)
        if nome == "liberar":
            p.add_argument("--servidor")
            p.add_argument("--aguardar", action="store_true")
    a = ap.parse_args(argv)
    for f in (sys.stdout, sys.stderr):
        if hasattr(f, "reconfigure") and (f.encoding or "").lower() != "utf-8":
            f.reconfigure(encoding="utf-8")

    recibo = json.loads(Path(a.recibo).read_text(encoding="utf-8"))
    lnd = LndREST.da_pasta(a.lnd_pasta, a.lnd_porta, a.rede)
    rpc = conectar_no(a.bitcoin_pasta, a.rede, a.rpc_porta) if a.bitcoin_pasta else None
    altura = rpc.getblockcount() if rpc else int(lnd.get("/v1/getinfo")["block_height"])
    try:
        if a.cmd == "receber":
            print(json.dumps(criar_invoice(lnd, recibo, a.sats, altura, a.margem), indent=2))
        elif a.cmd == "conferir":
            c = conferir_invoice(lnd, recibo, a.invoice, altura)
            print(f"ok: {c['sats']} sats, só podem ser recebidos depois do bloco {c['bloco']}; "
                  f"se não forem, voltam por volta do bloco {c['prazo_aproximado']}")
        elif a.cmd == "estado":
            print(estado(lnd, bytes.fromhex(recibo["hash_pagamento"])))
        elif a.cmd == "liberar":
            obter = lambda: chave_revelada(recibo, a.servidor, rpc)  # noqa: E731
            if a.aguardar:
                aguardar_e_liberar(lnd, recibo, obter)
            else:
                k = obter()
                if k is None:
                    raise SystemExit(f"a chave do bloco {recibo['bloco']} ainda não foi revelada")
                liberar(lnd, recibo, k)
            print("recebido: pagamento concluído")
    except (ValueError, ErroLnd) as e:
        raise SystemExit(str(e)) from None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
