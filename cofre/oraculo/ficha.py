"""Ficha do evento (versão 0): a pergunta, sem margem para dúvida.

A ficha é publicada como mensagem Nostr (kind 3880). O id dessa mensagem é o nome do evento.
Campos e regras em docs/FICHA.md.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from ..chaves import json_canonico
from . import nostr

VERSAO = 0
INDEFINIDO = "Indefinido"
CAMPOS = {"v", "titulo", "idioma", "pergunta", "tipo", "resultados", "numero", "fontes",
          "regra_fontes", "momento", "limite", "casos", "modelo"}
OBRIGATORIOS = {"v", "titulo", "idioma", "pergunta", "tipo", "fontes", "regra_fontes",
                "momento", "limite", "casos"}
_TITULO = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_DATA = "%Y-%m-%dT%H:%M:%SZ"


def instante(texto: str) -> int:
    """'2028-10-10T15:00:00Z' -> segundos desde 1970 (UTC)."""
    try:
        return int(datetime.strptime(texto, _DATA).replace(tzinfo=timezone.utc).timestamp())
    except (TypeError, ValueError):
        raise ValueError(f"data inválida (use AAAA-MM-DDTHH:MM:SSZ): {texto!r}") from None


def _texto(f: dict, campo: str) -> str:
    v = f.get(campo)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"'{campo}' precisa ser um texto não vazio")
    return v


def validar(f: dict) -> None:
    """Levanta ValueError explicando o primeiro problema encontrado."""
    if not isinstance(f, dict):
        raise ValueError("a ficha precisa ser um objeto JSON")
    faltam = OBRIGATORIOS - f.keys()
    if faltam:
        raise ValueError(f"faltam campos obrigatórios: {', '.join(sorted(faltam))}")
    sobram = f.keys() - CAMPOS
    if sobram:
        raise ValueError(f"campos desconhecidos na versão {VERSAO}: {', '.join(sorted(sobram))}")
    if f["v"] != VERSAO:
        raise ValueError(f"versão de ficha desconhecida: {f['v']!r}")
    if not _TITULO.match(_texto(f, "titulo")) or len(f["titulo"]) > 80:
        raise ValueError("'titulo' deve ter só letras minúsculas, números e hífens (até 80)")
    _texto(f, "idioma")
    _texto(f, "pergunta")

    if f["tipo"] == "lista":
        if "numero" in f:
            raise ValueError("ficha do tipo 'lista' não leva o campo 'numero'")
        r = f.get("resultados")
        if not isinstance(r, list) or not all(isinstance(x, str) and x.strip() for x in r):
            raise ValueError("'resultados' precisa ser uma lista de textos")
        if len(r) < 3:
            raise ValueError("'resultados' precisa de pelo menos dois resultados mais 'Indefinido'")
        if len(set(r)) != len(r):
            raise ValueError("'resultados' tem itens repetidos")
        if r[-1] != INDEFINIDO or INDEFINIDO in r[:-1]:
            raise ValueError("o último resultado precisa ser 'Indefinido' (e só ele)")
        regras = {"unica", "maioria"}
    elif f["tipo"] == "numero":
        if "resultados" in f:
            raise ValueError("ficha do tipo 'numero' não leva o campo 'resultados'")
        n = f.get("numero")
        if not isinstance(n, dict) or set(n) != {"unidade", "base", "digitos", "sinal", "precisao", "fora_da_faixa"}:
            raise ValueError("'numero' precisa de unidade, base, digitos, sinal, precisao e fora_da_faixa")
        if not (isinstance(n["unidade"], str) and n["unidade"]
                and isinstance(n["base"], int) and n["base"] >= 2
                and isinstance(n["digitos"], int) and 1 <= n["digitos"] <= 64
                and isinstance(n["sinal"], bool)
                and isinstance(n["precisao"], int) and n["precisao"] >= 0
                and n["fora_da_faixa"] == "satura"):
            raise ValueError("'numero' com valores inválidos")
        regras = {"unica", "mediana"}
    else:
        raise ValueError("'tipo' deve ser 'lista' ou 'numero'")

    fontes = f["fontes"]
    if not isinstance(fontes, list) or not fontes:
        raise ValueError("'fontes' precisa ter pelo menos uma fonte")
    for x in fontes:
        if not isinstance(x, dict) or not isinstance(x.get("nome"), str) or not x["nome"].strip() \
                or set(x) - {"nome", "url", "chave"} or not all(isinstance(v, str) for v in x.values()):
            raise ValueError("cada fonte precisa de 'nome' (e, opcionais, 'url' e 'chave', em texto)")
    if f["regra_fontes"] not in regras:
        raise ValueError(f"'regra_fontes' para o tipo {f['tipo']}: {' ou '.join(sorted(regras))}")
    if (f["regra_fontes"] == "unica") != (len(fontes) == 1):
        raise ValueError("'unica' exige exatamente uma fonte (e várias fontes exigem outra regra)")

    if instante(f["limite"]) <= instante(f["momento"]):
        raise ValueError("'limite' precisa ser depois de 'momento'")
    if not isinstance(f["casos"], list) or not all(isinstance(x, str) and x.strip() for x in f["casos"]):
        raise ValueError("'casos' precisa ser uma lista de textos (pode ser vazia)")
    if "modelo" in f:
        _texto(f, "modelo")


def hash_conteudo(f: dict) -> str:
    return hashlib.sha256(json_canonico(f).encode("utf-8")).hexdigest()


def mensagem(privada: int, f: dict, created_at: Optional[int] = None) -> dict:
    """Mensagem Nostr que publica a ficha, assinada pelo emissor."""
    validar(f)
    tags = [["x", hash_conteudo(f)], ["titulo", f["titulo"]], ["momento", f["momento"]], ["t", "ficha-evento"]]
    return nostr.criar(privada, nostr.KIND_FICHA, tags, json_canonico(f), created_at)


@dataclass(frozen=True)
class Ficha:
    id: str          # nome do evento (id da mensagem Nostr)
    autor: str       # chave x-only do emissor
    dados: dict
    momento: int     # segundos UTC
    limite: int

    @property
    def resultados(self) -> list[str]:
        return self.dados.get("resultados", [])

    @property
    def nome(self) -> str:
        return f"{self.dados['titulo']} #{self.id[:8]}"


def ler(ev: dict) -> Ficha:
    """Confere a mensagem e a ficha dentro dela."""
    nostr.conferir(ev)
    if ev["kind"] != nostr.KIND_FICHA:
        raise ValueError("esta mensagem não é uma ficha")
    try:
        f = json.loads(ev["content"])
    except json.JSONDecodeError:
        raise ValueError("o conteúdo da ficha não é JSON") from None
    validar(f)
    if json_canonico(f) != ev["content"]:
        raise ValueError("o conteúdo da ficha não está na forma canônica")
    if nostr.etiqueta(ev, "x") != [hash_conteudo(f)]:
        raise ValueError("a etiqueta 'x' não confere com o conteúdo")
    return Ficha(ev["id"], ev["pubkey"], f, instante(f["momento"]), instante(f["limite"]))
