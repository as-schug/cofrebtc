"""Linha de comando do oráculo de eventos (rascunho do protocolo em docs/FICHA.md).

    python -m cofre.oraculo chave    --arquivo eu.chave
    python -m cofre.oraculo ficha    --arquivo ficha.json --chave eu.chave --relay PASTA
    python -m cofre.oraculo adotar   --ficha ID --chave oraculo.chave --relay PASTA
    python -m cofre.oraculo atestar  --ficha ID --resultado "Fulano" --chave oraculo.chave --relay PASTA
    python -m cofre.oraculo ver      --ficha ID --relay PASTA
    python -m cofre.oraculo vigiar   --relay PASTA [--estado vigia.json] [--chave vigia.chave] [--uma-vez]

Usar o resultado (passo 4):
    python -m cofre.oraculo selar    --ficha ID --oraculo PUB [--oraculo PUB2 ...] [--minimo M]
                                     --resultado "Fulano" --mensagem "texto" --saida selo.json --relay PASTA
    python -m cofre.oraculo abrir    --selo selo.json --relay PASTA
    python -m cofre.oraculo cobrar   --ficha ID --oraculo PUB --resultado "Fulano" --sats 5000
                                     --lnd-pasta P --lnd-porta 8081 --relay PASTA
    python -m cofre.oraculo conferir-invoice --ficha ID --oraculo PUB --resultado "Fulano"
                                     --invoice lnbc... --lnd-pasta P --lnd-porta 8082 --relay PASTA
    python -m cofre.oraculo liberar  --ficha ID --oraculo PUB --resultado "Fulano"
                                     --lnd-pasta P --lnd-porta 8081 --relay PASTA [--aguardar]

O "relay" por enquanto é uma pasta (uma mensagem por arquivo); um relay Nostr de verdade
entra depois. Arquivos .chave guardam uma chave privada: não os compartilhe.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from pathlib import Path

from .. import secp
from ..nos import REDES, ErroLnd, LndREST
from . import atestado as A
from . import ficha as F
from . import nostr, pagamento, selo_resultado
from .vigia import VigiaOraculos, placar


def ler_chave(caminho: str) -> int:
    try:
        k = int(Path(caminho).read_text(encoding="utf-8").strip(), 16)
    except (OSError, ValueError):
        raise SystemExit(f"não consegui ler a chave em {caminho}") from None
    if not secp.privada_valida(k):
        raise SystemExit("chave fora do intervalo")
    return k


def _ficha(relay: nostr.RelayPasta, id_: str) -> F.Ficha:
    ev = relay.obter(id_)
    if ev is None:
        raise SystemExit(f"ficha {id_} não está no relay")
    return F.ler(ev)


def _adocao_de(relay: nostr.RelayPasta, fi: F.Ficha, oraculo: str) -> A.Adocao:
    for ev in relay.buscar(kinds=[nostr.KIND_ADOCAO], e=fi.id, autor=oraculo):
        try:
            return A.ler_adocao(ev, fi)
        except ValueError:
            continue
    raise SystemExit("este oráculo não adotou a ficha")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cofre.oraculo", description="oráculo de eventos (rascunho v0)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("chave", help="cria uma chave nova")
    p.add_argument("--arquivo", required=True)
    p = sub.add_parser("ficha", help="publica uma ficha (a pergunta)")
    p.add_argument("--arquivo", required=True)
    for nome in ("adotar", "atestar", "ver"):
        q = sub.add_parser(nome)
        q.add_argument("--ficha", required=True)
    sub.choices["atestar"].add_argument("--resultado", required=True, help="texto do resultado ou posição (0, 1, ...)")
    sub.choices["atestar"].add_argument("--evidencia", action="append", default=[], help="URL vista na fonte")
    for nome in ("adotar", "atestar"):
        sub.choices[nome].add_argument("--forcar", action="store_true",
                                       help="publica mesmo fora do prazo (só para demonstrar os alertas)")
    p = sub.add_parser("vigiar", help="confere fichas, adoções e atestados")
    p.add_argument("--estado")
    p.add_argument("--uma-vez", action="store_true")
    p.add_argument("--intervalo", type=float, default=10)
    p.add_argument("--tolerancia", type=int, default=600)
    p = sub.add_parser("selar", help="sela uma mensagem que só abre se o resultado for atestado")
    p.add_argument("--ficha", required=True)
    p.add_argument("--oraculo", action="append", required=True, help="chave pública do oráculo (repita para uma junta)")
    p.add_argument("--minimo", type=int, default=1, help="quantos oráculos precisam atestar o resultado")
    p.add_argument("--resultado", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--mensagem")
    g.add_argument("--arquivo")
    p.add_argument("--saida", required=True)
    p = sub.add_parser("abrir", help="abre um selo por resultado, se já houver atestados suficientes")
    p.add_argument("--selo", required=True)
    p.add_argument("--saida", help="grava a mensagem num arquivo (em vez de mostrar)")
    for nome, ajuda in (("cobrar", "quem recebe: invoice recebível só se o resultado acontecer"),
                        ("conferir-invoice", "quem paga: confere a invoice antes de pagar"),
                        ("liberar", "quem recebe: conclui ou cancela conforme o atestado")):
        q = sub.add_parser(nome, help=ajuda)
        q.add_argument("--ficha", required=True)
        q.add_argument("--oraculo", required=True)
        q.add_argument("--resultado", required=True)
        q.add_argument("--lnd-pasta", required=True)
        q.add_argument("--lnd-porta", type=int, required=True)
        q.add_argument("--rede", default="regtest", choices=list(REDES))
    sub.choices["cobrar"].add_argument("--sats", type=int, required=True)
    sub.choices["conferir-invoice"].add_argument("--invoice", required=True)
    sub.choices["liberar"].add_argument("--aguardar", action="store_true")
    sub.choices["liberar"].add_argument("--intervalo", type=float, default=10)
    for nome in ("ficha", "adotar", "atestar", "ver", "vigiar", "selar", "abrir", "cobrar", "conferir-invoice",
                 "liberar"):
        sub.choices[nome].add_argument("--relay", required=True, help="pasta que faz o papel do relay")
    for nome in ("ficha", "adotar", "atestar"):
        sub.choices[nome].add_argument("--chave", required=True)
    sub.choices["vigiar"].add_argument("--chave", help="assina e publica os alertas com esta chave")
    a = ap.parse_args(argv)
    for f in (sys.stdout, sys.stderr):
        if hasattr(f, "reconfigure") and (f.encoding or "").lower() != "utf-8":
            f.reconfigure(encoding="utf-8")

    try:
        if a.cmd == "chave":
            arq = Path(a.arquivo)
            if arq.exists():
                raise SystemExit(f"{arq} já existe: não vou sobrescrever uma chave")
            k = secrets.randbelow(secp.N - 1) + 1
            arq.write_text(f"{k:064x}\n", encoding="utf-8")
            print(f"chave pública (Nostr, hex): {secp.xonly(k).hex()}")
            return 0

        relay = nostr.RelayPasta(a.relay)
        agora = int(time.time())
        if a.cmd == "ficha":
            dados = json.loads(Path(a.arquivo).read_text(encoding="utf-8"))
            ev = F.mensagem(ler_chave(a.chave), dados)
            relay.publicar(ev)
            fi = F.ler(ev)
            print(f"publicada: {fi.nome}\nid (nome do evento): {fi.id}")
        elif a.cmd == "adotar":
            fi = _ficha(relay, a.ficha)
            if agora >= fi.momento and not a.forcar:
                raise SystemExit("o momento da ficha já passou: uma adoção agora não vale")
            ev = A.adotar(ler_chave(a.chave), fi)
            relay.publicar(ev)
            ad = A.ler_adocao(ev, fi)
            print(f"adotada: {fi.nome}\nchave pública de cada resultado:")
            for t, pt in zip(fi.resultados, ad.pontos(fi)):
                print(f"  {t:>20}: {pt.hex()}")
        elif a.cmd == "atestar":
            fi = _ficha(relay, a.ficha)
            if not (fi.momento <= agora <= fi.limite) and not a.forcar:
                raise SystemExit("fora do prazo: só se atesta entre o momento e o limite da ficha")
            k = ler_chave(a.chave)
            ad = _adocao_de(relay, fi, secp.xonly(k).hex())
            res = int(a.resultado) if a.resultado.isdigit() else a.resultado
            evid = [{"url": u, "horario": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} for u in a.evidencia]
            ev = A.atestar(k, fi, ad, res, evid)
            relay.publicar(ev)
            print(f"atestado: {fi.nome} -> \"{A.ler_atestado(ev, fi, ad).texto}\"")
        elif a.cmd == "ver":
            fi = _ficha(relay, a.ficha)
            d = fi.dados
            print(f"{fi.nome}\n  pergunta: {d['pergunta']}\n  resultados: {' | '.join(fi.resultados)}")
            print(f"  fontes ({d['regra_fontes']}): {', '.join(x['nome'] for x in d['fontes'])}")
            print(f"  momento: {d['momento']}   limite: {d['limite']}")
            for c in d["casos"]:
                print(f"  caso: {c}")
            adotantes = {ev["pubkey"] for ev in relay.buscar(kinds=[nostr.KIND_ADOCAO], e=fi.id)}
            print(f"  oráculos que adotaram: {len(adotantes)}")
            for t, os_ in placar(relay, fi.id).items():
                print(f"  atestado \"{t}\": {len(os_)} oráculo(s)")
        elif a.cmd == "vigiar":
            v = VigiaOraculos(relay, a.estado, ler_chave(a.chave) if a.chave else None, a.tolerancia)
            while True:
                for ev in v.passo():
                    marca = "ALERTA" if ev["tipo"].startswith("alerta") else "ok"
                    print(f"[{marca}] {ev['texto']}", flush=True)
                if a.uma_vez:
                    break
                time.sleep(a.intervalo)
        elif a.cmd == "selar":
            msg = a.mensagem.encode("utf-8") if a.mensagem is not None else Path(a.arquivo).read_bytes()
            n = len(a.oraculo)
            if n > 1 and 2 * a.minimo <= n:
                print(f"aviso: com {a.minimo} de {n}, dois resultados diferentes poderiam abrir se houver "
                      "trapaceiros; para garantir um só, use mais da metade", file=sys.stderr)
            res = int(a.resultado) if a.resultado.isdigit() else a.resultado
            s = selo_resultado.selar(relay, a.ficha, a.oraculo, res, msg, a.minimo)
            Path(a.saida).write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
            print(f"selado em {a.saida}: abre se {a.minimo} de {n} oráculo(s) atestarem \"{s['texto']}\"")
        elif a.cmd == "abrir":
            s = json.loads(Path(a.selo).read_text(encoding="utf-8"))
            msg = selo_resultado.abrir(relay, s)
            if a.saida:
                Path(a.saida).write_bytes(msg)
                print(f"aberto: {len(msg)} bytes gravados em {a.saida}")
            else:
                print(msg.decode("utf-8", errors="replace"))
        elif a.cmd in ("cobrar", "conferir-invoice", "liberar"):
            lnd = LndREST.da_pasta(a.lnd_pasta, a.lnd_porta, a.rede)
            res = int(a.resultado) if a.resultado.isdigit() else a.resultado
            if a.cmd == "cobrar":
                print(json.dumps(pagamento.cobrar(lnd, relay, a.ficha, a.oraculo, res, a.sats), indent=2,
                                 ensure_ascii=False))
            elif a.cmd == "conferir-invoice":
                c = pagamento.conferir(lnd, relay, a.ficha, a.oraculo, res, a.invoice)
                print(f"ok: {c['sats']} sats, só podem ser recebidos se o oráculo atestar \"{c['resultado']}\" "
                      f"em {c['ficha']}; senão voltam")
            else:
                while True:
                    r = pagamento.liberar(lnd, relay, a.ficha, a.oraculo, res)
                    if r != "aguardando" or not a.aguardar:
                        break
                    time.sleep(a.intervalo)
                print(r)
    except ErroLnd as e:
        raise SystemExit(str(e)) from None
    except ValueError as e:
        raise SystemExit(str(e)) from None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
