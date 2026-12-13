"""Ciclo completo num nó regtest de verdade: servidor HTTP, pagamento on-chain e
Lightning, recibo, selo, publicação no bloco escolhido e marca OP_RETURN.

Só roda com um bitcoind em regtest (txindex não é obrigatório). Variáveis:
    COFRE_BITCOIN_PASTA       pasta de dados do bitcoind (com o .cookie)
    COFRE_CARTEIRA_PAGADORA   carteira com saldo que paga como cliente (padrão: pagadora)
  Para Lightning (opcional), dois nós LND com canal pagador -> serviço:
    COFRE_LND_PASTA, COFRE_LND_PORTA                    nó do serviço
    COFRE_LND_PAGADOR_PASTA, COFRE_LND_PAGADOR_PORTA    nó do cliente
"""
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path

from cofre import chaves, cliente, fila
from cofre.cadeia import CadeiaBitcoind, conferir_elo
from cofre.nos import BitcoinRPC, LndREST, btc_para_sats, garantir_carteira
from cofre.pagamentos import Lightning, OnChain, Simulado
from cofre.servico import Cofre, conectar
from cofre.servidor import criar_handler
from cofre.vigia import Vigia, baixador

PASTA = os.environ.get("COFRE_BITCOIN_PASTA")
try:
    RPC = BitcoinRPC.da_pasta(PASTA) if PASTA else None
    if RPC is not None and RPC.getblockchaininfo()["chain"] != "regtest":
        RPC = None
except Exception:  # noqa: BLE001
    RPC = None


def _lnd(pasta_var, porta_var):
    pasta, porta = os.environ.get(pasta_var), os.environ.get(porta_var)
    if not (RPC and pasta and porta):
        return None
    try:
        c = LndREST.da_pasta(pasta, int(porta))
        c.get("/v1/getinfo")
        return c
    except Exception:  # noqa: BLE001
        return None


LND_SERVICO = _lnd("COFRE_LND_PASTA", "COFRE_LND_PORTA")
LND_PAGADOR = _lnd("COFRE_LND_PAGADOR_PASTA", "COFRE_LND_PAGADOR_PORTA")


def _get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())


def _cli(*args):
    saida = StringIO()
    with redirect_stdout(saida):
        cliente.main(list(args))
    return saida.getvalue()


