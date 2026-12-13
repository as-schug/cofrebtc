"""Selar uma mensagem que só abre se um resultado acontecer, atestado por m de n oráculos.

Como funciona:
  1. Sorteia-se uma chave t e a mensagem é selada para T = t·G (o selo de sempre).
  2. t é cortada em n pedaços (divisão de segredo de Shamir): quaisquer m pedaços
     reconstroem t; com menos de m, não se sabe nada sobre ela.
  3. O pedaço j é selado para a chave pública do resultado escolhido no oráculo j
     (S_i da adoção dele). Só o atestado desse resultado, por esse oráculo, abre o pedaço.
  4. Com m atestados do resultado, juntam-se m pedaços, refaz-se t e abre-se a mensagem.

Com um oráculo só, é m = n = 1. Para garantir que só um resultado possa abrir, use m maior
que a metade de n (docs/FICHA.md, "Vários oráculos").
"""
from __future__ import annotations

import secrets

from .. import secp, selo
from . import consulta
from . import nostr

VERSAO = 0


def _polinomio(segredo: int, minimo: int) -> list[int]:
    return [segredo] + [secrets.randbelow(secp.N - 1) + 1 for _ in range(minimo - 1)]


def _avaliar(coef: list[int], x: int) -> int:
    y = 0
    for c in reversed(coef):
        y = (y * x + c) % secp.N
    return y


def juntar(pedacos: list[tuple[int, int]]) -> int:
    """Interpolação de Lagrange no zero: refaz o segredo a partir de m pedaços (x, y)."""
    xs = [x for x, _ in pedacos]
    if len(set(xs)) != len(xs):
        raise ValueError("pedaços repetidos")
    total = 0
    for j, (xj, yj) in enumerate(pedacos):
        num = den = 1
        for m, xm in enumerate(xs):
            if m != j:
                num = num * xm % secp.N
                den = den * (xm - xj) % secp.N
        total = (total + yj * num * pow(den, -1, secp.N)) % secp.N
    return total


def selar(relay: nostr.RelayPasta, ficha_id: str, oraculos: list[str], resultado: int | str,
          mensagem: bytes, minimo: int = 1) -> dict:
    fi = consulta.ficha(relay, ficha_id)
    if isinstance(resultado, str):
        if resultado not in fi.resultados:
            raise ValueError(f"resultado desconhecido: {resultado!r}")
        resultado = fi.resultados.index(resultado)
    if not 0 <= resultado < len(fi.resultados):
        raise ValueError("índice de resultado fora da lista")
    if len(set(oraculos)) != len(oraculos) or not oraculos:
        raise ValueError("informe um ou mais oráculos, sem repetir")
    if not 1 <= minimo <= len(oraculos):
        raise ValueError(f"o mínimo precisa estar entre 1 e {len(oraculos)}")

    adocoes = []
    for o in oraculos:
        ad = consulta.adocao(relay, fi, o)
        if ad is None:
            raise ValueError(f"o oráculo {o[:8]} não adotou esta ficha (antes do momento)")
        adocoes.append(ad)

    t = secrets.randbelow(secp.N - 1) + 1
    coef = _polinomio(t, minimo)
    pedacos = []
    for j, ad in enumerate(adocoes, start=1):
        ponto = ad.pontos(fi)[resultado]
        pedacos.append({"oraculo": ad.oraculo, "adocao": ad.id, "x": j,
                        "selo": selo.selar(ponto, _avaliar(coef, j).to_bytes(32, "big"))})
    return {"v": VERSAO, "tipo": "selo-por-resultado", "ficha": fi.id, "titulo": fi.dados["titulo"],
            "resultado": resultado, "texto": fi.resultados[resultado], "minimo": minimo,
            "pedacos": pedacos, "mensagem": selo.selar(secp.publica(t), mensagem)}


def situacao(relay: nostr.RelayPasta, s: dict) -> dict:
    """Quantos pedaços já podem ser abertos e o que cada oráculo atestou."""
    fi = consulta.ficha(relay, s["ficha"])
    abertos, outros = [], {}
    for p in s["pedacos"]:
        ad = consulta.adocao_por_id(relay, fi, p["adocao"])
        if ad is None or ad.oraculo != p["oraculo"]:
            continue
        for at in consulta.atestados(relay, fi, ad):
            if at.resultado == s["resultado"]:
                y = int.from_bytes(selo.abrir(p["selo"], at.segredo), "big")
                abertos.append((p["x"], y))
                break
            outros.setdefault(at.texto, []).append(p["oraculo"])
    return {"abertos": abertos, "outros": outros}


def abrir(relay: nostr.RelayPasta, s: dict) -> bytes:
    if s.get("v") != VERSAO or s.get("tipo") != "selo-por-resultado":
        raise ValueError("isto não é um selo por resultado (versão 0)")
    st = situacao(relay, s)
    m = s["minimo"]
    if len(st["abertos"]) < m:
        msg = (f"ainda não abre: {len(st['abertos'])} de {m} atestado(s) necessário(s) "
               f"para \"{s['texto']}\"")
        if st["outros"]:
            msg += "; atestaram outro resultado: " + "; ".join(
                f"\"{t}\" ({len(os_)})" for t, os_ in st["outros"].items())
        raise ValueError(msg)
    t = juntar(st["abertos"][:m])
    return selo.abrir(s["mensagem"], t)
