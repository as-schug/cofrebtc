"""Fila de publicações: a "corrente" de transações do serviço na blockchain.

Cada publicação é uma transação que:
  - gasta o "fio" (saída da publicação anterior, no endereço da fila);
  - cria o fio novo na saída 0, de novo no endereço da fila;
  - leva a marca v2 num OP_RETURN.

O endereço da fila é um taproot cuja chave interna é a própria chave do serviço
(a mesma que assina os recibos). Quem conhece a chave do serviço calcula o
endereço sozinho, e só o serviço consegue gastar dele: nenhum elo é falsificável.

Marca v2 (56 bytes):
    "CBK2" | id do serviço (8) | seq u32 | bloco u32 | quantidade u32 | resumo (32)
A primeira transação da fila (seq 0, "início") tem bloco 0, quantidade 0 e resumo zerado.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Optional

from . import secp

MAGICA = b"CBK2"
TAM_MARCA = 56
FIO_SATS = 1000  # valor do fio; acima do limite de "poeira" do taproot (330 sats)


@dataclass(frozen=True)
class Marca:
    servico_id: bytes  # 8 primeiros bytes da chave x-only do serviço
    seq: int
    bloco: int
    quantidade: int
    resumo: bytes

    def codificar(self) -> bytes:
        for n in (self.seq, self.bloco, self.quantidade):
            if not 0 <= n < 2**32:
                raise ValueError("valor fora do intervalo uint32")
        if len(self.servico_id) != 8 or len(self.resumo) != 32:
            raise ValueError("tamanhos errados na marca")
        return (MAGICA + self.servico_id + self.seq.to_bytes(4, "big") + self.bloco.to_bytes(4, "big")
                + self.quantidade.to_bytes(4, "big") + self.resumo)

    @classmethod
    def ler(cls, dados: bytes) -> "Marca":
        if len(dados) != TAM_MARCA or dados[:4] != MAGICA:
            raise ValueError("não é uma marca CBK2")
        u = lambda i: int.from_bytes(dados[i:i + 4], "big")  # noqa: E731
        return cls(dados[4:12], u(12), u(16), u(20), dados[24:])

    @property
    def inicio(self) -> bool:
        return self.seq == 0


def servico_id(servico_xonly: bytes) -> bytes:
    return servico_xonly[:8]


def marca_inicio(servico_xonly: bytes) -> Marca:
    return Marca(servico_id(servico_xonly), 0, 0, 0, bytes(32))


def script_op_return(dados: bytes) -> str:
    if not 1 <= len(dados) <= 75:
        raise ValueError("dados grandes demais para push direto")
    return "6a" + format(len(dados), "02x") + dados.hex()


def dados_op_return(script_hex: str) -> Optional[bytes]:
    """Dados de um OP_RETURN com push direto (o formato que a fila usa); None se não for."""
    if not script_hex.startswith("6a") or len(script_hex) < 4:
        return None
    n = int(script_hex[2:4], 16)
    if not 1 <= n <= 75 or len(script_hex) != 4 + 2 * n:
        return None
    return bytes.fromhex(script_hex[4:])


def marca_da_tx(tx: dict) -> Optional[Marca]:
    """Primeira marca CBK2 válida entre as saídas de uma transação decodificada."""
    for o in tx["vout"]:
        dados = dados_op_return(o["scriptPubKey"]["hex"])
        if dados and dados[:4] == MAGICA:
            try:
                return Marca.ler(dados)
            except ValueError:
                return None
    return None


# ---------------- endereço taproot da fila ----------------

def chave_de_saida(servico_xonly: bytes) -> bytes:
    """BIP341 sem árvore de scripts: Q = P + H_TapTweak(P)·G."""
    p = secp.ponto_xonly(servico_xonly)
    t = int.from_bytes(secp.hash_marcado("TapTweak", servico_xonly), "big")
    if t >= secp.N:
        raise ValueError("ajuste taproot inválido")
    return secp.somar(p, secp.multiplicar(t))[0].to_bytes(32, "big")


def script_fila(servico_xonly: bytes) -> str:
    """scriptPubKey do endereço da fila: OP_1 <chave de saída>."""
    return "5120" + chave_de_saida(servico_xonly).hex()


def descritor_publico(servico_xonly: bytes) -> str:
    return f"tr({servico_xonly.hex()})"


# ---------------- WIF (para importar a chave na carteira do bitcoind) ----------------

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _base58check(dados: bytes) -> str:
    dados += hashlib.sha256(hashlib.sha256(dados).digest()).digest()[:4]
    n = int.from_bytes(dados, "big")
    s = ""
    while n:
        n, r = divmod(n, 58)
        s = _B58[r] + s
    return "1" * (len(dados) - len(dados.lstrip(b"\0"))) + s


def wif(privada: int, rede: str = "regtest") -> str:
    prefixo = b"\x80" if rede == "main" else b"\xef"
    return _base58check(prefixo + privada.to_bytes(32, "big") + b"\x01")
