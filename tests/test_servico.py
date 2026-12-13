import json
import os
import tempfile
import unittest

from cofre import chaves, fila, secp
from cofre.pagamentos import Simulado
from cofre.servico import Cofre, ErroPedido, conectar

MESTRE = b"\x42" * 32


class CadeiaFalsa:
    def __init__(self, altura=100):
        self._altura = altura
        self.elos: list[tuple[bytes, tuple | None]] = []  # (marca, fio gasto)
        self.transmitidas: list[str] = []
        self.falhar = False
        self.falhar_transmissao = False

    def altura(self):
        return self._altura

    def endereco_fila(self):
        return "bcrt1pfila"

    def montar(self, marca, fio):
        if self.falhar:
            raise RuntimeError("sem saldo")
        self.elos.append((marca, fio))
        txid = f"{len(self.elos):064x}"
        return "hex" + txid, txid, 0

    def transmitir(self, hex_tx):
        if self.falhar_transmissao:
            raise RuntimeError("nó fora do ar")
        self.transmitidas.append(hex_tx)

    def bloco_da_tx(self, txid):
        return None

    def marcas(self):
        return [fila.ler_marca(m) for m, _ in self.elos]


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
        self.assertEqual([m.seq for m in self.cadeia.marcas()], [0])  # só o início da fila

        self.cadeia._altura = 110
        self.assertEqual(self.cofre.tick(), [110])
        arq = self.cofre.publicacao(110)
        resumo = chaves.conferir_publicacao(arq, self.cofre.servico)
        inicio, m = self.cadeia.marcas()
        self.assertTrue(inicio.inicio)
        self.assertEqual((m.servico_id, m.seq, m.bloco, m.quantidade, m.resumo),
                         (bytes.fromhex(self.cofre.servico)[:8], 1, 110, 1, resumo))
        self.assertEqual(self.cadeia.elos[0][1], None)                  # o início não gasta fio
        self.assertEqual(self.cadeia.elos[1][1], (f"{1:064x}", 0))     # o elo 1 gasta o fio do início
        self.assertEqual(arq["ancora"]["seq"], 1)
        self.assertEqual([c["pedido"] for c in arq["chaves"]], [p["id"]])  # só o pago
        k = chaves.privada_do_pedido(arq, p["id"])
        self.assertEqual(secp.publica(k).hex(), d["recibo"]["chave_publica"])
        self.assertEqual(self.cofre.pedido(p["id"])["estado"], "publicado")
        self.assertEqual(self.cofre.pedido(nao_pago["id"])["estado"], "expirado")
        self.assertEqual(self.cofre.tick(), [])  # não publica de novo
        self.assertEqual(len(self.cadeia.elos), 2)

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
        self.assertEqual([m.seq for m in self.cadeia.marcas()], [0, 1])

    def test_elo_gravado_antes_de_transmitir_e_retransmitido(self):
        p = self.cofre.criar_pedido(110, "simulado")
        self.pagar(p)
        self.cadeia.falhar_transmissao = True
        self.cofre.tick()
        self.cadeia._altura = 110
        self.cofre.tick()
        self.assertEqual(self.cadeia.transmitidas, [])
        self.cadeia.falhar_transmissao = False
        self.cofre.tick()  # retransmite os MESMOS elos, sem montar outros
        self.assertEqual(len(self.cadeia.elos), 2)
        self.assertEqual(self.cadeia.transmitidas, ["hex" + f"{1:064x}", "hex" + f"{2:064x}"])
        self.assertEqual([e["seq"] for e in self.cofre.elos()], [1, 0])

    def test_forma_desligada_nao_derruba_o_tick(self):
        p = self.cofre.criar_pedido(110, "simulado")
        self.cofre.formas.pop("simulado")  # reiniciado sem essa forma de pagamento
        self.cofre.tick()
        self.assertEqual(self.cofre.pedido(p["id"])["estado"], "aguardando")

    def test_chave_gravada_na_cadeia_a_pedido(self):
        com = self.cofre.criar_pedido(110, "simulado", na_cadeia=True)
        sem = self.cofre.criar_pedido(110, "simulado")
        self.assertEqual((com["sats"], sem["sats"]), (3000, 1000))  # preço + adicional
        self.pagar(com)
        self.pagar(sem)
        self.cofre.tick()
        r = self.cofre.pedido(com["id"])["recibo"]
        self.assertTrue(r["na_cadeia"])
        self.assertFalse(self.cofre.pedido(sem["id"])["recibo"]["na_cadeia"])
        self.cadeia._altura = 110
        self.cofre.tick()
        marcas = self.cadeia.marcas()
        self.assertEqual([type(m).__name__ for m in marcas], ["Marca", "Marca", "MarcaChave"])
        chave = marcas[2]
        self.assertEqual((chave.seq, chave.bloco), (2, 110))
        self.assertEqual(chave.chave_publica.hex(), r["chave_publica"])  # só a do pedido que pediu
        self.assertEqual(self.cadeia.elos[2][1], (f"{2:064x}", 0))       # gasta o fio do elo 1
        d = self.cofre.pedido(com["id"])
        self.assertEqual(d["chave_na_cadeia"]["seq"], 2)
        self.assertEqual(self.cofre.publicacao(110)["chaves_na_cadeia"],
                         [{"pedido": com["id"], "seq": 2, "txid": f"{3:064x}"}])
        self.assertEqual([e["tipo"] for e in self.cofre.elos()], ["chave", "publicacao", "inicio"])
        self.assertEqual([(p["seq"], p["elos_chave"]) for p in self.cofre.publicacoes()], [(1, [2])])
        self.cofre.tick()
        self.assertEqual(len(self.cadeia.elos), 3)  # não grava de novo

    def test_opcao_desligada(self):
        self.cofre.taxa_cadeia_sats = None
        with self.assertRaises(ErroPedido):
            self.cofre.criar_pedido(110, "simulado", na_cadeia=True)

    def test_migra_banco_antigo(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            caminho = os.path.join(d, "velho.sqlite3")
            velho = sqlite3.connect(caminho)
            velho.executescript("CREATE TABLE pedidos (id TEXT PRIMARY KEY, bloco INTEGER NOT NULL, forma TEXT NOT NULL,"
                                " cobranca_id TEXT NOT NULL, cobranca TEXT NOT NULL, sats INTEGER NOT NULL,"
                                " estado TEXT NOT NULL, criado INTEGER NOT NULL, expira INTEGER NOT NULL, pago_em INTEGER);"
                                "INSERT INTO pedidos VALUES ('" + "ab" * 16 + "', 500, 'simulado', 'c', 'c', 1000,"
                                " 'pago', 0, 0, 0);")
            velho.commit()
            velho.close()
            db = conectar(caminho)
            row = db.execute("SELECT na_cadeia, elo_chave FROM pedidos").fetchone()
            self.assertEqual((row[0], row[1]), (0, None))
            db.close()

    def test_info_da_fila(self):
        self.cofre.tick()
        f = self.cofre.info()["fila"]
        self.assertEqual(f["endereco"], "bcrt1pfila")
        self.assertEqual(f["script"], fila.script_fila(bytes.fromhex(self.cofre.servico)))
        self.assertEqual(f["inicio"], f"{1:064x}")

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
