"""Chaves com data marcada: derivação, recibo assinado e arquivo de publicação.

Cada pedido tem a sua chave, derivada do segredo mestre do serviço:

    priv = HMAC-SHA256(mestre, "cofrebtc-chave-v1" | bloco | id_do_pedido) mod n

Assim o serviço só guarda o mestre. Não se usa derivação BIP32 comum (não
"hardened"): nela, quem tem o xpub e UMA chave filha revelada calcula a mestra,
e a primeira publicação vazaria todas as chaves futuras.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass

from . import secp

VERSAO = 1          # arquivo de publicação
VERSAO_RECIBO = 2   # v2: inclui a opção de gravar a chave na blockchain
TAM_ID = 16


def _u32(n: int) -> bytes:
    if not 0 <= n < 2**32:
        raise ValueError("valor fora do intervalo uint32")
    return n.to_bytes(4, "big")


def _hmac_int(mestre: bytes, dados: bytes) -> int:
    contador = 0
    while True:  # na prática nunca repete: a chance de cair fora do intervalo é ~2^-128
        k = int.from_bytes(hmac.new(mestre, dados + bytes([contador]), hashlib.sha256).digest(), "big")
        if secp.privada_valida(k):
            return k
        contador += 1


def chave_privada(mestre: bytes, bloco: int, pedido: bytes) -> int:
    if len(pedido) != TAM_ID:
        raise ValueError(f"id do pedido deve ter {TAM_ID} bytes")
    return _hmac_int(mestre, b"cofrebtc-chave-v1" + _u32(bloco) + pedido)


def chave_do_servico(mestre: bytes) -> int:
    """Chave de identidade do serviço: assina recibos e publicações."""
    return _hmac_int(mestre, b"cofrebtc-identidade-v1")


# ---------------- recibo ----------------

def mensagem_recibo(servico: bytes, bloco: int, pedido: bytes, chave: bytes,
                    na_cadeia: bool | None = None) -> bytes:
    """Mensagem assinada no recibo. Versão 1 (na_cadeia=None) não tem a opção; a versão 2
    inclui a promessa de gravar a chave na blockchain, para o cliente poder cobrá-la."""
    if na_cadeia is None:
        return secp.hash_marcado("cofrebtc/recibo", servico + _u32(bloco) + pedido + chave)
    return secp.hash_marcado("cofrebtc/recibo/v2",
                             servico + _u32(bloco) + pedido + chave + bytes([1 if na_cadeia else 0]))


def recibo(mestre: bytes, bloco: int, pedido: bytes, na_cadeia: bool = False) -> dict:
    """O que o cliente recebe ao pagar: a chave pública e a promessa assinada."""
    ks = chave_do_servico(mestre)
    servico = secp.xonly(ks)
    chave = secp.publica(chave_privada(mestre, bloco, pedido))
    sig = secp.assinar(ks, mensagem_recibo(servico, bloco, pedido, chave, bool(na_cadeia)))
    h = hash_pagamento(chave_privada(mestre, bloco, pedido))
    sig_h = secp.assinar(ks, mensagem_hash(servico, bloco, pedido, h))
    return {"versao": VERSAO_RECIBO, "servico": servico.hex(), "bloco": bloco, "pedido": pedido.hex(),
            "chave_publica": chave.hex(), "na_cadeia": bool(na_cadeia), "assinatura": sig.hex(),
            "hash_pagamento": h.hex(), "assinatura_hash": sig_h.hex()}


def conferir_recibo(r: dict, servico_esperado: str | None = None) -> None:
    """Levanta ValueError se o recibo não for válido (ou não for do serviço esperado)."""
    if r.get("versao") == 1:
        na_cadeia = None
    elif r.get("versao") == VERSAO_RECIBO and isinstance(r.get("na_cadeia"), bool):
        na_cadeia = r["na_cadeia"]
    else:
        raise ValueError("versão de recibo desconhecida")
    servico = bytes.fromhex(r["servico"])
    if servico_esperado is not None and r["servico"] != servico_esperado:
        raise ValueError("recibo assinado por outro serviço")
    pedido, chave = bytes.fromhex(r["pedido"]), bytes.fromhex(r["chave_publica"])
    secp.descomprimir(chave)
    if len(pedido) != TAM_ID:
        raise ValueError("id de pedido com tamanho errado")
    if not secp.verificar(servico, mensagem_recibo(servico, r["bloco"], pedido, chave, na_cadeia),
                          bytes.fromhex(r["assinatura"])):
        raise ValueError("assinatura do recibo não confere")


# ---------------- hash de pagamento (Lightning) ----------------
#
# Da chave privada sai também um "segredo de pagamento" (preimagem). O hash dele vai no
# recibo, assinado. Uma invoice Lightning com esse hash só pode ser recebida por quem
# conhece a preimagem, e ela só existe publicamente depois que a chave é revelada no bloco N.

def preimagem(privada: int) -> bytes:
    return secp.hash_marcado("cofrebtc/preimagem", privada.to_bytes(32, "big"))


def hash_pagamento(privada: int) -> bytes:
    return hashlib.sha256(preimagem(privada)).digest()


def mensagem_hash(servico: bytes, bloco: int, pedido: bytes, h: bytes) -> bytes:
    return secp.hash_marcado("cofrebtc/hash-pagamento", servico + _u32(bloco) + pedido + h)


def conferir_hash_pagamento(r: dict) -> bytes:
    """Confere a promessa assinada do hash de pagamento; devolve o hash."""
    if "hash_pagamento" not in r:
        raise ValueError("este recibo não traz hash de pagamento")
    servico, pedido, h = bytes.fromhex(r["servico"]), bytes.fromhex(r["pedido"]), bytes.fromhex(r["hash_pagamento"])
    if len(h) != 32 or not secp.verificar(servico, mensagem_hash(servico, r["bloco"], pedido, h),
                                          bytes.fromhex(r["assinatura_hash"])):
        raise ValueError("assinatura do hash de pagamento não confere")
    return h


# ---------------- publicação ----------------

def resumo_publicacao(bloco: int, entradas: list[tuple[bytes, int]]) -> bytes:
    """Resumo que vai ao OP_RETURN: independe da formatação do arquivo JSON."""
    h = hashlib.sha256(b"cofrebtc-publicacao-v1" + _u32(bloco) + _u32(len(entradas)))
    for pedido, priv in sorted(entradas):
        h.update(pedido + priv.to_bytes(32, "big"))
    return h.digest()


def arquivo_publicacao(mestre: bytes, bloco: int, pedidos: list[bytes]) -> dict:
    """Arquivo com as chaves privadas de todos os pedidos pagos para o bloco."""
    ks = chave_do_servico(mestre)
    servico = secp.xonly(ks)
    entradas = [(p, chave_privada(mestre, bloco, p)) for p in sorted(pedidos)]
    resumo = resumo_publicacao(bloco, entradas)
    sig = secp.assinar(ks, secp.hash_marcado("cofrebtc/publicacao", servico + _u32(bloco) + resumo))
    return {"versao": VERSAO, "servico": servico.hex(), "bloco": bloco, "resumo": resumo.hex(),
            "assinatura": sig.hex(),
            "chaves": [{"pedido": p.hex(), "chave_publica": secp.publica(k).hex(),
                        "chave_privada": k.to_bytes(32, "big").hex()} for p, k in entradas]}


def conferir_publicacao(arq: dict, servico_esperado: str | None = None) -> bytes:
    """Confere o arquivo inteiro (assinatura e cada par de chaves) e devolve o resumo,
    que deve ser o mesmo da marca na cadeia."""
    if arq.get("versao") != VERSAO:
        raise ValueError("versão de publicação desconhecida")
    if servico_esperado is not None and arq["servico"] != servico_esperado:
        raise ValueError("publicação assinada por outro serviço")
    servico, bloco = bytes.fromhex(arq["servico"]), arq["bloco"]
    entradas = []
    for c in arq["chaves"]:
        k = int(c["chave_privada"], 16)
        if not secp.privada_valida(k) or secp.publica(k).hex() != c["chave_publica"]:
            raise ValueError(f"chave privada do pedido {c['pedido']} não corresponde à pública")
        entradas.append((bytes.fromhex(c["pedido"]), k))
    resumo = resumo_publicacao(bloco, entradas)
    if resumo.hex() != arq["resumo"]:
        raise ValueError("resumo não confere com as chaves")
    if not secp.verificar(servico, secp.hash_marcado("cofrebtc/publicacao", servico + _u32(bloco) + resumo),
                          bytes.fromhex(arq["assinatura"])):
        raise ValueError("assinatura da publicação não confere")
    return resumo


def privada_do_pedido(arq: dict, pedido: str) -> int | None:
    for c in arq["chaves"]:
        if c["pedido"] == pedido:
            return int(c["chave_privada"], 16)
    return None


def json_canonico(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# ---------------- lado do cliente: a própria derivação ----------------

def mensagem_posse(chave_servico_n: bytes, chave_cliente: bytes) -> bytes:
    return secp.hash_marcado("cofrebtc/posse", chave_servico_n + chave_cliente)


@dataclass(frozen=True)
class Combinada:
    """Cadeado de duas fechaduras: P_total = P_N (do serviço) + P_cliente.

    A prova de posse impede o "ataque da chave trapaceira": sem ela, um cliente
    poderia escolher P_cliente = Q - P_N, com Q que ele já controla, e abrir tudo
    sozinho antes do bloco N fingindo que depende do serviço.
    """
    recibo: dict
    chave_cliente: bytes  # 33 bytes
    prova_posse: bytes    # assinatura BIP340 da chave do cliente

    @property
    def chave_servico_n(self) -> bytes:
        return bytes.fromhex(self.recibo["chave_publica"])

    @property
    def total(self) -> bytes:
        return secp.comprimir(secp.somar(secp.descomprimir(self.chave_servico_n),
                                         secp.descomprimir(self.chave_cliente)))

    def to_dict(self) -> dict:
        return {"recibo": self.recibo, "chave_cliente": self.chave_cliente.hex(),
                "prova_posse": self.prova_posse.hex(), "chave_total": self.total.hex()}

    @classmethod
    def from_dict(cls, d: dict) -> "Combinada":
        c = cls(d["recibo"], bytes.fromhex(d["chave_cliente"]), bytes.fromhex(d["prova_posse"]))
        if "chave_total" in d and d["chave_total"] != c.total.hex():
            raise ValueError("chave_total não corresponde às partes")
        return c

    def conferir(self, servico_esperado: str | None = None) -> None:
        conferir_recibo(self.recibo, servico_esperado)
        pt = secp.descomprimir(self.chave_cliente)
        if not secp.verificar(pt[0].to_bytes(32, "big"), mensagem_posse(self.chave_servico_n, self.chave_cliente),
                              self.prova_posse):
            raise ValueError("prova de posse da chave do cliente não confere")


def combinar(recibo_: dict, priv_cliente: int) -> Combinada:
    pub = secp.publica(priv_cliente)
    prova = secp.assinar(priv_cliente, mensagem_posse(bytes.fromhex(recibo_["chave_publica"]), pub))
    return Combinada(recibo_, pub, prova)


def privada_total(priv_servico_n: int, priv_cliente: int) -> int:
    return (priv_servico_n + priv_cliente) % secp.N
