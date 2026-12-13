import unittest

from cofre import chaves, fila, secp
from cofre.vigia import Vigia

MESTRE = b"\x11" * 32
XONLY = secp.xonly(chaves.chave_do_servico(MESTRE))
SERVICO = XONLY.hex()
SCRIPT = fila.script_fila(XONLY)
OUTRO = "0014" + "ab" * 20  # um script qualquer de outra pessoa


class TestFila(unittest.TestCase):
    def test_vetor_do_bip341(self):
        interna = bytes.fromhex("d6889cb081036e0faefa3a35157ad71086b123b2b144b649798b494c300a961d")
        self.assertEqual(fila.chave_de_saida(interna).hex(),
                         "53a1f6e454df1aa2776a2814a721372d6258050de330b3c6d10ee8f4e0dda343")

    def test_wif(self):
        self.assertEqual(fila.wif(1), "cMahea7zqjxrtgAbB7LSGbcQUr1uX1ojuat9jZodMN87JcbXMTcA")
        self.assertEqual(fila.wif(1, "main"), "KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn")

    def test_marca(self):
        m = fila.Marca(XONLY[:8], 7, 123456, 3, b"\x05" * 32)
        dados = m.codificar()
        self.assertEqual(len(dados), fila.TAM_MARCA)
        self.assertEqual(fila.Marca.ler(dados), m)
        self.assertEqual(fila.dados_op_return(fila.script_op_return(dados)), dados)
        self.assertIsNone(fila.dados_op_return("0014" + "00" * 20))
        with self.assertRaises(ValueError):
            fila.Marca.ler(b"CBK1" + dados[4:])


# ---------------- vigia com um nó falso ----------------

def _tx(txid, entradas, saidas):
    """entradas: [(txid, vout, script_da_saida_gasta)]; saidas: [script_hex]."""
    return {"txid": txid,
            "vin": [{"txid": t, "vout": v, "prevout": {"scriptPubKey": {"hex": s}}} for t, v, s in entradas],
            "vout": [{"n": i, "scriptPubKey": {"hex": s}} for i, s in enumerate(saidas)]}


def _marca(seq, bloco=0, qtd=0, resumo=bytes(32), servico=XONLY):
    return fila.script_op_return(fila.Marca(servico[:8], seq, bloco, qtd, resumo).codificar())


class NoFalso:
    def __init__(self):
        self.blocos: list[list[dict]] = [[]]  # altura 0 vazia

    def bloco(self, *txs):
        self.blocos.append(list(txs))
        return len(self.blocos) - 1

    def vazios(self, n):
        for _ in range(n):
            self.bloco()

    def getblockcount(self):
        return len(self.blocos) - 1

    def getblockhash(self, h):
        return h

    def getblock(self, h, verbosidade):
        assert verbosidade == 3
        return {"tx": [_tx(f"coinbase{h}", [], [OUTRO])] + self.blocos[h]}


