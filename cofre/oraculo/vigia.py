"""Vigia de oráculos: lê fichas, adoções e atestados e confere as regras do protocolo.

O que ele confere (docs/FICHA.md):
  - ficha:    campos e regras da versão 0;
  - adoção:   feita antes do momento (pela data declarada E pela hora em que o vigia a viu
              pela primeira vez, para pegar datas falsas); um nonce só por oráculo e ficha;
  - atestado: assinatura contra o nonce anunciado; entre o momento e o limite; hash de
              pagamento prometido confere; um resultado só por oráculo;
  - calote:   oráculo adotou e não atestou até o limite;
  - junta:    oráculos que atestaram resultados diferentes para a mesma ficha.

Cada achado vira um evento {tipo, ficha, oraculo, texto}. Com uma chave, o vigia também
publica os alertas como mensagens assinadas (kind 3883): é a reputação pública dos oráculos.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Optional

from ..chaves import json_canonico
from . import atestado as A
from . import ficha as F
from . import nostr

TOLERANCIA_S = 600  # atraso aceitável entre a data declarada e a chegada da mensagem


def _curto(h: str) -> str:
    return h[:8]


class VigiaOraculos:
    def __init__(self, relay: nostr.RelayPasta, estado: Optional[str] = None,
                 chave: Optional[int] = None, tolerancia_s: int = TOLERANCIA_S,
                 relogio: Callable[[], float] = time.time):
        self.relay = relay
        self.arquivo = Path(estado) if estado else None
        self.chave = chave
        self.tolerancia = tolerancia_s
        self.relogio = relogio
        self.estado = {"visto": {}, "relatado": []}
        if self.arquivo and self.arquivo.exists():
            self.estado.update(json.loads(self.arquivo.read_text(encoding="utf-8")))
        self._relatado = set(self.estado["relatado"])

    # ---------------- apoio ----------------

    def _visto(self, ev: dict, agora: int) -> int:
        """Hora em que o vigia viu a mensagem pela primeira vez."""
        return self.estado["visto"].setdefault(ev["id"], agora)

    def _novo(self, saida: list, chave: str, tipo: str, ficha: str, texto: str,
              oraculo: Optional[str] = None, prova: Optional[dict] = None) -> None:
        if chave in self._relatado:
            return
        self._relatado.add(chave)
        self.estado["relatado"].append(chave)
        ev = {"tipo": tipo, "ficha": ficha, "oraculo": oraculo, "texto": texto}
        if prova:
            ev["prova"] = prova
        saida.append(ev)
        if self.chave is not None and tipo.startswith("alerta"):
            self._publicar_alerta(ev)

    def _publicar_alerta(self, ev: dict) -> None:
        conteudo = {"v": 0, **{k: v for k, v in ev.items() if v is not None}}
        tags = [["e", ev["ficha"]], ["t", "alerta-oraculo"], ["alerta", ev["tipo"]]]
        if ev.get("oraculo"):
            tags.append(["p", ev["oraculo"]])
        self.relay.publicar(nostr.criar(self.chave, nostr.KIND_ALERTA, tags, json_canonico(conteudo)))

    def _salvar(self) -> None:
        if self.arquivo:
            tmp = self.arquivo.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.estado, indent=1), encoding="utf-8")
            tmp.replace(self.arquivo)

    # ---------------- a rodada ----------------

    def passo(self) -> list[dict]:
        agora = int(self.relogio())
        saida: list[dict] = []
        mensagens = self.relay.buscar(kinds=[nostr.KIND_FICHA, nostr.KIND_ADOCAO, nostr.KIND_ATESTADO])
        for ev in mensagens:
            self._visto(ev, agora)

        fichas: dict[str, F.Ficha] = {}
        for ev in (m for m in mensagens if m["kind"] == nostr.KIND_FICHA):
            try:
                fi = F.ler(ev)
            except ValueError as e:
                self._novo(saida, f"ficha-invalida:{ev['id']}", "alerta_ficha", ev["id"],
                           f"ficha {_curto(ev['id'])} inválida: {e}")
                continue
            fichas[fi.id] = fi
            self._novo(saida, f"ficha:{fi.id}", "ficha", fi.id,
                       f"ficha {fi.nome}: \"{fi.dados['pergunta']}\" ({' | '.join(fi.resultados) or fi.dados['tipo']})")

        adocoes: dict[str, A.Adocao] = {}
        por_oraculo: dict[tuple[str, str], list[A.Adocao]] = {}
        for ev in (m for m in mensagens if m["kind"] == nostr.KIND_ADOCAO):
            fi = next((fichas[x] for x in nostr.etiqueta(ev, "e") if x in fichas), None)
            if fi is None:
                continue  # ficha ainda não apareceu (ou é inválida)
            quem = _curto(ev["pubkey"])
            try:
                ad = A.ler_adocao(ev, fi)
            except ValueError as e:
                self._novo(saida, f"adocao-invalida:{ev['id']}", "alerta_adocao", fi.id,
                           f"adoção {_curto(ev['id'])} do oráculo {quem} inválida: {e}", ev["pubkey"])
                continue
            visto = self._visto(ev, agora)
            if ad.created_at >= fi.momento or visto > fi.momento + self.tolerancia:
                quando = "datada depois do momento" if ad.created_at >= fi.momento else \
                    "datada antes, mas só apareceu depois do momento"
                self._novo(saida, f"adocao-tardia:{ad.id}", "alerta_adocao_tardia", fi.id,
                           f"oráculo {quem} adotou {fi.nome} tarde demais ({quando}): não vale", ad.oraculo)
                continue
            adocoes[ad.id] = ad
            por_oraculo.setdefault((fi.id, ad.oraculo), []).append(ad)
            self._novo(saida, f"adocao:{ad.id}", "adocao", fi.id, f"oráculo {quem} adotou {fi.nome}", ad.oraculo)

        for (fid, oraculo), lista in por_oraculo.items():
            if len({a.nonce for a in lista}) > 1:
                self._novo(saida, f"dois-nonces:{fid}:{oraculo}", "alerta_dois_nonces", fid,
                           f"oráculo {_curto(oraculo)} anunciou nonces diferentes para {fichas[fid].nome}: "
                           "poderia atestar resultados diferentes sem revelar a chave", oraculo)

        atestados: dict[tuple[str, str], list[A.Atestado]] = {}
        for ev in (m for m in mensagens if m["kind"] == nostr.KIND_ATESTADO):
            ad = next((adocoes[x] for x in nostr.etiqueta(ev, "e") if x in adocoes), None)
            if ad is None:
                continue
            fi, quem = fichas[ad.ficha], _curto(ev["pubkey"])
            try:
                at = A.ler_atestado(ev, fi, ad)
            except ValueError as e:
                self._novo(saida, f"atestado-invalido:{ev['id']}", "alerta_atestado", fi.id,
                           f"atestado {_curto(ev['id'])} do oráculo {quem} inválido: {e}", ev["pubkey"])
                continue
            visto = self._visto(ev, agora)
            if at.created_at < fi.momento or visto < fi.momento:
                self._novo(saida, f"atestado-cedo:{at.id}", "alerta_atestado_cedo", fi.id,
                           f"oráculo {quem} atestou {fi.nome} ANTES do momento: \"{at.texto}\"", at.oraculo)
            elif at.created_at > fi.limite or visto > fi.limite + self.tolerancia:
                self._novo(saida, f"atestado-tardio:{at.id}", "alerta_atestado_tardio", fi.id,
                           f"oráculo {quem} atestou {fi.nome} depois do limite: não vale", at.oraculo)
                continue
            if not A.conferir_hash(at, ad):
                self._novo(saida, f"hash:{at.id}", "alerta_hash", fi.id,
                           f"oráculo {quem}: o hash de pagamento prometido para \"{at.texto}\" não confere "
                           "(pagamentos Lightning nesse resultado não podem ser recebidos)", at.oraculo)
            atestados.setdefault((fi.id, at.oraculo), []).append(at)
            self._novo(saida, f"atestado:{at.id}", "atestado", fi.id,
                       f"oráculo {quem} atestou {fi.nome}: \"{at.texto}\"", at.oraculo)

        for (fid, oraculo), lista in atestados.items():
            distintos = {a.resultado: a for a in lista}
            if len(distintos) > 1:
                a, b = list(distintos.values())[:2]
                prova = {"atestados": [a.id, b.id]}
                try:
                    x = A.recuperar_chave(a, b, fichas[fid])
                    prova["chave_privada_do_oraculo"] = x.to_bytes(32, "big").hex()
                except ValueError:
                    pass
                self._novo(saida, f"dois-resultados:{fid}:{oraculo}", "alerta_dois_resultados", fid,
                           f"oráculo {_curto(oraculo)} atestou dois resultados para {fichas[fid].nome}: "
                           f"\"{a.texto}\" e \"{b.texto}\""
                           + (" — a chave privada dele foi revelada" if "chave_privada_do_oraculo" in prova else ""),
                           oraculo, prova)

        for (fid, oraculo) in por_oraculo:
            fi = fichas[fid]
            if (fid, oraculo) not in atestados and agora > fi.limite + self.tolerancia:
                self._novo(saida, f"calote:{fid}:{oraculo}", "alerta_calote", fid,
                           f"oráculo {_curto(oraculo)} adotou {fi.nome} e não atestou até o limite", oraculo)

        por_ficha: dict[str, dict[str, set]] = {}
        for (fid, oraculo), lista in atestados.items():
            for a in lista:
                por_ficha.setdefault(fid, {}).setdefault(a.texto, set()).add(oraculo)
        for fid, votos in por_ficha.items():
            if len(votos) > 1:
                resumo = "; ".join(f"\"{t}\": {', '.join(sorted(_curto(o) for o in os_))}" for t, os_ in sorted(votos.items()))
                chave = f"divergencia:{fid}:{json_canonico({t: sorted(v) for t, v in votos.items()})}"
                self._novo(saida, chave, "alerta_divergencia", fid,
                           f"oráculos divergem sobre {fichas[fid].nome}: {resumo}")

        self._salvar()
        return saida


def placar(relay: nostr.RelayPasta, ficha_id: str) -> dict[str, list[str]]:
    """Resultado -> oráculos que o atestaram (só atestados válidos de adoções válidas)."""
    ev_f = relay.obter(ficha_id)
    if ev_f is None:
        raise ValueError("ficha não encontrada")
    fi = F.ler(ev_f)
    saida: dict[str, list[str]] = {}
    adocoes = {}
    for ev in relay.buscar(kinds=[nostr.KIND_ADOCAO], e=fi.id):
        try:
            ad = A.ler_adocao(ev, fi)
        except ValueError:
            continue
        if ad.created_at < fi.momento:
            adocoes[ad.id] = ad
    for ev in relay.buscar(kinds=[nostr.KIND_ATESTADO], e=fi.id):
        ad = next((adocoes[x] for x in nostr.etiqueta(ev, "e") if x in adocoes), None)
        if ad is None:
            continue
        try:
            at = A.ler_atestado(ev, fi, ad)
        except ValueError:
            continue
        if fi.momento <= at.created_at <= fi.limite and at.oraculo not in saida.get(at.texto, []):
            saida.setdefault(at.texto, []).append(at.oraculo)
    return saida

