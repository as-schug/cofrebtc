import json
import unittest

from cofre import chaves, secp
from cofre.pagamentos import Simulado
from cofre.servico import Cofre, ErroPedido, conectar

MESTRE = b"\x42" * 32


class CadeiaFalsa:
    def __init__(self, altura=100):
        self._altura = altura
        self.marcas: list[bytes] = []
        self.falhar = False

    def altura(self):
        return self._altura

    def ancorar(self, dados):
        if self.falhar:
            raise RuntimeError("sem saldo")
        self.marcas.append(dados)
        return f"{len(self.marcas):064x}"

    def bloco_da_tx(self, txid):
        return None


class Relogio:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class TestCofre(unittest.TestCase):
    def setUp(self):
        self.cadeia = CadeiaFalsa(100)
        self.sim = Simulado()
        self.relogio = Relogio()
        self.cofre = Cofre(conectar(":memory:"), MESTRE, self.cadeia, {"simulado": self.sim}, 1000,
                           margem_blocos=6, validade_s=600, relogio=self.relogio)

    def pagar(self, p, sats=None):
        row = self.cofre._linha(p["id"])
        self.sim.pagar(row["cobranca_id"], sats if sats is not None else row["sats"])

    def test_limites_do_bloco_e_forma(self):
        with self.assertRaises(ErroPedido):
            self.cofre.criar_pedido(105, "simulado")
        with self.assertRaises(ErroPedido):
            self.cofre.criar_pedido(100 + 52_561, "simulado")
        with self.assertRaises(ErroPedido):
            self.cofre.criar_pedido(200, "ln")
        self.assertEqual(self.cofre.criar_pedido(106, "simulado")["estado"], "aguardando")

    def test_ciclo_completo(self):
        p = self.cofre.criar_pedido(110, "simulado")
        outro = self.cofre.criar_pedido(110, "simulado")
        nao_pago = self.cofre.criar_pedido(110, "simulado")
        self.assertNotIn("recibo", p)
        self.pagar(p)
        self.pagar(outro, 999)  # pagou menos: não vale
        d = self.cofre.pedido(p["id"])
        self.assertEqual(d["estado"], "pago")
        chaves.conferir_recibo(d["recibo"], self.cofre.servico)
        self.assertEqual(self.cofre.pedido(outro["id"])["estado"], "aguardando")

        # Antes do bloco 110 nada é publicado.
        self.cadeia._altura = 109
        self.assertEqual(self.cofre.tick(), [])
        self.assertIsNone(self.cofre.publicacao(110))
        self.assertEqual(self.cadeia.marcas, [])

        self.cadeia._altura = 110
        self.assertEqual(self.cofre.tick(), [110])
        arq = self.cofre.publicacao(110)
        marca = chaves.conferir_publicacao(arq, self.cofre.servico)
        self.assertEqual(self.cadeia.marcas, [marca])
        self.assertEqual([c["pedido"] for c in arq["chaves"]], [p["id"]])  # só o pago
        k = chaves.privada_do_pedido(arq, p["id"])
        self.assertEqual(secp.publica(k).hex(), d["recibo"]["chave_publica"])
        self.assertEqual(self.cofre.pedido(p["id"])["estado"], "publicado")
        self.assertEqual(self.cofre.pedido(nao_pago["id"])["estado"], "expirado")
        self.assertEqual(self.cofre.tick(), [])  # não publica de novo
        self.assertEqual(len(self.cadeia.marcas), 1)

    def test_pagamento_depois_do_bloco_nao_recebe_recibo(self):
        p = self.cofre.criar_pedido(110, "simulado")
        self.cadeia._altura = 110
        self.cofre.tick()
        self.pagar(p)
        d = self.cofre.pedido(p["id"])
        self.assertEqual(d["estado"], "pago_tarde")
        self.assertNotIn("recibo", d)
        self.assertIn("reembolso", d["aviso"])

    def test_cobranca_vencida(self):
        p = self.cofre.criar_pedido(200, "simulado")
        self.relogio.t += 601
        self.assertEqual(self.cofre.pedido(p["id"])["estado"], "expirado")
        # Pagamento on-chain que chega depois do prazo da cobrança, mas antes do bloco, ainda vale.
        self.pagar(p)
        self.cofre.tick()
        self.assertEqual(self.cofre.pedido(p["id"])["estado"], "pago")

    def test_marca_tenta_de_novo_se_falhar(self):
        p = self.cofre.criar_pedido(110, "simulado")
        self.pagar(p)
        self.cofre.tick()
        self.cadeia._altura = 110
        self.cadeia.falhar = True
        self.assertEqual(self.cofre.tick(), [110])
        self.assertIsNone(self.cofre.publicacao(110)["ancora"]["txid"])
        self.cadeia.falhar = False
        self.cofre.tick()
        self.assertIsNotNone(self.cofre.publicacao(110)["ancora"]["txid"])
        self.assertEqual(len(self.cadeia.marcas), 1)

    def test_blocos_separados_e_arquivo_canonico(self):
        a = self.cofre.criar_pedido(110, "simulado")
        b = self.cofre.criar_pedido(120, "simulado")
        self.pagar(a)
        self.pagar(b)
        self.cofre.tick()
        self.cadeia._altura = 125
        self.assertEqual(self.cofre.tick(), [110, 120])
        arq = self.cofre.publicacao(120)
        self.assertEqual([c["pedido"] for c in arq["chaves"]], [b["id"]])
        guardado = self.cofre.db.execute("SELECT arquivo FROM publicacoes WHERE bloco = 120").fetchone()[0]
        self.assertEqual(guardado, chaves.json_canonico(json.loads(guardado)))


if __name__ == "__main__":
    unittest.main()
