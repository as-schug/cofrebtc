"""Formas de pagamento: Lightning (LND), on-chain (carteira do bitcoind) e simulado."""
from __future__ import annotations

import base64
import secrets
import time
from dataclasses import dataclass
from typing import Protocol

from .nos import BitcoinRPC, LndREST, btc_para_sats, sats_para_btc


@dataclass(frozen=True)
class Cobranca:
    id: str      # como o serviço reconhece o pagamento depois
    texto: str   # o que o cliente paga: invoice "lnbcrt..." ou "bitcoin:endereço?amount=..."


class FormaDePagamento(Protocol):
    nome: str

    def cobrar(self, sats: int, descricao: str, validade_s: int) -> Cobranca: ...

    def recebido(self, cobranca_id: str) -> int: ...  # sats recebidos até agora


class Simulado:
    """Para testes e demonstração: o pagamento é marcado à mão."""
    nome = "simulado"

    def __init__(self) -> None:
        self._recebido: dict[str, int] = {}

    def cobrar(self, sats: int, descricao: str, validade_s: int) -> Cobranca:
        cid = secrets.token_hex(8)
        self._recebido[cid] = 0
        return Cobranca(cid, f"simulado:{cid}?sats={sats}")

    def recebido(self, cobranca_id: str) -> int:
        return self._recebido.get(cobranca_id, 0)

    def pagar(self, cobranca_id: str, sats: int) -> None:
        if cobranca_id not in self._recebido:
            raise KeyError(cobranca_id)
        self._recebido[cobranca_id] += sats


class Lightning:
    nome = "ln"

    def __init__(self, lnd: LndREST) -> None:
        self.lnd = lnd

    def cobrar(self, sats: int, descricao: str, validade_s: int) -> Cobranca:
        r = self.lnd.post("/v1/invoices", {"value": str(sats), "memo": descricao, "expiry": str(validade_s)})
        return Cobranca(base64.b64decode(r["r_hash"]).hex(), r["payment_request"])

    def recebido(self, cobranca_id: str) -> int:
        inv = self.lnd.get(f"/v1/invoice/{cobranca_id}")
        return int(inv.get("amt_paid_sat", 0)) if inv.get("state") == "SETTLED" else 0


class OnChain:
    nome = "onchain"

    def __init__(self, carteira: BitcoinRPC, min_conf: int = 1) -> None:
        self.carteira = carteira
        self.min_conf = min_conf

    def cobrar(self, sats: int, descricao: str, validade_s: int) -> Cobranca:
        end = self.carteira.getnewaddress(descricao, "bech32")
        return Cobranca(end, f"bitcoin:{end}?amount={sats_para_btc(sats)}")

    def recebido(self, cobranca_id: str) -> int:
        return btc_para_sats(self.carteira.getreceivedbyaddress(cobranca_id, self.min_conf))


def agora() -> int:
    return int(time.time())
