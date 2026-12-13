"""Leituras comuns no relay: ficha, adoção válida de um oráculo e os atestados dela."""
from __future__ import annotations

from typing import Optional

from . import atestado as A
from . import ficha as F
from . import nostr


def ficha(relay: nostr.RelayPasta, ficha_id: str) -> F.Ficha:
    ev = relay.obter(ficha_id)
    if ev is None:
        raise ValueError(f"ficha {ficha_id[:8]} não está no relay")
    return F.ler(ev)


def adocao(relay: nostr.RelayPasta, fi: F.Ficha, oraculo: str) -> Optional[A.Adocao]:
    """Primeira adoção válida do oráculo, datada antes do momento."""
    for ev in relay.buscar(kinds=[nostr.KIND_ADOCAO], e=fi.id, autor=oraculo):
        try:
            ad = A.ler_adocao(ev, fi)
        except ValueError:
            continue
        if ad.created_at < fi.momento:
            return ad
    return None


def adocao_por_id(relay: nostr.RelayPasta, fi: F.Ficha, adocao_id: str) -> Optional[A.Adocao]:
    ev = relay.obter(adocao_id)
    if ev is None:
        return None
    try:
        return A.ler_adocao(ev, fi)
    except ValueError:
        return None


def atestados(relay: nostr.RelayPasta, fi: F.Ficha, ad: A.Adocao) -> list[A.Atestado]:
    """Atestados válidos da adoção, datados entre o momento e o limite.

    Mais de um resultado na lista quer dizer que o oráculo trapaceou (e revelou a chave)."""
    saida = []
    for ev in relay.buscar(kinds=[nostr.KIND_ATESTADO], e=ad.id, autor=ad.oraculo):
        try:
            at = A.ler_atestado(ev, fi, ad)
        except ValueError:
            continue
        if fi.momento <= at.created_at <= fi.limite:
            saida.append(at)
    return saida
