"""Curva secp256k1 (a do Bitcoin) e assinaturas Schnorr BIP340, em Python puro.

Python puro é lento e não protege contra ataques de tempo; serve para o protótipo
em regtest. Em produção, trocar por uma biblioteca auditada (libsecp256k1).
"""
from __future__ import annotations

import hashlib
from typing import Optional

P = 2**256 - 2**32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)

Ponto = Optional[tuple[int, int]]  # None = ponto no infinito


# Coordenadas jacobianas (X, Y, Z) ~ (X/Z^2, Y/Z^3): evita uma inversão por operação.
def _jdobrar(p):
    x, y, z = p
    if y == 0 or z == 0:
        return (0, 1, 0)
    s = 4 * x * y * y % P
    m = 3 * x * x % P
    x2 = (m * m - 2 * s) % P
    return x2, (m * (s - x2) - 8 * y**4) % P, 2 * y * z % P


def _jsomar(p, q):
    if p[2] == 0:
        return q
    if q[2] == 0:
        return p
    x1, y1, z1 = p
    x2, y2, z2 = q
    z1z1, z2z2 = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2z2 % P, x2 * z1z1 % P
    s1, s2 = y1 * z2 * z2z2 % P, y2 * z1 * z1z1 % P
    if u1 == u2:
        return _jdobrar(p) if s1 == s2 else (0, 1, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    h2 = h * h % P
    h3 = h * h2 % P
    x3 = (r * r - h3 - 2 * u1 * h2) % P
    return x3, (r * (u1 * h2 - x3) - s1 * h3) % P, h * z1 * z2 % P


def _afim(p) -> Ponto:
    if p[2] == 0:
        return None
    zi = pow(p[2], -1, P)
    return p[0] * zi * zi % P, p[1] * zi * zi * zi % P


def _j(a: Ponto):
    return (a[0], a[1], 1) if a else (0, 1, 0)


def somar(a: Ponto, b: Ponto) -> Ponto:
    return _afim(_jsomar(_j(a), _j(b)))


def multiplicar(k: int, a: Ponto = G) -> Ponto:
    acc, base = (0, 1, 0), _j(a)
    for i in range(k.bit_length() - 1, -1, -1):
        acc = _jdobrar(acc)
        if (k >> i) & 1:
            acc = _jsomar(acc, base)
    return _afim(acc)


def negar(a: Ponto) -> Ponto:
    return None if a is None else (a[0], (P - a[1]) % P)


# ---------------- codificação de pontos ----------------

def comprimir(a: Ponto) -> bytes:
    if a is None:
        raise ValueError("ponto no infinito não tem codificação")
    return bytes([2 + (a[1] & 1)]) + a[0].to_bytes(32, "big")


def _y_de(x: int) -> int:
    if x >= P:
        raise ValueError("coordenada x inválida")
    y2 = (pow(x, 3, P) + 7) % P
    y = pow(y2, (P + 1) // 4, P)
    if y * y % P != y2:
        raise ValueError("ponto fora da curva")
    return y


def descomprimir(pub: bytes) -> tuple[int, int]:
    if len(pub) != 33 or pub[0] not in (2, 3):
        raise ValueError("chave pública deve estar comprimida (33 bytes)")
    x = int.from_bytes(pub[1:], "big")
    y = _y_de(x)
    if y % 2 != pub[0] % 2:
        y = P - y
    return x, y


def ponto_xonly(x32: bytes) -> tuple[int, int]:
    """BIP340: a chave de 32 bytes representa o ponto com esse x e y par."""
    if len(x32) != 32:
        raise ValueError("chave x-only deve ter 32 bytes")
    x = int.from_bytes(x32, "big")
    y = _y_de(x)
    return x, (y if y % 2 == 0 else P - y)


def privada_valida(k: int) -> bool:
    return 1 <= k < N


def publica(k: int) -> bytes:
    """Chave pública comprimida (33 bytes) da privada k."""
    if not privada_valida(k):
        raise ValueError("chave privada fora do intervalo")
    return comprimir(multiplicar(k))


# ---------------- Schnorr BIP340 ----------------

def hash_marcado(tag: str, dados: bytes) -> bytes:
    t = hashlib.sha256(tag.encode()).digest()
    return hashlib.sha256(t + t + dados).digest()


def xonly(k: int) -> bytes:
    return multiplicar(k)[0].to_bytes(32, "big")


def assinar(k: int, msg: bytes, aux: bytes = bytes(32)) -> bytes:
    """Assinatura BIP340 (64 bytes) de msg com a chave privada k."""
    if not privada_valida(k):
        raise ValueError("chave privada fora do intervalo")
    if len(aux) != 32:
        raise ValueError("aux deve ter 32 bytes")
    pt = multiplicar(k)
    d = k if pt[1] % 2 == 0 else N - k
    px = pt[0].to_bytes(32, "big")
    t = (d ^ int.from_bytes(hash_marcado("BIP0340/aux", aux), "big")).to_bytes(32, "big")
    k0 = int.from_bytes(hash_marcado("BIP0340/nonce", t + px + msg), "big") % N
    if k0 == 0:
        raise ValueError("nonce nulo; tente outro aux")
    r = multiplicar(k0)
    kk = k0 if r[1] % 2 == 0 else N - k0
    rx = r[0].to_bytes(32, "big")
    e = int.from_bytes(hash_marcado("BIP0340/challenge", rx + px + msg), "big") % N
    return rx + ((kk + e * d) % N).to_bytes(32, "big")


def verificar(pub32: bytes, msg: bytes, sig: bytes) -> bool:
    if len(sig) != 64:
        return False
    try:
        pt = ponto_xonly(pub32)
    except ValueError:
        return False
    r = int.from_bytes(sig[:32], "big")
    s = int.from_bytes(sig[32:], "big")
    if r >= P or s >= N:
        return False
    e = int.from_bytes(hash_marcado("BIP0340/challenge", sig[:32] + pub32 + msg), "big") % N
    rr = somar(multiplicar(s), negar(multiplicar(e, pt)))
    return rr is not None and rr[1] % 2 == 0 and rr[0] == r
