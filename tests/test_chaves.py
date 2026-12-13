import hashlib
import unittest

from cofre import chaves, secp, selo

MESTRE = bytes(range(32))
PEDIDO = bytes.fromhex("00112233445566778899aabbccddeeff")


class TestSecp(unittest.TestCase):
    def test_vetor_0_do_bip340(self):
        sig = secp.assinar(3, bytes(32), bytes(32))
        self.assertEqual(secp.xonly(3).hex().upper(),
                         "F9308A019258C31049344F85F89D5229B531C845836F99B08601F113BCE036F9")
        self.assertEqual(sig.hex().upper(),
                         "E907831F80848D1069A5371B402410364BDF1C5F8307B0084C55F1CE2DCA8215"
                         "25F66A4A85EA8B71E482A74F382D2CE5EBEEE8FDB2172F477DF4900D310536C0")
        self.assertTrue(secp.verificar(secp.xonly(3), bytes(32), sig))

    def test_assinatura_adulterada_falha(self):
        sig = bytearray(secp.assinar(12345, b"m" * 32))
        self.assertTrue(secp.verificar(secp.xonly(12345), b"m" * 32, bytes(sig)))
        self.assertFalse(secp.verificar(secp.xonly(12345), b"n" * 32, bytes(sig)))
        sig[40] ^= 1
        self.assertFalse(secp.verificar(secp.xonly(12345), b"m" * 32, bytes(sig)))

    def test_soma_de_chaves(self):
        a, b = 1111, secp.N - 5
        soma = secp.somar(secp.multiplicar(a), secp.multiplicar(b))
        self.assertEqual(secp.comprimir(soma), secp.publica((a + b) % secp.N))
        self.assertEqual(secp.descomprimir(secp.publica(a)), secp.multiplicar(a))


class TestDerivacao(unittest.TestCase):
    def test_deterministica_e_unica(self):
        k = chaves.chave_privada(MESTRE, 100, PEDIDO)
        self.assertEqual(k, chaves.chave_privada(MESTRE, 100, PEDIDO))
        self.assertNotEqual(k, chaves.chave_privada(MESTRE, 101, PEDIDO))
        self.assertNotEqual(k, chaves.chave_privada(MESTRE, 100, bytes(16)))
        self.assertNotEqual(k, chaves.chave_privada(bytes(32), 100, PEDIDO))
        self.assertNotEqual(k, chaves.chave_do_servico(MESTRE))

    def test_revelar_uma_nao_revela_as_outras(self):
        # Não há relação linear entre chaves de pedidos diferentes (ao contrário do BIP32 comum).
        k1 = chaves.chave_privada(MESTRE, 100, PEDIDO)
        k2 = chaves.chave_privada(MESTRE, 100, bytes(16))
        k3 = chaves.chave_privada(MESTRE, 100, b"\x01" * 16)
        self.assertNotEqual((k2 - k1) % secp.N, (k3 - k2) % secp.N)


class TestRecibo(unittest.TestCase):
    def test_recibo_valido_e_adulterado(self):
        r = chaves.recibo(MESTRE, 500, PEDIDO)
        chaves.conferir_recibo(r)
        chaves.conferir_recibo(r, servico_esperado=r["servico"])
        with self.assertRaises(ValueError):
            chaves.conferir_recibo(r, servico_esperado="00" * 32)
        for campo, valor in (("bloco", 501), ("pedido", "ff" * 16),
                             ("chave_publica", secp.publica(7).hex())):
            with self.assertRaises(ValueError, msg=campo):
                chaves.conferir_recibo({**r, campo: valor})


class TestReciboV2(unittest.TestCase):
    def test_promessa_na_cadeia_assinada(self):
        r = chaves.recibo(MESTRE, 500, PEDIDO, na_cadeia=True)
        self.assertEqual((r["versao"], r["na_cadeia"]), (2, True))
        chaves.conferir_recibo(r)
        with self.assertRaises(ValueError):  # tirar a promessa invalida a assinatura
            chaves.conferir_recibo({**r, "na_cadeia": False})
        with self.assertRaises(ValueError):
            chaves.conferir_recibo({**r, "na_cadeia": "sim"})
        chaves.conferir_recibo(chaves.recibo(MESTRE, 500, PEDIDO))

    def test_recibo_v1_continua_valido(self):
        ks = chaves.chave_do_servico(MESTRE)
        servico, chave = secp.xonly(ks), secp.publica(chaves.chave_privada(MESTRE, 500, PEDIDO))
        sig = secp.assinar(ks, chaves.mensagem_recibo(servico, 500, PEDIDO, chave))
        v1 = {"versao": 1, "servico": servico.hex(), "bloco": 500, "pedido": PEDIDO.hex(),
              "chave_publica": chave.hex(), "assinatura": sig.hex()}
        chaves.conferir_recibo(v1)
        with self.assertRaises(ValueError):  # a assinatura v1 não vale como v2
            chaves.conferir_recibo({**v1, "versao": 2, "na_cadeia": False})


