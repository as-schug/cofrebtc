"""Ferramenta do cliente: pedir, conferir, combinar com um segredo próprio, selar e abrir.

    python -m cofre.cliente pedir --servidor URL --bloco N [--forma ln]
    python -m cofre.cliente buscar --servidor URL ID [-o recibo.json]
    python -m cofre.cliente conferir-recibo recibo.json [--servico HEX]
    python -m cofre.cliente combinar recibo.json [--segredo segredo.txt] [-o combinada.json]
    python -m cofre.cliente selar combinada.json "mensagem" [-o selo.json]
    python -m cofre.cliente abrir selo.json --segredo segredo.txt --servidor URL
    python -m cofre.cliente conferir-publicacao --servidor URL N [--bitcoin-pasta PASTA]

"combinar" é a derivação própria do cliente: P_total = P_N (do serviço) + P_cliente.
Quem tiver a combinada pode selar mensagens que só abrem com as duas partes:
a do serviço (revelada no bloco N) e o segredo do cliente.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import chaves, fila, secp, selo
from .cadeia import conferir_elo
from .nos import REDES, conectar_no


def _http(url: str, corpo: dict | None = None) -> dict:
    dados = None if corpo is None else json.dumps(corpo).encode()
    req = urllib.request.Request(url, data=dados, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("erro", e.reason)
        except ValueError:
            msg = e.reason
        raise SystemExit(f"servidor respondeu {e.code}: {msg}") from e


def _ler(caminho: str) -> dict:
    return json.loads(Path(caminho).read_text(encoding="utf-8"))


def _gravar(obj: dict, caminho: str | None) -> None:
    texto = json.dumps(obj, indent=2, ensure_ascii=False)
    if caminho:
        Path(caminho).write_text(texto + "\n", encoding="utf-8")
        print(f"gravado em {caminho}")
    else:
        print(texto)


def ler_segredo(caminho: str, criar: bool = False) -> int:
    p = Path(caminho)
    if not p.exists():
        if not criar:
            raise SystemExit(f"segredo não encontrado: {caminho}")
        k = secrets.randbelow(secp.N - 1) + 1
        p.write_text(k.to_bytes(32, "big").hex() + "\n", encoding="utf-8")
        print(f"segredo novo criado em {caminho} — guarde-o; sem ele, nada abre", file=sys.stderr)
        return k
    k = int(p.read_text(encoding="utf-8").strip(), 16)
    if not secp.privada_valida(k):
        raise SystemExit("segredo inválido")
    return k


def publicacao_conferida(servidor: str, bloco: int, servico: str | None, rpc=None) -> dict:
    """Baixa o arquivo do bloco, confere assinatura e chaves e, com um nó, a marca na cadeia."""
    arq = _http(f"{servidor.rstrip('/')}/api/blocos/{bloco}")
    resumo = chaves.conferir_publicacao(arq, servico)
    if rpc is not None:
        ancora = arq.get("ancora") or {}
        if not ancora.get("txid"):
            raise SystemExit("a publicação ainda não tem marca na cadeia")
        elo = conferir_elo(rpc, ancora["txid"], bytes.fromhex(arq["servico"]), ancora.get("hash"))
        m = elo.marca
        if not isinstance(m, fila.Marca) or (m.bloco, m.quantidade, m.resumo) != (bloco, len(arq["chaves"]), resumo):
            raise SystemExit("a marca na cadeia não corresponde a este arquivo")
        if elo.altura is None:
            print(f"elo {m.seq} da fila ainda não confirmado (na mempool)", file=sys.stderr)
        elif elo.altura <= bloco:
            raise SystemExit(f"marca confirmada no bloco {elo.altura}, antes do bloco {bloco} existir: "
                             "chave revelada cedo!")
        else:
            print(f"elo {m.seq} da fila confirmado no bloco {elo.altura}", file=sys.stderr)
    return arq


def chave_da_cadeia(rpc, chave_publica: bytes, desde: int) -> int | None:
    """Procura, do bloco `desde` em diante, uma marca CBC2 com a chave privada desta pública.

    Não precisa conferir quem gravou: se a privada corresponde à pública do recibo, ela
    serve, venha de onde vier.
    """
    for h in range(desde, rpc.getblockcount() + 1):
        for tx in rpc.getblock(rpc.getblockhash(h), 2)["tx"][1:]:
            m = fila.marca_da_tx(tx)
            if isinstance(m, fila.MarcaChave) and m.chave_publica == chave_publica:
                print(f"chave lida da blockchain: bloco {h}, tx {tx['txid']}", file=sys.stderr)
                return m.privada
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="cliente do cofrebtc")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pedir")
    p.add_argument("--servidor", required=True)
    p.add_argument("--bloco", type=int, required=True)
    p.add_argument("--forma", default="ln")
    p.add_argument("--na-cadeia", action="store_true",
                   help="paga o adicional para a chave também ser gravada na blockchain (permanente)")

    p = sub.add_parser("buscar")
    p.add_argument("--servidor", required=True)
    p.add_argument("id")
    p.add_argument("-o", "--saida")

    p = sub.add_parser("conferir-recibo")
    p.add_argument("recibo")
    p.add_argument("--servico", help="chave do serviço que você espera (x-only, hex)")

    p = sub.add_parser("combinar")
    p.add_argument("recibo")
    p.add_argument("--segredo", default="segredo.txt")
    p.add_argument("-o", "--saida")

    p = sub.add_parser("selar")
    p.add_argument("combinada")
    p.add_argument("mensagem")
    p.add_argument("--servico")
    p.add_argument("-o", "--saida")

    p = sub.add_parser("abrir")
    p.add_argument("selo")
    p.add_argument("--segredo", required=True)
    p.add_argument("--servidor", required=True)
    p.add_argument("--bitcoin-pasta", help="confere também a marca na cadeia com o seu nó")
    p.add_argument("--rede", default="regtest", choices=list(REDES))
    p.add_argument("--rpc-porta", type=int)

    p = sub.add_parser("conferir-publicacao")
    p.add_argument("--servidor", required=True)
    p.add_argument("bloco", type=int)
    p.add_argument("--servico")
    p.add_argument("--bitcoin-pasta")
    p.add_argument("--rede", default="regtest", choices=list(REDES))
    p.add_argument("--rpc-porta", type=int)

    a = ap.parse_args(argv)
    for f in (sys.stdout, sys.stderr):  # console do Windows não usa UTF-8 por padrão
        if hasattr(f, "reconfigure") and (f.encoding or "").lower() != "utf-8":
            f.reconfigure(encoding="utf-8")
    rpc = None
    if getattr(a, "bitcoin_pasta", None):
        rpc = conectar_no(a.bitcoin_pasta, a.rede, a.rpc_porta)

    if a.cmd == "pedir":
        _gravar(_http(f"{a.servidor.rstrip('/')}/api/pedidos",
                      {"bloco": a.bloco, "forma": a.forma, "na_cadeia": a.na_cadeia}), None)
    elif a.cmd == "buscar":
        ped = _http(f"{a.servidor.rstrip('/')}/api/pedidos/{a.id}")
        if "recibo" not in ped:
            raise SystemExit(f"ainda sem recibo (estado: {ped['estado']})")
        chaves.conferir_recibo(ped["recibo"])
        _gravar(ped["recibo"], a.saida)
    elif a.cmd == "conferir-recibo":
        r = _ler(a.recibo)
        chaves.conferir_recibo(r, a.servico)
        print(f"recibo válido: bloco {r['bloco']}, serviço {r['servico']}")
    elif a.cmd == "combinar":
        r = _ler(a.recibo)
        chaves.conferir_recibo(r)
        c = chaves.combinar(r, ler_segredo(a.segredo, criar=True))
        _gravar(c.to_dict(), a.saida)
    elif a.cmd == "selar":
        c = chaves.Combinada.from_dict(_ler(a.combinada))
        c.conferir(a.servico)  # recibo + prova de posse: sem chave trapaceira
        s = selo.selar(c.total, a.mensagem.encode())
        s["combinada"] = c.to_dict()
        _gravar(s, a.saida)
    elif a.cmd == "abrir":
        s = _ler(a.selo)
        c = chaves.Combinada.from_dict(s["combinada"])
        c.conferir()
        k_cliente = ler_segredo(a.segredo)
        if secp.publica(k_cliente) != c.chave_cliente:
            raise SystemExit("este segredo não é o da combinada")
        k_n, motivo = None, ""
        try:
            arq = publicacao_conferida(a.servidor, c.recibo["bloco"], c.recibo["servico"], rpc)
            k_n = chaves.privada_do_pedido(arq, c.recibo["pedido"])
            if k_n is None:
                motivo = "o serviço não publicou a chave deste pedido no arquivo"
        except (SystemExit, OSError) as e:
            motivo = f"arquivo do serviço indisponível ({e})"
        if k_n is None and rpc is not None and c.recibo.get("na_cadeia"):
            print(f"{motivo}; procurando a chave na blockchain", file=sys.stderr)
            k_n = chave_da_cadeia(rpc, bytes.fromhex(c.recibo["chave_publica"]), c.recibo["bloco"] + 1)
        if k_n is None:
            dica = "" if rpc is not None or not c.recibo.get("na_cadeia") else                 " (com --bitcoin-pasta eu procuro a chave na blockchain)"
            raise SystemExit(f"{motivo}{dica}: guarde o recibo como prova")
        if secp.publica(k_n).hex() != c.recibo["chave_publica"]:
            raise SystemExit("chave publicada não corresponde à do recibo")
        sys.stdout.write(selo.abrir(s, chaves.privada_total(k_n, k_cliente)).decode() + "\n")
    elif a.cmd == "conferir-publicacao":
        arq = publicacao_conferida(a.servidor, a.bloco, a.servico, rpc)
        print(f"publicação válida: bloco {arq['bloco']}, {len(arq['chaves'])} chave(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
