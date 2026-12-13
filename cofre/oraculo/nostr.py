"""Mensagens Nostr (NIP-01) e um "relay" de pasta para testes.

Uma mensagem Nostr é um JSON com: pubkey (chave x-only do autor), created_at (segundos),
kind (tipo), tags (etiquetas), content (texto), id (hash dos campos) e sig (assinatura
BIP340 do id). Os kinds abaixo são provisórios (ver docs/FICHA.md).

O relay de pasta guarda uma mensagem por arquivo (<id>.json). Serve para testar o protocolo
sem rede; um relay Nostr de verdade entra depois.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Iterable, Optional

from .. import secp

KIND_FICHA = 3880
KIND_ADOCAO = 3881
KIND_ATESTADO = 3882
KIND_ALERTA = 3883


def serializar(pubkey: str, created_at: int, kind: int, tags: list, content: str) -> bytes:
    # NIP-01: [0, pubkey, created_at, kind, tags, content], JSON sem espaços, UTF-8.
    return json.dumps([0, pubkey, created_at, kind, tags, content],
                      separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def calcular_id(ev: dict) -> str:
    return hashlib.sha256(serializar(ev["pubkey"], ev["created_at"], ev["kind"], ev["tags"],
                                     ev["content"])).hexdigest()


def criar(privada: int, kind: int, tags: list, content: str, created_at: Optional[int] = None) -> dict:
    ev = {"pubkey": secp.xonly(privada).hex(), "created_at": int(time.time() if created_at is None else created_at),
          "kind": kind, "tags": tags, "content": content}
    ev["id"] = calcular_id(ev)
    ev["sig"] = secp.assinar(privada, bytes.fromhex(ev["id"]), os.urandom(32)).hex()
    return ev


def conferir(ev: dict) -> None:
    """Levanta ValueError se o id ou a assinatura não conferem."""
    try:
        campos_ok = (isinstance(ev["pubkey"], str) and isinstance(ev["created_at"], int)
                     and isinstance(ev["kind"], int) and isinstance(ev["tags"], list)
                     and isinstance(ev["content"], str))
    except KeyError as e:
        raise ValueError(f"mensagem sem o campo {e}") from None
    if not campos_ok:
        raise ValueError("mensagem com campos de tipo errado")
    if calcular_id(ev) != ev.get("id"):
        raise ValueError("id da mensagem não confere")
    if not secp.verificar(bytes.fromhex(ev["pubkey"]), bytes.fromhex(ev["id"]), bytes.fromhex(ev.get("sig", ""))):
        raise ValueError("assinatura da mensagem não confere")


def etiqueta(ev: dict, nome: str) -> list[str]:
    """Todos os valores da etiqueta `nome` (primeiro elemento depois do nome)."""
    return [t[1] for t in ev["tags"] if len(t) >= 2 and t[0] == nome]


class RelayPasta:
    """Relay de mentira: uma pasta com uma mensagem por arquivo."""

    def __init__(self, pasta: str | os.PathLike):
        self.pasta = Path(pasta)
        self.pasta.mkdir(parents=True, exist_ok=True)

    def publicar(self, ev: dict) -> str:
        conferir(ev)
        caminho = self.pasta / f"{ev['id']}.json"
        if not caminho.exists():
            tmp = caminho.with_suffix(".tmp")
            tmp.write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(caminho)
        return ev["id"]

    def buscar(self, kinds: Optional[Iterable[int]] = None, e: Optional[str] = None,
               autor: Optional[str] = None) -> list[dict]:
        """Mensagens válidas, em ordem de created_at. Mensagens inválidas são ignoradas."""
        kinds = set(kinds) if kinds is not None else None
        saida = []
        for arq in sorted(self.pasta.glob("*.json")):
            try:
                ev = json.loads(arq.read_text(encoding="utf-8"))
                conferir(ev)
            except (ValueError, OSError):
                continue
            if kinds is not None and ev["kind"] not in kinds:
                continue
            if e is not None and e not in etiqueta(ev, "e"):
                continue
            if autor is not None and ev["pubkey"] != autor:
                continue
            saida.append(ev)
        saida.sort(key=lambda ev: (ev["created_at"], ev["id"]))
        return saida

    def obter(self, id_: str) -> Optional[dict]:
        arq = self.pasta / f"{id_}.json"
        if not arq.exists():
            return None
        ev = json.loads(arq.read_text(encoding="utf-8"))
        conferir(ev)
        return ev
