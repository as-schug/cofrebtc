"""Oráculo de eventos: ficha, adoção, atestado e vigia (tudo offline, relay de pasta)."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from cofre import secp, selo
from cofre.chaves import json_canonico
from cofre.oraculo import atestado as A
from cofre.oraculo import ficha as F
from cofre.oraculo import nostr
from cofre.oraculo import selo_resultado as SR
from cofre.oraculo.__main__ import main as cli
from cofre.oraculo.vigia import VigiaOraculos, placar

EMISSOR, ORACULO, ORACULO2, ORACULO3, VIGIA = 0xE1, 0x0A1, 0x0A2, 0x0A3, 0x51

MOMENTO = F.instante("2030-01-01T00:00:00Z")
LIMITE = F.instante("2030-01-02T00:00:00Z")


def ficha_eleicao(**mudar):
    f = {"v": 0, "titulo": "eleicao-prefeito-cidadex-2028", "idioma": "pt-BR", "modelo": "eleicao/v0",
         "pergunta": "Quem será declarado eleito prefeito de Cidade X?", "tipo": "lista",
         "resultados": ["Fulano", "Beltrano", "Outro", "Indefinido"],
         "fontes": [{"nome": "TSE, resultado oficial", "url": "https://exemplo.invalid/tse"}],
         "regra_fontes": "unica", "momento": "2030-01-01T00:00:00Z", "limite": "2030-01-02T00:00:00Z",
         "casos": ["Recontagem depois do momento não altera o resultado."]}
    f.update(mudar)
    return f


def ficha_preco():
    return {"v": 0, "titulo": "preco-btc-usd-2030-01-01", "idioma": "pt-BR", "modelo": "preco/v0",
            "pergunta": "Qual o preço do BTC em dólares às 00:00 UTC de 1/1/2030?", "tipo": "numero",
            "numero": {"unidade": "USD", "base": 2, "digitos": 20, "sinal": False, "precisao": 0,
                       "fora_da_faixa": "satura"},
            "fontes": [{"nome": "A"}, {"nome": "B"}, {"nome": "C"}], "regra_fontes": "mediana",
            "momento": "2030-01-01T00:00:00Z", "limite": "2030-01-02T00:00:00Z", "casos": []}


class TestNostr(unittest.TestCase):
    def test_id_e_assinatura(self):
        ev = nostr.criar(EMISSOR, 1, [["t", "oi"]], "olá, ção", 1700000000)
        nostr.conferir(ev)
        self.assertEqual(ev["pubkey"], secp.xonly(EMISSOR).hex())
        for campo, valor in (("content", "outro"), ("created_at", 1), ("tags", [])):
            with self.assertRaises(ValueError):
                nostr.conferir({**ev, campo: valor})

    def test_relay_ignora_mensagem_adulterada(self):
        with tempfile.TemporaryDirectory() as d:
            relay = nostr.RelayPasta(d)
            ev = nostr.criar(EMISSOR, 1, [], "a", 1)
            relay.publicar(ev)
            falso = {**nostr.criar(EMISSOR, 1, [], "b", 2), "content": "trocado"}
            Path(d, f"{falso['id']}.json").write_text(json.dumps(falso), encoding="utf-8")
            self.assertEqual([e["id"] for e in relay.buscar()], [ev["id"]])


class TestFicha(unittest.TestCase):
    def test_exemplos_validos(self):
        for f in (ficha_eleicao(), ficha_preco()):
            fi = F.ler(F.mensagem(EMISSOR, f))
            self.assertEqual(fi.autor, secp.xonly(EMISSOR).hex())
            self.assertTrue(fi.nome.endswith(fi.id[:8]))

    def test_mesmo_conteudo_mesmo_x_ids_diferentes(self):
        a = F.mensagem(EMISSOR, ficha_eleicao(), 1)
        b = F.mensagem(ORACULO, ficha_eleicao(), 1)
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(nostr.etiqueta(a, "x"), nostr.etiqueta(b, "x"))

    def test_fichas_invalidas(self):
        ruins = [
            ficha_eleicao(resultados=["Fulano", "Beltrano"]),                    # sem Indefinido
            ficha_eleicao(resultados=["Indefinido", "Fulano", "Beltrano"]),      # Indefinido fora do fim
            ficha_eleicao(resultados=["A", "A", "Indefinido"]),                  # repetido
            ficha_eleicao(extra="x"),                                            # campo desconhecido
            ficha_eleicao(fontes=[{"nome": "a"}, {"nome": "b"}]),                # 'unica' com duas fontes
            ficha_eleicao(regra_fontes="mediana"),                               # mediana em lista
            ficha_eleicao(limite="2029-12-31T00:00:00Z"),                        # limite antes do momento
            ficha_eleicao(momento="amanhã"),                                     # data inválida
            ficha_eleicao(titulo="Com Espaço"),
            ficha_eleicao(v=1),
        ]
        sem_casos = ficha_eleicao()
        del sem_casos["casos"]
        ruins.append(sem_casos)
        for f in ruins:
            with self.assertRaises(ValueError, msg=str(f)):
                F.validar(f)

    def test_conteudo_nao_canonico_ou_x_errado(self):
        f = ficha_eleicao()
        tags = [["x", F.hash_conteudo(f)]]
        ev = nostr.criar(EMISSOR, nostr.KIND_FICHA, tags, json.dumps(f, indent=1))
        with self.assertRaises(ValueError):
            F.ler(ev)
        ev = nostr.criar(EMISSOR, nostr.KIND_FICHA, [["x", "00" * 32]], json_canonico(f))
        with self.assertRaises(ValueError):
            F.ler(ev)


class TestAtestado(unittest.TestCase):
    def setUp(self):
        self.fi = F.ler(F.mensagem(EMISSOR, ficha_eleicao()))
        self.ad = A.ler_adocao(A.adotar(ORACULO, self.fi), self.fi)

    def test_selo_abre_so_com_o_resultado_certo(self):
        pontos = self.ad.pontos(self.fi)
        self.assertEqual(len(pontos), 4)
        selo_b = selo.selar(pontos[1], b"so se Beltrano")
        at = A.ler_atestado(A.atestar(ORACULO, self.fi, self.ad, "Beltrano"), self.fi, self.ad)
        self.assertEqual(selo.abrir(selo_b, at.segredo), b"so se Beltrano")
        with self.assertRaises(ValueError):
            selo.abrir(selo.selar(pontos[0], b"so se Fulano"), at.segredo)
        self.assertTrue(A.conferir_hash(at, self.ad))

    def test_adocao_e_deterministica(self):
        outra = A.ler_adocao(A.adotar(ORACULO, self.fi), self.fi)
        self.assertEqual(outra.nonce, self.ad.nonce)
        self.assertEqual(outra.hashes_pagamento, self.ad.hashes_pagamento)
        outra_ficha = F.ler(F.mensagem(EMISSOR, ficha_eleicao(titulo="outra")))
        self.assertNotEqual(A.ler_adocao(A.adotar(ORACULO, outra_ficha), outra_ficha).nonce, self.ad.nonce)

    def test_atestado_de_outra_chave_ou_outro_nonce_nao_vale(self):
        with self.assertRaises(ValueError):
            A.atestar(ORACULO2, self.fi, self.ad, 0)
        # Oráculo 2 assina com a própria adoção e tenta passar como atestado da adoção 1.
        ad2 = A.ler_adocao(A.adotar(ORACULO2, self.fi), self.fi)
        ev2 = A.atestar(ORACULO2, self.fi, ad2, 0)
        with self.assertRaises(ValueError):
            A.ler_atestado(ev2, self.fi, self.ad)

    def test_dois_resultados_revelam_a_chave(self):
        a = A.ler_atestado(A.atestar(ORACULO, self.fi, self.ad, 0), self.fi, self.ad)
        b = A.ler_atestado(A.atestar(ORACULO, self.fi, self.ad, 3), self.fi, self.ad)
        x = A.recuperar_chave(a, b, self.fi)
        self.assertEqual(secp.xonly(x), secp.xonly(ORACULO))
        # Com a chave recuperada, qualquer um assina em nome do oráculo.
        self.assertTrue(secp.verificar(secp.xonly(ORACULO), b"m" * 32, secp.assinar(x, b"m" * 32)))

    def test_ficha_numerica_ainda_nao_e_adotada(self):
        fi = F.ler(F.mensagem(EMISSOR, ficha_preco()))
        with self.assertRaises(ValueError):
            A.adotar(ORACULO, fi)


class Relogio:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class TestVigia(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.relay = nostr.RelayPasta(self.tmp.name + "/relay")
        self.relogio = Relogio(MOMENTO - 86400)
        self.vigia = VigiaOraculos(self.relay, self.tmp.name + "/vigia.json", relogio=self.relogio)
        self.fev = F.mensagem(EMISSOR, ficha_eleicao(), MOMENTO - 86400)
        self.relay.publicar(self.fev)
        self.fi = F.ler(self.fev)

    def tearDown(self):
        self.tmp.cleanup()

    def adotar(self, chave, quando=None):
        ev = A.adotar(chave, self.fi, quando or self.relogio.t)
        self.relay.publicar(ev)
        return A.ler_adocao(ev, self.fi)

    def atestar(self, chave, ad, res, quando=None):
        ev = A.atestar(chave, self.fi, ad, res, created_at=quando or self.relogio.t)
        self.relay.publicar(ev)

    def tipos(self):
        return [e["tipo"] for e in self.vigia.passo()]

    def test_caminho_feliz(self):
        ad = self.adotar(ORACULO)
        self.assertEqual(self.tipos(), ["ficha", "adocao"])
        self.relogio.t = MOMENTO + 60
        self.atestar(ORACULO, ad, "Fulano")
        self.assertEqual(self.tipos(), ["atestado"])
        self.relogio.t = LIMITE + 3600
        self.assertEqual(self.tipos(), [])  # sem calote, sem repetir
        self.assertEqual(placar(self.relay, self.fi.id), {"Fulano": [secp.xonly(ORACULO).hex()]})

    def test_adocao_tardia_e_data_falsa(self):
        self.vigia.passo()
        self.relogio.t = MOMENTO + 10
        self.adotar(ORACULO)                          # datada depois do momento
        self.adotar(ORACULO2, quando=MOMENTO - 3600)  # datada antes, mas só aparece agora
        self.relogio.t = MOMENTO + 3600
        self.assertEqual(self.tipos(), ["alerta_adocao_tardia", "alerta_adocao_tardia"])

    def test_atestado_cedo(self):
        ad = self.adotar(ORACULO)
        self.vigia.passo()
        self.atestar(ORACULO, ad, "Beltrano")
        self.assertEqual(self.tipos(), ["alerta_atestado_cedo", "atestado"])

    def test_dois_resultados_entregam_a_chave(self):
        ad = self.adotar(ORACULO)
        self.vigia.passo()
        self.relogio.t = MOMENTO + 60
        self.atestar(ORACULO, ad, "Fulano")
        self.atestar(ORACULO, ad, "Beltrano")
        eventos = self.vigia.passo()
        alerta = next(e for e in eventos if e["tipo"] == "alerta_dois_resultados")
        x = int(alerta["prova"]["chave_privada_do_oraculo"], 16)
        self.assertEqual(secp.xonly(x), secp.xonly(ORACULO))

    def test_calote(self):
        self.adotar(ORACULO)
        self.vigia.passo()
        self.relogio.t = LIMITE + 60
        self.assertEqual(self.tipos(), [])  # ainda dentro da tolerância
        self.relogio.t = LIMITE + 3600
        self.assertEqual(self.tipos(), ["alerta_calote"])

    def test_atestado_depois_do_limite_nao_vale(self):
        ad = self.adotar(ORACULO)
        self.vigia.passo()
        self.relogio.t = LIMITE + 3600
        self.atestar(ORACULO, ad, "Fulano")
        self.assertEqual(sorted(self.tipos()), ["alerta_atestado_tardio", "alerta_calote"])

    def test_divergencia_na_junta(self):
        ads = [self.adotar(k) for k in (ORACULO, ORACULO2, ORACULO3)]
        self.vigia.passo()
        self.relogio.t = MOMENTO + 60
        for k, ad, res in zip((ORACULO, ORACULO2, ORACULO3), ads, ("Fulano", "Fulano", "Beltrano")):
            self.atestar(k, ad, res)
        eventos = self.vigia.passo()
        self.assertEqual([e["tipo"] for e in eventos].count("atestado"), 3)
        div = [e for e in eventos if e["tipo"] == "alerta_divergencia"]
        self.assertEqual(len(div), 1)
        self.assertEqual({t: len(o) for t, o in placar(self.relay, self.fi.id).items()}, {"Fulano": 2, "Beltrano": 1})

    def test_dois_nonces(self):
        self.adotar(ORACULO)
        conteudo = {"v": 0, "ficha": self.fi.id, "nonce": secp.xonly(12345).hex(),
                    "hashes_pagamento": ["00" * 32] * 4}
        self.relay.publicar(nostr.criar(ORACULO, nostr.KIND_ADOCAO, [["e", self.fi.id]], json_canonico(conteudo),
                                        self.relogio.t))
        self.assertIn("alerta_dois_nonces", self.tipos())

    def test_hash_prometido_errado(self):
        ad_ok = A.ler_adocao(A.adotar(ORACULO, self.fi, self.relogio.t), self.fi)
        conteudo = {"v": 0, "ficha": self.fi.id, "nonce": ad_ok.nonce, "hashes_pagamento": ["11" * 32] * 4}
        ev = nostr.criar(ORACULO, nostr.KIND_ADOCAO, [["e", self.fi.id]], json_canonico(conteudo), self.relogio.t)
        self.relay.publicar(ev)
        ad = A.ler_adocao(ev, self.fi)
        self.vigia.passo()
        self.relogio.t = MOMENTO + 60
        self.atestar(ORACULO, ad, "Outro")
        self.assertEqual(self.tipos(), ["alerta_hash", "atestado"])

    def test_alertas_assinados_e_estado_persistente(self):
        vigia = VigiaOraculos(self.relay, self.tmp.name + "/v2.json", chave=VIGIA, relogio=self.relogio)
        ad = self.adotar(ORACULO)
        vigia.passo()
        self.atestar(ORACULO, ad, "Fulano")  # antes do momento
        vigia.passo()
        alertas = self.relay.buscar(kinds=[nostr.KIND_ALERTA], autor=secp.xonly(VIGIA).hex())
        self.assertEqual(len(alertas), 1)
        self.assertEqual(json.loads(alertas[0]["content"])["tipo"], "alerta_atestado_cedo")
        self.assertIn(secp.xonly(ORACULO).hex(), nostr.etiqueta(alertas[0], "p"))
        # Outro vigia com o mesmo arquivo de estado não repete nada.
        de_novo = VigiaOraculos(self.relay, self.tmp.name + "/v2.json", chave=VIGIA, relogio=self.relogio)
        self.assertEqual(de_novo.passo(), [])


class TestSeloPorResultado(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.relay = nostr.RelayPasta(self.tmp.name)
        ev = F.mensagem(EMISSOR, ficha_eleicao(), MOMENTO - 86400)
        self.relay.publicar(ev)
        self.fi = F.ler(ev)
        self.chaves = [0x0B1, 0x0B2, 0x0B3, 0x0B4, 0x0B5]
        self.ads = []
        for k in self.chaves:
            e = A.adotar(k, self.fi, MOMENTO - 3600)
            self.relay.publicar(e)
            self.ads.append(A.ler_adocao(e, self.fi))
        self.pubs = [secp.xonly(k).hex() for k in self.chaves]

    def tearDown(self):
        self.tmp.cleanup()

    def atestar(self, j, res, quando=MOMENTO + 60):
        self.relay.publicar(A.atestar(self.chaves[j], self.fi, self.ads[j], res, created_at=quando))

    def test_um_oraculo(self):
        s = SR.selar(self.relay, self.fi.id, self.pubs[:1], "Fulano", b"oi")
        with self.assertRaises(ValueError):
            SR.abrir(self.relay, s)
        self.atestar(0, "Fulano")
        self.assertEqual(SR.abrir(self.relay, s), b"oi")

    def test_tres_de_cinco(self):
        s = SR.selar(self.relay, self.fi.id, self.pubs, "Beltrano", b"3 de 5", minimo=3)
        self.atestar(0, "Beltrano")
        self.atestar(1, "Beltrano")
        self.atestar(4, "Fulano")
        with self.assertRaises(ValueError) as c:
            SR.abrir(self.relay, s)
        self.assertIn("2 de 3", str(c.exception))
        self.assertIn("Fulano", str(c.exception))
        self.atestar(3, "Beltrano")
        self.assertEqual(SR.abrir(self.relay, s), b"3 de 5")

    def test_atestado_cedo_nao_abre(self):
        s = SR.selar(self.relay, self.fi.id, self.pubs[:1], "Fulano", b"oi")
        self.atestar(0, "Fulano", quando=MOMENTO - 10)  # antes do momento: não conta
        with self.assertRaises(ValueError):
            SR.abrir(self.relay, s)

    def test_shamir(self):
        coef = SR._polinomio(424242, 3)
        pedacos = [(x, SR._avaliar(coef, x)) for x in range(1, 6)]
        for grupo in ([0, 1, 2], [1, 3, 4], [4, 0, 2]):
            self.assertEqual(SR.juntar([pedacos[i] for i in grupo]), 424242)
        self.assertNotEqual(SR.juntar(pedacos[:2]), 424242)

    def test_recusas(self):
        with self.assertRaises(ValueError):  # oráculo que não adotou
            SR.selar(self.relay, self.fi.id, [secp.xonly(0x999).hex()], "Fulano", b"x")
        with self.assertRaises(ValueError):  # mínimo maior que a junta
            SR.selar(self.relay, self.fi.id, self.pubs[:2], "Fulano", b"x", minimo=3)
        with self.assertRaises(ValueError):
            SR.selar(self.relay, self.fi.id, self.pubs[:1], "Ninguém", b"x")


class TestLinhaDeComando(unittest.TestCase):
    def rodar(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli(list(args))
        return out.getvalue()

    def test_fluxo(self):
        with tempfile.TemporaryDirectory() as d:
            relay = os.path.join(d, "relay")
            for nome in ("emissor", "oraculo", "vigia"):
                self.rodar("chave", "--arquivo", os.path.join(d, f"{nome}.chave"))
            with self.assertRaises(SystemExit):
                self.rodar("chave", "--arquivo", os.path.join(d, "oraculo.chave"))  # não sobrescreve
            Path(d, "ficha.json").write_text(json.dumps(ficha_eleicao()), encoding="utf-8")
            saida = self.rodar("ficha", "--arquivo", os.path.join(d, "ficha.json"),
                               "--chave", os.path.join(d, "emissor.chave"), "--relay", relay)
            fid = saida.split("id (nome do evento): ")[1].strip()
            self.assertIn("Beltrano", self.rodar("adotar", "--ficha", fid, "--chave", os.path.join(d, "oraculo.chave"),
                                                 "--relay", relay))
            with self.assertRaises(SystemExit):  # antes do momento, sem --forcar
                self.rodar("atestar", "--ficha", fid, "--resultado", "Fulano",
                           "--chave", os.path.join(d, "oraculo.chave"), "--relay", relay)
            self.rodar("atestar", "--ficha", fid, "--resultado", "Fulano", "--forcar",
                       "--chave", os.path.join(d, "oraculo.chave"), "--relay", relay)
            vig = self.rodar("vigiar", "--relay", relay, "--uma-vez", "--chave", os.path.join(d, "vigia.chave"))
            self.assertIn("[ALERTA] oráculo", vig)
            self.assertIn("ANTES do momento", vig)
            ver = self.rodar("ver", "--ficha", fid, "--relay", relay)
            self.assertIn("oráculos que adotaram: 1", ver)
            pub = secp.xonly(int(Path(d, "oraculo.chave").read_text(), 16)).hex()
            selo_arq = os.path.join(d, "selo.json")
            self.rodar("selar", "--ficha", fid, "--oraculo", pub, "--resultado", "Fulano",
                       "--mensagem", "abriu", "--saida", selo_arq, "--relay", relay)
            # O único atestado foi forçado antes do momento: não conta, o selo não abre.
            with self.assertRaises(SystemExit) as c:
                self.rodar("abrir", "--selo", selo_arq, "--relay", relay)
            self.assertIn("0 de 1", str(c.exception.code))


if __name__ == "__main__":
    unittest.main()
