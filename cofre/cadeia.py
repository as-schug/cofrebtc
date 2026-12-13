"""Acesso à cadeia: altura, montagem das transações da fila e conferência de elos."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol

from . import fila
from .nos import BitcoinRPC, ErroRPC, sats_para_btc


class Cadeia(Protocol):
    def altura(self) -> int: ...

    def endereco_fila(self) -> str: ...

    def montar(self, marca: bytes, fio: Optional[tuple[str, int]]) -> tuple[str, str, int]:
        """Monta e assina (sem transmitir) a transação da fila. Devolve (hex, txid, vout do fio novo).
        Sem fio (início da fila), primeiro envia moedas para o endereço da fila."""
        ...

    def transmitir(self, hex_tx: str) -> None: ...  # idempotente

    def bloco_da_tx(self, txid: str) -> Optional[dict]: ...  # {"altura", "hash"} ou None


class CadeiaBitcoind:
    def __init__(self, rpc: BitcoinRPC, carteira: BitcoinRPC, chave_servico: int) -> None:
        self.rpc = rpc
        self.carteira = carteira
        self.servico = fila.secp.xonly(chave_servico)
        self.script = fila.script_fila(self.servico)
        self._importar(chave_servico)
        self._endereco = self.rpc.deriveaddresses(self._com_checksum(fila.descritor_publico(self.servico)))[0]
        if self.rpc.validateaddress(self._endereco)["scriptPubKey"] != self.script:
            raise RuntimeError("o endereço da fila calculado não bate com o do bitcoind")

    def _com_checksum(self, desc: str) -> str:
        return f'{desc}#{self.rpc.getdescriptorinfo(desc)["checksum"]}'

    def _importar(self, chave: int) -> None:
        """Põe a chave do serviço na carteira para ela assinar os gastos da fila."""
        publico = fila.descritor_publico(self.servico)
        for d in self.carteira.listdescriptors()["descriptors"]:
            if d["desc"].split("#")[0] == publico:
                return
        rede = "main" if self.rpc.getblockchaininfo()["chain"] == "main" else "regtest"
        desc = f"tr({fila.wif(chave, rede)})"
        r = self.carteira.importdescriptors([{"desc": self._com_checksum(desc), "timestamp": "now",
                                              "label": "cofrebtc-fila"}])
        if not r[0].get("success"):
            raise RuntimeError(f"não consegui importar a chave da fila: {r[0]}")

    def altura(self) -> int:
        return self.rpc.getblockcount()

    def endereco_fila(self) -> str:
        return self._endereco

    def _fio_da(self, txid: str) -> int:
        tx = self.carteira.gettransaction(txid, True, True)
        for o in tx["decoded"]["vout"]:
            if o["scriptPubKey"]["hex"] == self.script:
                return o["n"]
        raise RuntimeError("transação sem saída para a fila")

    def montar(self, marca: bytes, fio: Optional[tuple[str, int]]) -> tuple[str, str, int]:
        valor = sats_para_btc(fila.FIO_SATS)
        if fio is None:
            txid = self.carteira.sendtoaddress(self._endereco, valor)
            fio = (txid, self._fio_da(txid))
        psbt = self.carteira.walletcreatefundedpsbt(
            [{"txid": fio[0], "vout": fio[1]}],
            [{self._endereco: valor}, {"data": marca.hex()}],
            0, {"add_inputs": True, "changePosition": 2})["psbt"]
        assinada = self.carteira.walletprocesspsbt(psbt, True)
        final = self.carteira.finalizepsbt(assinada["psbt"])
        if not final.get("complete"):
            raise RuntimeError("transação da fila não ficou completa")
        txid = self.rpc.decoderawtransaction(final["hex"])["txid"]
        return final["hex"], txid, 0

    def transmitir(self, hex_tx: str) -> None:
        try:
            self.rpc.sendrawtransaction(hex_tx)
        except ErroRPC as e:
            if e.codigo != -27 and "already" not in e.mensagem:  # -27: já está na cadeia
                raise

    def bloco_da_tx(self, txid: str) -> Optional[dict]:
        try:
            tx = self.carteira.gettransaction(txid)
        except ErroRPC:
            return None
        if not tx.get("blockhash"):
            return None
        return {"altura": tx["blockheight"], "hash": tx["blockhash"]}


# ---------------- conferência por terceiros ----------------

@dataclass(frozen=True)
class Elo:
    txid: str
    marca: "fila.Marca | fila.MarcaChave"
    altura: Optional[int]          # None = ainda na mempool
    gasta: list[tuple[str, int]]   # entradas que gastam do endereço da fila
    fio: Optional[tuple[str, int]]  # saída 0, se for para o endereço da fila


def elo_da_tx(tx: dict, script: str, altura: Optional[int]) -> Optional[Elo]:
    """Interpreta uma transação já decodificada COM prevout nas entradas (getblock 3 ou
    getrawtransaction 2). Devolve None se ela não tiver marca CBK2."""
    marca = fila.marca_da_tx(tx)
    if marca is None:
        return None
    gasta = [(i["txid"], i["vout"]) for i in tx["vin"]
             if i.get("prevout", {}).get("scriptPubKey", {}).get("hex") == script]
    fio = (tx["txid"], 0) if tx["vout"] and tx["vout"][0]["scriptPubKey"]["hex"] == script else None
    return Elo(tx["txid"], marca, altura, gasta, fio)


def conferir_elo(rpc: BitcoinRPC, txid: str, servico_xonly: bytes, blockhash: Optional[str] = None) -> Elo:
    """Confere que a transação é um elo legítimo da fila do serviço (gasta do endereço da
    fila e tem a marca dele). Sem txindex no nó, passe o blockhash."""
    script = fila.script_fila(servico_xonly)
    tx = rpc.getrawtransaction(*((txid, 2, blockhash) if blockhash else (txid, 2)))
    altura = rpc.getblockheader(tx["blockhash"])["height"] if tx.get("blockhash") else None
    elo = elo_da_tx(tx, script, altura)
    if elo is None:
        raise ValueError("a transação não tem marca CBK2")
    if elo.marca.servico_id != fila.servico_id(servico_xonly):
        raise ValueError("a marca é de outro serviço")
    if altura is not None and not elo.gasta:
        raise ValueError("a transação não gasta do endereço da fila: marca falsificada")
    return elo