class TestHashDePagamento(unittest.TestCase):
    def test_hash_sai_da_chave_e_vem_assinado(self):
        r = chaves.recibo(MESTRE, 500, PEDIDO)
        h = chaves.conferir_hash_pagamento(r)
        k = chaves.chave_privada(MESTRE, 500, PEDIDO)
        self.assertEqual(hashlib.sha256(chaves.preimagem(k)).digest(), h)
        self.assertNotEqual(chaves.preimagem(k), k.to_bytes(32, "big"))  # a preimagem não é a própria chave
        with self.assertRaises(ValueError):
            chaves.conferir_hash_pagamento({**r, "hash_pagamento": "00" * 32})
        with self.assertRaises(ValueError):
            chaves.conferir_hash_pagamento({k2: v for k2, v in r.items() if k2 != "hash_pagamento"})


class TestPublicacao(unittest.TestCase):
    def test_arquivo_e_resumo(self):
        pedidos = [PEDIDO, bytes(16), b"" * 16]
        arq = chaves.arquivo_publicacao(MESTRE, 900, pedidos)
        self.assertEqual(chaves.conferir_publicacao(arq).hex(), arq["resumo"])
        r = chaves.recibo(MESTRE, 900, PEDIDO)
        k = chaves.privada_do_pedido(arq, PEDIDO.hex())
        self.assertEqual(secp.publica(k).hex(), r["chave_publica"])

    def test_arquivo_adulterado(self):
        arq = chaves.arquivo_publicacao(MESTRE, 900, [PEDIDO, bytes(16)])
        trocada = dict(arq, chaves=[dict(arq["chaves"][0], chave_privada="01" * 32)] + arq["chaves"][1:])
        with self.assertRaises(ValueError):
            chaves.conferir_publicacao(trocada)
        with self.assertRaises(ValueError):  # omitir uma chave muda o resumo
            chaves.conferir_publicacao(dict(arq, chaves=arq["chaves"][:1]))


class TestCombinacaoESelo(unittest.TestCase):
    def setUp(self):
        self.recibo = chaves.recibo(MESTRE, 700, PEDIDO)
        self.k_cliente = 987654321987654321

    def test_selar_e_abrir_com_as_duas_partes(self):
        c = chaves.combinar(self.recibo, self.k_cliente)
        c.conferir(self.recibo["servico"])
        c2 = chaves.Combinada.from_dict(c.to_dict())
        self.assertEqual(c2.total, c.total)
        s = selo.selar(c.total, "lance: 42 BTC".encode())
        k_n = chaves.chave_privada(MESTRE, 700, PEDIDO)
        self.assertEqual(selo.abrir(s, chaves.privada_total(k_n, self.k_cliente)), "lance: 42 BTC".encode())
        # Uma parte só não abre: nem o serviço, nem o cliente.
        for k in (k_n, self.k_cliente):
            with self.assertRaises(ValueError):
                selo.abrir(s, k)

    def test_selo_adulterado(self):
        c = chaves.combinar(self.recibo, self.k_cliente)
        s = selo.selar(c.total, b"segredo")
        s["cifra"] = ("00" if s["cifra"][:2] != "00" else "11") + s["cifra"][2:]
        k = chaves.privada_total(chaves.chave_privada(MESTRE, 700, PEDIDO), self.k_cliente)
        with self.assertRaises(ValueError):
            selo.abrir(s, k)

    def test_chave_trapaceira_e_recusada(self):
        # O cliente escolhe P_cliente = Q - P_N, com Q que ele controla: P_total = Q.
        q = 424242
        p_n = secp.descomprimir(bytes.fromhex(self.recibo["chave_publica"]))
        trapaca = secp.comprimir(secp.somar(secp.multiplicar(q), secp.negar(p_n)))
        c = chaves.Combinada(self.recibo, trapaca, secp.assinar(q, bytes(32)))
        self.assertEqual(c.total, secp.publica(q))  # ele abriria sozinho...
        with self.assertRaises(ValueError):          # ...mas não consegue provar a posse
            c.conferir()

    def test_combinada_com_total_errado(self):
        d = chaves.combinar(self.recibo, self.k_cliente).to_dict()
        d["chave_total"] = secp.publica(5).hex()
        with self.assertRaises(ValueError):
            chaves.Combinada.from_dict(d)


if __name__ == "__main__":
    unittest.main()
