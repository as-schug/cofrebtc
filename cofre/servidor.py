"""Servidor HTTP do cofre.

    python -m cofre.servidor --bitcoin-pasta <datadir do regtest> --preco 1000 \
        --lnd-pasta <pasta do LND> --lnd-porta 8081 --simular-pagamento

Fora da regtest (--rede signet, testnet4, test ou main) ele só sobe com
--aceito-riscos, depois de mostrar os riscos deste protótipo.

API (JSON):
    GET  /api/info                    serviço, altura, preço, blocos permitidos
    POST /api/pedidos                 {"bloco": N, "forma": "ln"|"onchain"|"simulado", "na_cadeia": false}
    GET  /api/pedidos/<id>            estado; com o recibo depois de pago
    POST /api/pedidos/<id>/simular    marca como pago (só com --simular-pagamento)
    GET  /api/blocos                  últimas publicações
    GET  /api/blocos/<N>              arquivo com as chaves privadas do bloco N
    GET  /api/fila                    elos da fila de publicações na cadeia
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .cadeia import CadeiaBitcoind
from .chaves import chave_do_servico
from .nos import BitcoinRPC, LndREST, conectar_no, garantir_carteira
from .pagamentos import Lightning, OnChain, Simulado
from .servico import Cofre, ErroPedido, carregar_mestre, conectar

WEB = Path(__file__).resolve().parent / "web"
TIPOS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8"}


def criar_handler(cofre: Cofre, simulado: Simulado | None, rede: str = "regtest"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # silencioso
            pass

        def _json(self, codigo: int, obj) -> None:
            corpo = json.dumps(obj, ensure_ascii=False, default=str).encode()
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)

        def _estatico(self, nome: str) -> None:
            arq = (WEB / nome).resolve()
            if arq.parent != WEB or not arq.is_file():
                return self._json(404, {"erro": "não encontrado"})
            corpo = arq.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", TIPOS.get(arq.suffix, "application/octet-stream"))
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self):
            caminho = self.path.split("?")[0]
            try:
                if caminho == "/":
                    return self._estatico("index.html")
                if caminho == "/api/info":
                    return self._json(200, {**cofre.info(), "simulado": simulado is not None, "rede": rede})
                if m := re.fullmatch(r"/api/pedidos/([0-9a-f]{32})", caminho):
                    return self._json(200, cofre.pedido(m[1]))
                if caminho == "/api/fila":
                    return self._json(200, cofre.elos())
                if caminho == "/api/blocos":
                    return self._json(200, cofre.publicacoes())
                if m := re.fullmatch(r"/api/blocos/(\d{1,10})", caminho):
                    arq = cofre.publicacao(int(m[1]))
                    if arq is None:
                        return self._json(404, {"erro": "bloco ainda não publicado (ou sem pedidos pagos)"})
                    return self._json(200, arq)
                if re.fullmatch(r"/[a-z]+\.(js|css|html)", caminho):
                    return self._estatico(caminho[1:])
                return self._json(404, {"erro": "não encontrado"})
            except KeyError:
                return self._json(404, {"erro": "pedido não encontrado"})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"erro": str(e)})

        def do_POST(self):
            caminho = self.path.split("?")[0]
            try:
                tamanho = int(self.headers.get("Content-Length") or 0)
                if tamanho > 10_000:
                    return self._json(413, {"erro": "corpo grande demais"})
                corpo = json.loads(self.rfile.read(tamanho) or b"{}")
                if caminho == "/api/pedidos":
                    return self._json(201, cofre.criar_pedido(corpo.get("bloco"), corpo.get("forma", "ln"),
                                                              corpo.get("na_cadeia", False)))
                if m := re.fullmatch(r"/api/pedidos/([0-9a-f]{32})/simular", caminho):
                    if simulado is None:
                        return self._json(403, {"erro": "servidor sem --simular-pagamento"})
                    row = cofre._linha(m[1])
                    if row["forma"] != "simulado":
                        return self._json(400, {"erro": "pedido não usa pagamento simulado"})
                    simulado.pagar(row["cobranca_id"], row["sats"])
                    return self._json(200, cofre.pedido(m[1]))
                return self._json(404, {"erro": "não encontrado"})
            except (ErroPedido, ValueError) as e:
                return self._json(400, {"erro": str(e)})
            except KeyError:
                return self._json(404, {"erro": "pedido não encontrado"})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"erro": str(e)})

    return Handler


def laco(cofre: Cofre, parar: threading.Event, intervalo: float = 2.0) -> None:
    while not parar.wait(intervalo):
        try:
            for b in cofre.tick():
                print(f"bloco {b}: chaves publicadas", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"erro no tick: {e}", file=sys.stderr, flush=True)


def minerador(rpc: BitcoinRPC, carteira: BitcoinRPC, segundos: float, parar: threading.Event) -> None:
    endereco = carteira.getnewaddress()
    while not parar.wait(segundos):
        try:
            rpc.generatetoaddress(1, endereco)
        except Exception as e:  # noqa: BLE001
            print(f"erro ao minerar: {e}", file=sys.stderr, flush=True)


RISCOS = """\
Este é um protótipo. Fora da regtest, saiba que:
  - a criptografia é Python puro, sem proteção contra ataques de tempo, e a cifra
    do selo não foi auditada;
  - nem o serviço nem o vigia tratam reorganizações da cadeia;
  - o reembolso de quem paga depois do bloco é manual;
  - o arquivo do segredo mestre não tem backup nem divisão entre guardiões: perdê-lo
    impede publicar as chaves já vendidas;
  - cobrar por um serviço com dinheiro real pode ter implicações legais."""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="cofrebtc: chaves com data marcada")
    ap.add_argument("--rede", default="regtest", choices=["regtest", "signet", "testnet4", "test", "main"])
    ap.add_argument("--aceito-riscos", action="store_true", help="necessário fora da regtest")
    ap.add_argument("--bitcoin-pasta", required=True, help="pasta de dados do bitcoind")
    ap.add_argument("--rpc-porta", type=int, help="padrão: a porta da rede escolhida")
    ap.add_argument("--carteira", default="cofre", help="carteira que paga a marca e recebe on-chain")
    ap.add_argument("--lnd-pasta", help="pasta do LND do serviço (ativa Lightning)")
    ap.add_argument("--lnd-porta", type=int, default=8081, help="porta REST do LND")
    ap.add_argument("--db", default=".dados/cofre.sqlite3")
    ap.add_argument("--mestre", help="arquivo do segredo mestre (padrão: ao lado do banco)")
    ap.add_argument("--preco", type=int, default=1000, help="preço por chave, em sats")
    ap.add_argument("--margem", type=int, default=6, help="mínimo de blocos à frente")
    ap.add_argument("--taxa-cadeia", type=int, default=2000,
                    help="adicional, em sats, para gravar a chave na blockchain (0 desliga a opção)")
    ap.add_argument("--simular-pagamento", action="store_true", help="aceita pagamento simulado (demonstração)")
    ap.add_argument("--auto-minerar", type=float, default=0, help="minera 1 bloco a cada N segundos")
    ap.add_argument("--porta", type=int, default=8020)
    a = ap.parse_args(argv)
    for f in (sys.stdout, sys.stderr):  # console do Windows não usa UTF-8 por padrão
        if hasattr(f, "reconfigure") and (f.encoding or "").lower() != "utf-8":
            f.reconfigure(encoding="utf-8")

    if a.rede != "regtest":
        print(RISCOS, file=sys.stderr, flush=True)
        if not a.aceito_riscos:
            sys.exit(f"\nPara rodar na rede '{a.rede}' mesmo assim, acrescente --aceito-riscos.")
        if a.auto_minerar > 0:
            sys.exit("--auto-minerar só funciona na regtest")
        if a.simular_pagamento:
            print("AVISO: com --simular-pagamento, qualquer um recebe chaves sem pagar.", file=sys.stderr)
    rpc = conectar_no(a.bitcoin_pasta, a.rede, a.rpc_porta)
    carteira = garantir_carteira(rpc, a.carteira)
    formas: dict = {"onchain": OnChain(carteira)}
    if a.lnd_pasta:
        formas["ln"] = Lightning(LndREST.da_pasta(a.lnd_pasta, a.lnd_porta, a.rede))
    simulado = Simulado() if a.simular_pagamento else None
    if simulado:
        formas["simulado"] = simulado

    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    mestre = carregar_mestre(Path(a.mestre) if a.mestre else Path(a.db).with_name("mestre.chave"))
    cadeia = CadeiaBitcoind(rpc, carteira, chave_do_servico(mestre))
    cofre = Cofre(conectar(a.db), mestre, cadeia, formas, a.preco, margem_blocos=a.margem,
                  taxa_cadeia_sats=a.taxa_cadeia or None)

    parar = threading.Event()
    threading.Thread(target=laco, args=(cofre, parar), daemon=True).start()
    if a.auto_minerar > 0:
        threading.Thread(target=minerador, args=(rpc, carteira, a.auto_minerar, parar), daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.porta), criar_handler(cofre, simulado, a.rede))
    print(f"cofrebtc em http://127.0.0.1:{a.porta}  rede {a.rede}  serviço {cofre.servico}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        parar.set()
        srv.server_close()
        time.sleep(0.1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
