"""Pagamento Lightning por resultado do oráculo, em regtest com dois nós LND.

Usa as mesmas variáveis de tests/test_regtest.py (COFRE_LND_*). O nó do serviço faz o papel
de quem RECEBE; o nó pagador, de quem PAGA. Não precisa minerar: tudo acontece em segundos.
"""
import tempfile
import threading
import time
import unittest

from cofre import secp
from cofre.oraculo import atestado as A
from cofre.oraculo import ficha as F
from cofre.oraculo import nostr, pagamento
from tests.test_condicional import _pagador_lento
from tests.test_regtest import LND_PAGADOR, LND_SERVICO

ORACULO, EMISSOR = 0x0C1, 0x0E1


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@unittest.skipUnless(LND_SERVICO and LND_PAGADOR, "precisa dos dois nós LND em regtest")
class TestPagamentoPorResultado(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.relay = nostr.RelayPasta(self.tmp.name)
        agora = int(time.time())
        self.momento = agora + 6
        f = {"v": 0, "titulo": f"jogo-teste-{agora}", "idioma": "pt-BR", "pergunta": "Quem vence?",
             "tipo": "lista", "resultados": ["Time A", "Empate", "Time B", "Indefinido"],
             "fontes": [{"nome": "súmula"}], "regra_fontes": "unica",
             "momento": _iso(self.momento), "limite": _iso(agora + 3600), "casos": []}
        ev = F.mensagem(EMISSOR, f)
        self.relay.publicar(ev)
        self.fi = F.ler(ev)
        ev = A.adotar(ORACULO, self.fi)
        self.relay.publicar(ev)
        self.ad = A.ler_adocao(ev, self.fi)
        self.pub = self.ad.oraculo

    def tearDown(self):
        self.tmp.cleanup()

    def _pagar(self, invoice):
        resultado = {}

        def pagar():
            for upd in _pagador_lento().post_fluxo("/v2/router/send", {
                    "payment_request": invoice, "timeout_seconds": 60, "fee_limit_sat": "100",
                    "no_inflight_updates": True}):
                resultado.update(upd)
        t = threading.Thread(target=pagar, daemon=True)
        t.start()
        return t, resultado

    def _esperar(self, h, desejado):
        for _ in range(120):
            if pagamento.estado(LND_SERVICO, h) == desejado:
                return
            time.sleep(0.5)
        self.fail(f"invoice não chegou a {desejado}")

    def _atestar(self, res):
        while time.time() < self.momento + 1:
            time.sleep(0.5)
        self.relay.publicar(A.atestar(ORACULO, self.fi, self.ad, res))

    def test_recebe_se_acontecer_e_volta_se_nao(self):
        saldo_antes = int(LND_PAGADOR.get("/v1/balance/channels")["local_balance"]["sat"])
        ganha = pagamento.cobrar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Time A", 4000)
        perde = pagamento.cobrar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Time B", 3000)
        for inv, res in ((ganha, "Time A"), (perde, "Time B")):
            c = pagamento.conferir(LND_PAGADOR, self.relay, self.fi.id, self.pub, res, inv["invoice"])
            self.assertEqual(c["resultado"], res)
        t1, r1 = self._pagar(ganha["invoice"])
        t2, r2 = self._pagar(perde["invoice"])
        self._esperar(ganha["hash"], "ACCEPTED")
        self._esperar(perde["hash"], "ACCEPTED")
        # Antes do atestado: nada a fazer.
        self.assertEqual(pagamento.liberar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Time A"), "aguardando")

        self._atestar("Time A")
        self.assertEqual(pagamento.liberar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Time A"), "recebido")
        self.assertTrue(pagamento.liberar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Time B")
                        .startswith("cancelado: o resultado atestado foi \"Time A\""))
        t1.join(60)
        t2.join(60)
        self.assertEqual(r1.get("status"), "SUCCEEDED", r1)
        self.assertEqual(r2.get("status"), "FAILED", r2)
        at = next(a for a in [A.ler_atestado(e, self.fi, self.ad)
                              for e in self.relay.buscar(kinds=[nostr.KIND_ATESTADO])])
        self.assertEqual(r1["payment_preimage"], A.preimagem(at.segredo).hex())
        saldo_depois = int(LND_PAGADOR.get("/v1/balance/channels")["local_balance"]["sat"])
        taxa = int(r1.get("fee_sat", 0))
        self.assertEqual(saldo_antes - saldo_depois, 4000 + taxa)  # os 3000 voltaram

    def test_conferir_recusa(self):
        outro = LND_SERVICO.post("/v1/invoices", {"value": "1000", "memo": "comum"})["payment_request"]
        with self.assertRaises(ValueError):  # hash que o oráculo não prometeu
            pagamento.conferir(LND_PAGADOR, self.relay, self.fi.id, self.pub, "Time A", outro)
        inv = pagamento.cobrar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Empate", 1000)
        with self.assertRaises(ValueError):  # invoice de "Empate" apresentada como "Time A"
            pagamento.conferir(LND_PAGADOR, self.relay, self.fi.id, self.pub, "Time A", inv["invoice"])
        self._atestar("Empate")
        with self.assertRaises(ValueError):  # depois do atestado o segredo é público: não pagar
            pagamento.conferir(LND_PAGADOR, self.relay, self.fi.id, self.pub, "Empate", inv["invoice"])
        with self.assertRaises(ValueError):  # e nem cobrar
            pagamento.cobrar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Time A", 1000)
        self.assertEqual(pagamento.liberar(LND_SERVICO, self.relay, self.fi.id, self.pub, "Empate"), "aguardando")
        LND_SERVICO.post("/v2/invoices/cancel", {"payment_hash": pagamento._b64(bytes.fromhex(inv["hash"]))})

    def test_oraculo_nao_adotou(self):
        with self.assertRaises(ValueError):
            pagamento.cobrar(LND_SERVICO, self.relay, self.fi.id, secp.xonly(0x77).hex(), "Time A", 1000)


if __name__ == "__main__":
    unittest.main()
