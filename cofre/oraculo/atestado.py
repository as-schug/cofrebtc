"""Adoção e atestado: o oráculo se compromete antes e responde depois.

A matemática é a dos oráculos de DLC (assinatura Schnorr com nonce anunciado):

  - O oráculo tem a chave x (pública P). Para cada ficha ele escolhe um número secreto k
    (o nonce) e anuncia só R = k·G, na adoção, antes do momento.
  - Para cada resultado i existe uma mensagem m_i e um "ponto do resultado"
        S_i = R + e_i·P,   com e_i = desafio BIP340 de (R, P, m_i).
    Qualquer um calcula S_i já na adoção: é a chave pública do resultado i.
  - No atestado o oráculo publica s_i = k + e_i·x. Isso é uma assinatura BIP340 comum
    (R, s_i) de m_i, e s_i é a chave privada de S_i: abre o que foi selado para o resultado i.
  - Se ele atestar dois resultados (s_i e s_j com o mesmo k), qualquer um calcula
        x = (s_i − s_j) / (e_i − e_j)
    e passa a ter a chave do oráculo. Mentir para os dois lados entrega a chave.

Formato da mensagem m_i ainda próprio (não é o dlcspecs; ver docs/FICHA.md).
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Optional

from .. import secp
from ..chaves import json_canonico
from . import nostr
from .ficha import Ficha

VERSAO = 0


def _u32(n: int) -> bytes:
    return n.to_bytes(4, "big")


def _par(k: int) -> int:
    """BIP340: usa k ou n−k, o que der ponto com y par."""
    return k if secp.multiplicar(k)[1] % 2 == 0 else secp.N - k


def nonce_secreto(privada: int, ficha_id: str) -> int:
    """Nonce do oráculo para a ficha: determinístico (o mesmo para a mesma ficha, nunca
    repetido entre fichas diferentes)."""
    h = hmac.new(privada.to_bytes(32, "big"), b"cofrebtc/oraculo/nonce" + bytes.fromhex(ficha_id),
                 hashlib.sha256).digest()
    k = int.from_bytes(h, "big") % secp.N
    if k == 0:
        raise ValueError("nonce nulo")
    return k


def mensagem_resultado(ficha_id: str, i: int, texto: str) -> bytes:
    return secp.hash_marcado("cofrebtc/oraculo/resultado/v0", bytes.fromhex(ficha_id) + _u32(i) + texto.encode("utf-8"))


def _desafio(rx: bytes, px: bytes, msg: bytes) -> int:
    return int.from_bytes(secp.hash_marcado("BIP0340/challenge", rx + px + msg), "big") % secp.N


def ponto_resultado(oraculo: bytes, nonce: bytes, msg: bytes) -> bytes:
    """S_i = R + e_i·P, comprimido (33 bytes): a chave pública do resultado."""
    e = _desafio(nonce, oraculo, msg)
    s = secp.somar(secp.ponto_xonly(nonce), secp.multiplicar(e, secp.ponto_xonly(oraculo)))
    return secp.comprimir(s)


def segredo_resultado(privada: int, k: int, msg: bytes) -> int:
    """s_i = k + e_i·x (com os ajustes de y par do BIP340)."""
    d, kk = _par(privada), _par(k)
    e = _desafio(secp.xonly(kk), secp.xonly(d), msg)
    return (kk + e * d) % secp.N


def preimagem(segredo: int) -> bytes:
    """Segredo de pagamento Lightning que sai do segredo do resultado."""
    return secp.hash_marcado("cofrebtc/oraculo/preimagem", segredo.to_bytes(32, "big"))


def hash_pagamento(segredo: int) -> str:
    return hashlib.sha256(preimagem(segredo)).hexdigest()


# ---------------- adoção (kind 3881) ----------------

@dataclass(frozen=True)
class Adocao:
    id: str
    oraculo: str               # chave x-only do oráculo
    ficha: str                 # id da ficha
    nonce: str                 # R (x-only)
    hashes_pagamento: list
    created_at: int

    def pontos(self, ficha: Ficha) -> list[bytes]:
        """Chave pública de cada resultado da ficha."""
        o, r = bytes.fromhex(self.oraculo), bytes.fromhex(self.nonce)
        return [ponto_resultado(o, r, mensagem_resultado(ficha.id, i, t)) for i, t in enumerate(ficha.resultados)]


def adotar(privada: int, ficha: Ficha, created_at: Optional[int] = None) -> dict:
    """Mensagem de adoção: compromisso com o nonce e com um hash de pagamento por resultado."""
    if ficha.dados["tipo"] != "lista":
        raise ValueError("por enquanto o oráculo só adota fichas do tipo 'lista'")
    k = nonce_secreto(privada, ficha.id)
    hashes = [hash_pagamento(segredo_resultado(privada, k, mensagem_resultado(ficha.id, i, t)))
              for i, t in enumerate(ficha.resultados)]
    conteudo = {"v": VERSAO, "ficha": ficha.id, "nonce": secp.xonly(_par(k)).hex(), "hashes_pagamento": hashes}
    tags = [["e", ficha.id], ["t", "adocao-evento"]]
    return nostr.criar(privada, nostr.KIND_ADOCAO, tags, json_canonico(conteudo), created_at)


def ler_adocao(ev: dict, ficha: Ficha) -> Adocao:
    nostr.conferir(ev)
    if ev["kind"] != nostr.KIND_ADOCAO:
        raise ValueError("esta mensagem não é uma adoção")
    try:
        c = json.loads(ev["content"])
    except json.JSONDecodeError:
        raise ValueError("conteúdo da adoção não é JSON") from None
    if not isinstance(c, dict) or c.get("v") != VERSAO or c.get("ficha") != ficha.id:
        raise ValueError("adoção de outra ficha ou de versão desconhecida")
    if ficha.id not in nostr.etiqueta(ev, "e"):
        raise ValueError("a adoção não aponta para a ficha")
    try:
        nonce = bytes.fromhex(c["nonce"])
        secp.ponto_xonly(nonce)
    except (KeyError, ValueError, TypeError):
        raise ValueError("nonce inválido") from None
    hashes = c.get("hashes_pagamento")
    if not isinstance(hashes, list) or len(hashes) != len(ficha.resultados) or \
            not all(isinstance(h, str) and len(h) == 64 for h in hashes):
        raise ValueError("a adoção precisa de um hash de pagamento por resultado")
    return Adocao(ev["id"], ev["pubkey"], ficha.id, c["nonce"], hashes, ev["created_at"])


# ---------------- atestado (kind 3882) ----------------

@dataclass(frozen=True)
class Atestado:
    id: str
    oraculo: str
    ficha: str
    adocao: str
    resultado: int
    texto: str
    nonce: str                 # R (x-only), o mesmo da adoção
    segredo: int               # s_i: chave privada do resultado
    evidencias: list
    created_at: int


def atestar(privada: int, ficha: Ficha, adocao: Adocao, resultado: int | str,
            evidencias: Optional[list] = None, created_at: Optional[int] = None) -> dict:
    if isinstance(resultado, str):
        if resultado not in ficha.resultados:
            raise ValueError(f"resultado desconhecido: {resultado!r}")
        resultado = ficha.resultados.index(resultado)
    if not 0 <= resultado < len(ficha.resultados):
        raise ValueError("índice de resultado fora da lista")
    if secp.xonly(privada).hex() != adocao.oraculo:
        raise ValueError("esta chave não é a do oráculo que adotou")
    k = nonce_secreto(privada, ficha.id)
    if secp.xonly(_par(k)).hex() != adocao.nonce:
        raise ValueError("o nonce desta chave não bate com o da adoção")
    texto = ficha.resultados[resultado]
    s = segredo_resultado(privada, k, mensagem_resultado(ficha.id, resultado, texto))
    conteudo = {"v": VERSAO, "ficha": ficha.id, "adocao": adocao.id, "resultado": resultado, "texto": texto,
                "assinatura": (bytes.fromhex(adocao.nonce) + s.to_bytes(32, "big")).hex(),
                "evidencias": evidencias or []}
    tags = [["e", ficha.id], ["e", adocao.id], ["t", "atestado-evento"]]
    return nostr.criar(privada, nostr.KIND_ATESTADO, tags, json_canonico(conteudo), created_at)


def ler_atestado(ev: dict, ficha: Ficha, adocao: Adocao) -> Atestado:
    """Confere a assinatura do resultado contra o nonce anunciado na adoção."""
    nostr.conferir(ev)
    if ev["kind"] != nostr.KIND_ATESTADO:
        raise ValueError("esta mensagem não é um atestado")
    if ev["pubkey"] != adocao.oraculo:
        raise ValueError("atestado assinado por outra chave que não a do oráculo que adotou")
    try:
        c = json.loads(ev["content"])
    except json.JSONDecodeError:
        raise ValueError("conteúdo do atestado não é JSON") from None
    if not isinstance(c, dict) or c.get("v") != VERSAO or c.get("ficha") != ficha.id or c.get("adocao") != adocao.id:
        raise ValueError("atestado de outra ficha, outra adoção ou versão desconhecida")
    i = c.get("resultado")
    if not isinstance(i, int) or not 0 <= i < len(ficha.resultados) or c.get("texto") != ficha.resultados[i]:
        raise ValueError("resultado do atestado não confere com a ficha")
    try:
        sig = bytes.fromhex(c["assinatura"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("assinatura do atestado ilegível") from None
    if len(sig) != 64 or sig[:32].hex() != adocao.nonce:
        raise ValueError("o atestado não usa o nonce anunciado na adoção")
    msg = mensagem_resultado(ficha.id, i, ficha.resultados[i])
    if not secp.verificar(bytes.fromhex(adocao.oraculo), msg, sig):
        raise ValueError("assinatura do resultado não confere")
    ev_ = c.get("evidencias", [])
    return Atestado(ev["id"], ev["pubkey"], ficha.id, adocao.id, i, ficha.resultados[i], adocao.nonce,
                    int.from_bytes(sig[32:], "big"), ev_ if isinstance(ev_, list) else [], ev["created_at"])


def conferir_hash(atestado: Atestado, adocao: Adocao) -> bool:
    """O hash de pagamento prometido na adoção bate com o segredo revelado?"""
    return hash_pagamento(atestado.segredo) == adocao.hashes_pagamento[atestado.resultado]


def recuperar_chave(a: Atestado, b: Atestado, ficha: Ficha) -> int:
    """Dois atestados diferentes com o mesmo nonce revelam a chave privada do oráculo."""
    if a.resultado == b.resultado or a.oraculo != b.oraculo or a.nonce != b.nonce:
        raise ValueError("precisa de dois resultados diferentes do mesmo oráculo, com o mesmo nonce")
    p, sig_r = bytes.fromhex(a.oraculo), bytes.fromhex(a.nonce)
    ea = _desafio(sig_r, p, mensagem_resultado(ficha.id, a.resultado, a.texto))
    eb = _desafio(sig_r, p, mensagem_resultado(ficha.id, b.resultado, b.texto))
    x = (a.segredo - b.segredo) * pow(ea - eb, -1, secp.N) % secp.N
    if secp.xonly(x).hex() != a.oraculo:
        raise ValueError("os atestados não usam o mesmo nonce")
    return x

