"""Pagamento Lightning que só pode ser recebido se um resultado acontecer.

Na adoção, o oráculo publica um hash de pagamento por resultado. O segredo (preimagem) de
cada hash sai da chave daquele resultado, que só é revelada no atestado.

  1. Quem vai receber cria uma hold invoice com o hash do resultado escolhido.
  2. Quem paga confere: o hash é o que o oráculo prometeu para esse resultado, o prazo da
     invoice passa do limite da ficha e o momento ainda não chegou. Depois paga; o dinheiro
     fica pendurado.
  3. Se o oráculo atestar esse resultado, quem recebe tira a preimagem do atestado e conclui.
  4. Se atestar outro resultado (ou não atestar até o limite), quem recebe cancela e o
     dinheiro volta na hora; se ninguém fizer nada, volta sozinho no prazo da invoice.

Cuidados:
  - O hash é o mesmo para todo mundo que usa aquele oráculo e aquele resultado. Depois do
    atestado a preimagem é pública: NUNCA pague com esse hash depois do momento, porque um nó
    do caminho poderia ficar com o pagamento sem repassá-lo. Por isso `conferir` recusa.
  - Pelo mesmo motivo, pagamentos com o mesmo hash podem ser ligados entre si (privacidade).
    PTLCs, quando existirem na Lightning, resolvem as duas coisas.
"""
from __future__ import annotations

import hashlib
import math
import time
from typing import Optional

from ..condicional import CLTV_MINIMO_LND, MARGEM_MINIMA, MARGEM_PADRAO, _b64
from ..nos import LndREST
from . import atestado as A
from . import consulta
from . import nostr

SEGUNDOS_POR_BLOCO = 600


def blocos_ate(instante: int, agora: int) -> int:
    return max(0, math.ceil((instante - agora) / SEGUNDOS_POR_BLOCO))


def _resolver(relay: nostr.RelayPasta, ficha_id: str, oraculo: str, resultado: int | str):
    fi = consulta.ficha(relay, ficha_id)
    if isinstance(resultado, str):
        if resultado not in fi.resultados:
            raise ValueError(f"resultado desconhecido: {resultado!r}")
        resultado = fi.resultados.index(resultado)
    if not 0 <= resultado < len(fi.resultados):
        raise ValueError("índice de resultado fora da lista")
    ad = consulta.adocao(relay, fi, oraculo)
    if ad is None:
        raise ValueError(f"o oráculo {oraculo[:8]} não adotou esta ficha (antes do momento)")
    return fi, ad, resultado


def cobrar(lnd: LndREST, relay: nostr.RelayPasta, ficha_id: str, oraculo: str, resultado: int | str,
           sats: int, agora: Optional[int] = None, margem: int = MARGEM_PADRAO) -> dict:
    """Quem recebe: hold invoice com o hash do resultado escolhido."""
    agora = int(time.time()) if agora is None else agora
    fi, ad, i = _resolver(relay, ficha_id, oraculo, resultado)
    if agora >= fi.momento:
        raise ValueError("o momento da ficha já passou: o segredo pode já ser público")
    cltv = max(blocos_ate(fi.limite, agora) + margem, CLTV_MINIMO_LND)
    r = lnd.post("/v2/invoices/hodl", {
        "hash": _b64(bytes.fromhex(ad.hashes_pagamento[i])), "value": str(sats),
        "cltv_expiry": str(cltv), "expiry": str(max(60, fi.momento - agora)),
        "memo": f"recebível só se \"{fi.resultados[i]}\" em {fi.nome}"})
    return {"invoice": r["payment_request"], "hash": ad.hashes_pagamento[i], "resultado": fi.resultados[i],
            "ficha": fi.id, "oraculo": ad.oraculo, "cltv_expiry": cltv}


def conferir(lnd: LndREST, relay: nostr.RelayPasta, ficha_id: str, oraculo: str, resultado: int | str,
             invoice: str, agora: Optional[int] = None) -> dict:
    """Quem paga, antes de pagar."""
    agora = int(time.time()) if agora is None else agora
    fi, ad, i = _resolver(relay, ficha_id, oraculo, resultado)
    if agora >= fi.momento or consulta.atestados(relay, fi, ad):
        raise ValueError("o momento já passou ou o oráculo já atestou: não pague com este hash agora")
    d = lnd.get(f"/v1/payreq/{invoice}")
    if d["payment_hash"] != ad.hashes_pagamento[i]:
        raise ValueError("a invoice NÃO usa o hash que o oráculo prometeu para este resultado")
    if int(d["cltv_expiry"]) < blocos_ate(fi.limite, agora) + MARGEM_MINIMA:
        raise ValueError("o prazo da invoice é curto demais: o pagamento voltaria antes do limite da ficha")
    return {"sats": int(d.get("num_satoshis", 0)), "resultado": fi.resultados[i], "ficha": fi.nome}


def estado(lnd: LndREST, h: str) -> str:
    return lnd.get(f"/v1/invoice/{h}").get("state", "OPEN")


def liberar(lnd: LndREST, relay: nostr.RelayPasta, ficha_id: str, oraculo: str, resultado: int | str,
            agora: Optional[int] = None) -> str:
    """Quem recebe: conclui se o resultado foi atestado, cancela se foi outro.

    Devolve 'recebido', 'cancelado: ...' ou 'aguardando'."""
    agora = int(time.time()) if agora is None else agora
    fi, ad, i = _resolver(relay, ficha_id, oraculo, resultado)
    h = ad.hashes_pagamento[i]
    ats = consulta.atestados(relay, fi, ad)
    certo = next((a for a in ats if a.resultado == i), None)
    if certo is not None:
        pre = A.preimagem(certo.segredo)
        if hashlib.sha256(pre).hexdigest() != h:
            raise ValueError("o segredo do atestado não bate com o hash prometido na adoção: "
                             "o oráculo mentiu na adoção (guarde as mensagens como prova)")
        if estado(lnd, h) != "ACCEPTED":
            return "aguardando"  # ainda não foi pago
        lnd.post("/v2/invoices/settle", {"preimage": _b64(pre)})
        return "recebido"
    if ats:
        motivo = f"o resultado atestado foi \"{ats[0].texto}\""
    elif agora > fi.limite:
        motivo = "o oráculo não atestou até o limite"
    else:
        return "aguardando"
    lnd.post("/v2/invoices/cancel", {"payment_hash": _b64(bytes.fromhex(h))})
    return f"cancelado: {motivo}"