@unittest.skipUnless(RPC, "sem bitcoind em regtest (defina COFRE_BITCOIN_PASTA)")
class TestRegtest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.servico_w = garantir_carteira(RPC, "cofre-teste")
        cls.pagador = garantir_carteira(RPC, os.environ.get("COFRE_CARTEIRA_PAGADORA", "pagadora"))
        cls.minerar_para = cls.pagador.getnewaddress()
        if btc_para_sats(cls.pagador.getbalance()) < 2 * 10**8:
            RPC.generatetoaddress(101, cls.minerar_para)
        if btc_para_sats(cls.servico_w.getbalance()) < 10**7:  # saldo para as marcas
            cls.pagador.sendtoaddress(cls.servico_w.getnewaddress(), 1)
            cls.minerar(1)
        cls.simulado = Simulado()
        formas = {"onchain": OnChain(cls.servico_w), "simulado": cls.simulado}
        if LND_SERVICO and LND_PAGADOR:
            formas["ln"] = Lightning(LND_SERVICO)
        mestre = os.urandom(32)
        cls.cofre = Cofre(conectar(os.path.join(cls.tmp.name, "c.sqlite3")), mestre,
                          CadeiaBitcoind(RPC, cls.servico_w, chaves.chave_do_servico(mestre)),
                          formas, 5000, margem_blocos=3)
        cls.cofre.tick()  # começa a fila
        cls.minerar(1)
        cls.cofre.tick()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), criar_handler(cls.cofre, None))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.cofre.db.close()
        cls.tmp.cleanup()

    @classmethod
    def minerar(cls, n):
        RPC.generatetoaddress(n, cls.minerar_para)

    def _ciclo(self, forma, pagar):
        d = Path(self.tmp.name) / forma
        d.mkdir()
        bloco = RPC.getblockcount() + 5
        p = json.loads(_cli("pedir", "--servidor", self.url, "--bloco", str(bloco), "--forma", forma))
        pagar(p["cobranca"])
        self.minerar(1)  # confirma o on-chain; o Lightning já está pago
        self.cofre.tick()
        recibo_arq = str(d / "recibo.json")
        _cli("buscar", "--servidor", self.url, p["id"], "-o", recibo_arq)
        _cli("conferir-recibo", recibo_arq, "--servico", self.cofre.servico)

        segredo = str(d / "segredo.txt")
        _cli("combinar", recibo_arq, "--segredo", segredo, "-o", str(d / "combinada.json"))
        _cli("selar", str(d / "combinada.json"), f"lance lacrado via {forma}", "-o", str(d / "selo.json"))

        # Antes do bloco: sem publicação, e o selo não abre.
        self.assertLess(RPC.getblockcount(), bloco)
        self.assertEqual(self.cofre.tick(), [])
        with self.assertRaises(SystemExit):
            _cli("abrir", str(d / "selo.json"), "--segredo", segredo, "--servidor", self.url)

        self.minerar(bloco - RPC.getblockcount())
        self.assertEqual(self.cofre.tick(), [bloco])
        self.minerar(1)  # confirma a marca
        arq = _get(f"{self.url}/api/blocos/{bloco}")
        elo = conferir_elo(RPC, arq["ancora"]["txid"], bytes.fromhex(self.cofre.servico), arq["ancora"]["hash"])
        self.assertGreater(elo.altura, bloco)
        self.assertEqual((elo.marca.bloco, elo.marca.seq), (bloco, arq["ancora"]["seq"]))
        aberto = _cli("abrir", str(d / "selo.json"), "--segredo", segredo, "--servidor", self.url,
                      "--bitcoin-pasta", PASTA)
        self.assertEqual(aberto.strip(), f"lance lacrado via {forma}")
        self.assertEqual(_get(f"{self.url}/api/pedidos/{p['id']}")["estado"], "publicado")

    def test_ciclo_onchain(self):
        def pagar(cobranca):
            end, _, q = cobranca.removeprefix("bitcoin:").partition("?amount=")
            self.pagador.sendtoaddress(end, q)
        self._ciclo("onchain", pagar)

    def test_chave_na_cadeia_abre_sem_o_site(self):
        d = Path(self.tmp.name) / "na_cadeia"
        d.mkdir()
        bloco = RPC.getblockcount() + 4
        p = json.loads(_cli("pedir", "--servidor", self.url, "--bloco", str(bloco), "--forma", "simulado",
                            "--na-cadeia"))
        self.assertEqual(p["sats"], 5000 + self.cofre.taxa_cadeia_sats)
        self.simulado.pagar(self.cofre._linha(p["id"])["cobranca_id"], p["sats"])
        recibo_arq = str(d / "recibo.json")
        _cli("buscar", "--servidor", self.url, p["id"], "-o", recibo_arq)
        self.assertTrue(json.loads(Path(recibo_arq).read_text(encoding="utf-8"))["na_cadeia"])
        segredo = str(d / "segredo.txt")
        _cli("combinar", recibo_arq, "--segredo", segredo, "-o", str(d / "combinada.json"))
        _cli("selar", str(d / "combinada.json"), "aberto direto da blockchain", "-o", str(d / "selo.json"))

        self.minerar(bloco - RPC.getblockcount())
        self.assertEqual(self.cofre.tick(), [bloco])
        self.minerar(1)
        self.cofre.tick()
        info = self.cofre.pedido(p["id"])["chave_na_cadeia"]
        self.assertIsNotNone(info["altura"])
        elo = conferir_elo(RPC, info["txid"], bytes.fromhex(self.cofre.servico))
        self.assertIsInstance(elo.marca, fila.MarcaChave)

        # Site fora do ar (porta sem servidor): a chave vem da blockchain.
        aberto = _cli("abrir", str(d / "selo.json"), "--segredo", segredo, "--servidor", "http://127.0.0.1:9",
                      "--bitcoin-pasta", PASTA)
        self.assertEqual(aberto.strip(), "aberto direto da blockchain")

        v = Vigia(RPC, self.cofre.servico, lambda b: None, desde=self.cofre.info()["fila"]["inicio_altura"])
        v.vigiar_recibo(json.loads(Path(recibo_arq).read_text(encoding="utf-8")))
        tipos = [e.tipo for e in v.passo()]
        self.assertIn("chave_na_cadeia", tipos)
        self.assertIn("recibo_ok", tipos)
        self.assertNotIn("alerta_cadeia", tipos)

    def test_vigia(self):
        servico = bytes.fromhex(self.cofre.servico)
        # Pedido honesto.
        bloco = RPC.getblockcount() + 4
        honesto = self.cofre.criar_pedido(bloco, "simulado")
        self.simulado.pagar(self.cofre._linha(honesto["id"])["cobranca_id"], 5000)
        recibo = self.cofre.pedido(honesto["id"])["recibo"]
        # Serviço desonesto: revela as chaves de um bloco bem à frente.
        futuro = RPC.getblockcount() + 50
        cedo = self.cofre.criar_pedido(futuro, "simulado")
        self.simulado.pagar(self.cofre._linha(cedo["id"])["cobranca_id"], 5000)
        self.cofre.tick()
        self.cofre._publicar(futuro)
        # Falsificação: alguém grava uma marca com o id do serviço.
        falsa = fila.Marca(servico[:8], 99, bloco, 0, bytes(32)).codificar()
        self.pagador.send([{"data": falsa.hex()}])
        self.minerar(bloco - RPC.getblockcount())
        self.cofre.tick()
        self.minerar(1)
        self.cofre.tick()

        inicio = self.cofre.info()["fila"]["inicio_altura"]
        self.assertIsNotNone(inicio)
        v = Vigia(RPC, self.cofre.servico, baixador([self.url]), desde=inicio, tolerancia=3)
        v.vigiar_recibo(recibo)
        ev = v.passo()
        alertas = sorted(e.tipo for e in ev if e.alerta)
        self.assertEqual(alertas, ["alerta_cedo", "alerta_falsa"], [e.texto for e in ev])
        self.assertIn("recibo_ok", [e.tipo for e in ev])
        self.assertEqual(v.e["seq"], self.cofre.elos()[0]["seq"])  # chegou ao último elo
        self.assertEqual(v.e["pendentes"], [])

    @unittest.skipUnless(LND_SERVICO and LND_PAGADOR, "sem os dois nós LND")
    def test_ciclo_lightning(self):
        def pagar(invoice):
            final = {}
            for upd in LND_PAGADOR.post_fluxo("/v2/router/send", {
                    "payment_request": invoice, "timeout_seconds": 30, "fee_limit_sat": "100",
                    "no_inflight_updates": True}):
                final = upd
            self.assertEqual(final.get("status"), "SUCCEEDED", final)
        self._ciclo("ln", pagar)


if __name__ == "__main__":
    unittest.main()
