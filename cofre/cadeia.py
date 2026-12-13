"""Acesso à cadeia: altura atual e gravação da marca de publicação (OP_RETURN)."""
from __future__ import annotations

from typing import Optional, Protocol

from . import chaves
from .nos import BitcoinRPC


class Cadeia(Protocol):
    def altura(self) -> int: ...

    def ancorar(self, dados: bytes) -> str: ...  # devolve o txid

    def bloco_da_tx(self, txid: str) -> Optional[dict]: ...  # {"altura", "hash"} ou None


class CadeiaBitcoind:
    def __init__(self, rpc: BitcoinRPC, carteira: BitcoinRPC) -> None:
        self.rpc = rpc
        self.carteira = carteira

    def altura(self) -> int:
        return self.rpc.getblockcount()

    def ancorar(self, dados: bytes) -> str:
        r = self.carteira.send([{"data": dados.hex()}])
        if not r.get("complete"):
            raise RuntimeError("transação da marca não ficou completa")
        return r["txid"]

    def bloco_da_tx(self, txid: str) -> Optional[dict]:
        tx = self.carteira.gettransaction(txid)
        if not tx.get("blockhash"):
            return None
        return {"altura": tx["blockheight"], "hash": tx["blockhash"]}


def achar_marca(rpc: BitcoinRPC, txid: str, marca: bytes, blockhash: Optional[str] = None) -> Optional[int]:
    """Confere que a transação tem exatamente essa marca. Devolve a altura do bloco
    (None se ainda não confirmou). Sem txindex no nó, passe o blockhash."""
    args = (txid, True, blockhash) if blockhash else (txid, True)
    tx = rpc.getrawtransaction(*args)
    script = chaves.script_op_return(marca)
    if not any(o["scriptPubKey"]["hex"] == script for o in tx["vout"]):
        raise ValueError("a transação não contém a marca esperada")
    if not tx.get("blockhash"):
        return None
    return rpc.getblockheader(tx["blockhash"])["height"]
