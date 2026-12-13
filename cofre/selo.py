"""Selar uma mensagem para uma chave pública (no estilo ECIES).

Qualquer pessoa sela usando só a chave pública total (P_N + P_cliente); para
abrir é preciso a privada total, que só existe depois que o serviço revela a
parte dele no bloco N E o cliente junta a parte dele.

Cifra feita só com a biblioteca padrão do Python (SHA-256 em modo contador +
HMAC-SHA256). Serve para o protótipo; em produção usar uma cifra autenticada
auditada, como ChaCha20-Poly1305.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from . import secp

VERSAO = 1


def _chaves(efemera: bytes, destino: bytes, compartilhado: bytes) -> tuple[bytes, bytes]:
    base = efemera + destino + compartilhado
    return (secp.hash_marcado("cofrebtc/selo/cifra", base),
            secp.hash_marcado("cofrebtc/selo/autenticacao", base))


def _fluxo(chave: bytes, tamanho: int) -> bytes:
    blocos = (hashlib.sha256(chave + i.to_bytes(8, "big")).digest() for i in range((tamanho + 31) // 32))
    return b"".join(blocos)[:tamanho]


def selar(destino: bytes, mensagem: bytes) -> dict:
    """destino: chave pública comprimida (33 bytes)."""
    pt = secp.descomprimir(destino)
    e = secrets.randbelow(secp.N - 1) + 1
    efemera = secp.publica(e)
    kc, ka = _chaves(efemera, destino, secp.comprimir(secp.multiplicar(e, pt)))
    cifra = bytes(a ^ b for a, b in zip(mensagem, _fluxo(kc, len(mensagem))))
    tag = hmac.new(ka, cifra, hashlib.sha256).digest()
    return {"versao": VERSAO, "destino": destino.hex(), "efemera": efemera.hex(),
            "cifra": cifra.hex(), "tag": tag.hex()}


def abrir(selo: dict, privada: int) -> bytes:
    if selo.get("versao") != VERSAO:
        raise ValueError("versão de selo desconhecida")
    destino = bytes.fromhex(selo["destino"])
    if secp.publica(privada) != destino:
        raise ValueError("esta chave privada não abre este selo")
    efemera = bytes.fromhex(selo["efemera"])
    kc, ka = _chaves(efemera, destino, secp.comprimir(secp.multiplicar(privada, secp.descomprimir(efemera))))
    cifra = bytes.fromhex(selo["cifra"])
    if not hmac.compare_digest(hmac.new(ka, cifra, hashlib.sha256).digest(), bytes.fromhex(selo["tag"])):
        raise ValueError("selo adulterado")
    return bytes(a ^ b for a, b in zip(cifra, _fluxo(kc, len(cifra))))