class TestVigia(unittest.TestCase):
    def setUp(self):
        self.no = NoFalso()
        self.arquivos: dict[int, dict] = {}
        self.vigia = Vigia(self.no, SERVICO, self.arquivos.get, desde=1, tolerancia=3)
        self.pedido_a, self.pedido_b, self.pedido_c = b"\xaa" * 16, b"\xbb" * 16, b"\xcc" * 16
        for p, bloco in ((self.pedido_a, 5), (self.pedido_b, 5), (self.pedido_c, 8)):
            self.vigia.vigiar_recibo(chaves.recibo(MESTRE, bloco, p))

    def tipos(self, eventos):
        return [e.tipo for e in eventos]

    def test_fila_completa_com_alertas(self):
        no = self.no
        no.bloco(_tx("fundo", [("x", 0, OUTRO)], [SCRIPT]))                                   # 1
        no.bloco(_tx("inicio", [("fundo", 0, SCRIPT)], [SCRIPT, _marca(0)]))                  # 2
        no.bloco(_tx("falsa", [("y", 0, OUTRO)], [_marca(1, 5, 1)]))                          # 3
        ev = self.vigia.passo()
        self.assertEqual(self.tipos(ev), ["elo", "alerta_falsa"])
        self.assertEqual(self.vigia.e["fio"], ["inicio", 0])

        # Bloco 5 chega; o serviço publica só o pedido A (o B foi "esquecido").
        arq = chaves.arquivo_publicacao(MESTRE, 5, [self.pedido_a])
        no.vazios(2)                                                                          # 4, 5
        no.bloco(_tx("elo1", [("inicio", 0, SCRIPT), ("taxa", 1, OUTRO)],
                     [SCRIPT, _marca(1, 5, 1, bytes.fromhex(arq["resumo"])), OUTRO]))         # 6
        ev = self.vigia.passo()
        self.assertEqual(self.tipos(ev), ["elo", "alerta_arquivo"])  # arquivo ainda não está no ar
        self.arquivos[5] = arq
        ev = self.vigia.passo()
        self.assertEqual(self.tipos(ev), ["arquivo_ok", "recibo_ok", "alerta_calote"])
        self.assertEqual(ev[2].dados["pedido"], self.pedido_b.hex())

        # Elo 2 promete o bloco 9 mas é gravado no bloco 7: revelação antecipada.
        arq9 = chaves.arquivo_publicacao(MESTRE, 9, [])
        self.arquivos[9] = arq9
        no.bloco(_tx("elo2", [("elo1", 0, SCRIPT)], [SCRIPT, _marca(2, 9, 0, bytes.fromhex(arq9["resumo"]))]))  # 7
        ev = self.vigia.passo()
        self.assertEqual(self.tipos(ev), ["elo", "alerta_cedo", "arquivo_ok"])

        # O pedido C (bloco 8) nunca sai: calote quando passa a tolerância (8 + 3).
        no.vazios(3)                                                                          # 8..10
        self.assertEqual(self.tipos(self.vigia.passo()), [])
        no.vazios(1)                                                                          # 11
        ev = self.vigia.passo()
        self.assertEqual(self.tipos(ev), ["alerta_calote"])
        self.assertEqual(ev[0].dados["pedido"], self.pedido_c.hex())

        # Gastar o fio sem marca interrompe a fila.
        no.bloco(_tx("quebra", [("elo2", 0, SCRIPT)], [OUTRO]))                               # 12
        ev = self.vigia.passo()
        self.assertEqual(self.tipos(ev), ["alerta_fila"])
        self.assertTrue(self.vigia.e["quebrada"])

    def test_arquivo_diferente_da_marca(self):
        no = self.no
        no.bloco(_tx("fundo", [("x", 0, OUTRO)], [SCRIPT]))
        no.bloco(_tx("inicio", [("fundo", 0, SCRIPT)], [SCRIPT, _marca(0)]))
        arq = chaves.arquivo_publicacao(MESTRE, 3, [self.pedido_a])
        self.arquivos[3] = chaves.arquivo_publicacao(MESTRE, 3, [self.pedido_b])  # trocado
        no.vazios(1)
        no.bloco(_tx("elo1", [("inicio", 0, SCRIPT)], [SCRIPT, _marca(1, 3, 1, bytes.fromhex(arq["resumo"]))]))
        ev = self.vigia.passo()
        self.assertEqual(self.tipos(ev), ["elo", "elo", "alerta_arquivo"])
        self.assertIn("diferente", ev[2].texto)
        self.assertEqual(self.tipos(self.vigia.passo()), [])  # não repete o mesmo alerta

    def test_inicio_falsificado_e_ignorado(self):
        # Alguém grava uma "marca de início" com o id do serviço sem gastar do endereço da fila.
        self.no.bloco(_tx("falso", [("x", 0, OUTRO)], [SCRIPT, _marca(0)]))
        self.assertEqual(self.tipos(self.vigia.passo()), ["alerta_falsa"])
        self.assertEqual(self.vigia.e["seq"], -1)

    def test_recibo_de_outro_servico(self):
        with self.assertRaises(ValueError):
            self.vigia.vigiar_recibo(chaves.recibo(b"\x22" * 32, 5, self.pedido_a))


if __name__ == "__main__":
    unittest.main()
