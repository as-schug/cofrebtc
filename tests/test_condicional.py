"""Pagamento Lightning recebível só depois do bloco N, em regtest com dois nós LND.

Usa as mesmas variáveis de tests/test_regtest.py (COFRE_BITCOIN_PASTA, COFRE_LND_*).
O nó do serviço faz o papel de quem RECEBE; o nó pagador, de quem PAGA.
"""
import os
import tempfile
import threading
import time
import unittest

from cofre import chaves, condicional
from cofre.cadeia import CadeiaBitcoind
from cofre.nos import BitcoinRPC, LndREST, garantir_carteira
from cofre.pagamentos import Simulado
from cofre.servico import Cofre, conectar
from cofre.servidor import criar_handler
from http.server import ThreadingHTTPServer
from tests.test_regtest import LND_PAGADOR, LND_SERVICO, RPC


def _pagador_lento() -> LndREST:
    # O pagamento fica "pendurado" até o bloco N: o pedido HTTP precisa esperar mais.
    c = LndREST.da_pasta(os.environ["COFRE_LND_PAGADOR_PASTA"], int(os.environ["COFRE_LND_PAGADOR_PORTA"]))
    c.timeout = 300
    return c


@unittest.skipUnless(RPC and LND_SERVICO and LND_PAGADOR, "precisa do bitcoind e dos dois nós LND em regtest")
class TestPagamentoCondicional(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.carteira = garantir_carteira(RPC, "cofre-teste")
        cls.minerar_para = cls.carteira.getnewaddress()
        cls.simulado = Simulado()
        mestre = os.urandom(32)
        cls.cofre = Cofre(conectar(os.path.join(cls.tmp.name, "c.sqlite3")), mestre,
                          CadeiaBitcoind(RPC, cls.carteira, chaves.chave_do_servico(mestre)),
                          {"simulado": cls.simulado}, 1000, margem_blocos=3)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), criar_handler(cls.cofre, cls.simulado))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"
        cls.cofre.tick()
        cls.minerar(1)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.cofre.db.close()
        cls.tmp.cleanup()

    @classmethod
    def minerar(cls, n):
        RPC.generatetoaddress(n, cls.minerar_para)
        alvo = RPC.getblockcount()
        for lnd in (LND_SERVICO, LND_PAGADOR):  # espera os nós LND verem os blocos
            for _ in range(60):
                if int(lnd.get("/v1/getinfo")["block_height"]) >= alvo:
                    break
                time.sleep(0.5)

    def _pagar_em_segundo_plano(self, invoice):
        resultado = {}

        def pagar():
            for upd in _pagador_lento().post_fluxo("/v2/router/send", {
                    "payment_request": invoice, "timeout_seconds": 60, "fee_limit_sat": "100",
                    "no_inflight_updates": True}):
                resultado.update(upd)
        t = threading.Thread(target=pagar, daemon=True)
        t.start()
        return t, resultado

    def _esperar_estado(self, h, desejado, segundos=60):
        for _ in range(segundos * 2):
            if condicional.estado(LND_SERVICO, h) == desejado:
                return
            time.sleep(0.5)
        self.fail(f"invoice não chegou ao estado {desejado} (está {condicional.estado(LND_SERVICO, h)})")

    def test_so_recebe_depois_do_bloco(self):
        bloco = RPC.getblockcount() + 6
        p = self.cofre.criar_pedido(bloco, "simulado")
        self.simulado.pagar(self.cofre._linha(p["id"])["cobranca_id"], p["sats"])
        recibo = self.cofre.pedido(p["id"])["recibo"]
        h = chaves.conferir_hash_pagamento(recibo)

        inv = condicional.criar_invoice(LND_SERVICO, recibo, 7000, RPC.getblockcount())
        c = condicional.conferir_invoice(LND_PAGADOR, recibo, inv["invoice"], RPC.getblockcount())
        self.assertEqual((c["sats"], c["bloco"]), (7000, bloco))
        t, resultado = self._pagar_em_segundo_plano(inv["invoice"])
        self._esperar_estado(h, "ACCEPTED")  # pago, mas pendurado

        # Antes do bloco N a chave não foi revelada: não dá para receber.
        self.assertIsNone(condicional.chave_revelada(recibo, self.url))
        with self.assertRaises(Exception):  # nem com uma preimagem chutada
            LND_SERVICO.post("/v2/invoices/settle", {"preimage": condicional._b64(os.urandom(32))})
        self.assertEqual(condicional.estado(LND_SERVICO, h), "ACCEPTED")

        self.minerar(bloco - RPC.getblockcount())
        self.assertEqual(self.cofre.tick(), [bloco])
        k = condicional.chave_revelada(recibo, self.url)
        self.assertIsNotNone(k)
        condicional.liberar(LND_SERVICO, recibo, k)
        self._esperar_estado(h, "SETTLED")
        t.join(30)
        self.assertEqual(resultado.get("status"), "SUCCEEDED", resultado)
        self.assertEqual(resultado["payment_preimage"], chaves.preimagem(k).hex())

    def test_volta_sozinho_se_o_cofre_nao_revelar(self):
        # Recibo de um cofre que some: assinado, mas a chave nunca é publicada.
        bloco = RPC.getblockcount() + 4
        recibo = chaves.recibo(os.urandom(32), bloco, os.urandom(16))
        h = chaves.conferir_hash_pagamento(recibo)
        inv = condicional.criar_invoice(LND_SERVICO, recibo, 3000, RPC.getblockcount(),
                                        margem=condicional.MARGEM_MINIMA + 4)
        saldo_antes = int(LND_PAGADOR.get("/v1/balance/channels")["local_balance"]["sat"])
        t, resultado = self._pagar_em_segundo_plano(inv["invoice"])
        self._esperar_estado(h, "ACCEPTED")
        # O LND de quem recebe devolve o HTLC pendurado alguns blocos antes do prazo.
        for _ in range(10):
            self.minerar(5)
            t.join(5)
            if not t.is_alive():
                break
        self.assertFalse(t.is_alive(), "o pagamento continuou pendurado depois do prazo")
        self.assertEqual(resultado.get("status"), "FAILED", resultado)
        saldo_depois = int(LND_PAGADOR.get("/v1/balance/channels")["local_balance"]["sat"])
        self.assertEqual(saldo_depois, saldo_antes)  # o dinheiro voltou

    def test_invoice_com_outro_hash_e_recusada(self):
        bloco = RPC.getblockcount() + 10
        recibo = chaves.recibo(os.urandom(32), bloco, os.urandom(16))
        comum = LND_SERVICO.post("/v1/invoices", {"value": "1000", "memo": "invoice comum"})["payment_request"]
        with self.assertRaises(ValueError):
            condicional.conferir_invoice(LND_PAGADOR, recibo, comum, RPC.getblockcount())
        # Prazo curto demais: voltaria antes da liberação.
        curto = condicional.criar_invoice(LND_SERVICO, recibo, 1000, RPC.getblockcount(), margem=12)
        with self.assertRaises(ValueError):
            condicional.conferir_invoice(LND_PAGADOR, recibo, curto["invoice"], RPC.getblockcount(),
                                         margem_minima=40)
        LND_SERVICO.post("/v2/invoices/cancel", {"payment_hash": condicional._b64(bytes.fromhex(curto["hash"]))})


if __name__ == "__main__":
    unittest.main()
