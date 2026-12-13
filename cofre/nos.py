"""Clientes mínimos do Bitcoin Core (JSON-RPC) e do LND (REST)."""
from __future__ import annotations

import base64
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import Any, Optional

SATS_POR_BTC = 100_000_000

# Nome da rede (como o bitcoind informa em getblockchaininfo "chain") ->
# (subpasta do .cookie, porta RPC padrão, nome da rede no LND)
REDES = {
    "main": ("", 8332, "mainnet"),
    "test": ("testnet3", 18332, "testnet"),
    "testnet4": ("testnet4", 48332, "testnet4"),
    "signet": ("signet", 38332, "signet"),
    "regtest": ("regtest", 18443, "regtest"),
}


def _rede(rede: str) -> tuple[str, int, str]:
    if rede not in REDES:
        raise ValueError(f"rede desconhecida: {rede} (use {', '.join(REDES)})")
    return REDES[rede]


def btc_para_sats(btc) -> int:
    return int((Decimal(str(btc)) * SATS_POR_BTC).to_integral_value())


def sats_para_btc(sats: int) -> Decimal:
    return (Decimal(sats) / SATS_POR_BTC).quantize(Decimal("0.00000001"))


class ErroRPC(Exception):
    def __init__(self, codigo: int, mensagem: str) -> None:
        super().__init__(f"RPC {codigo}: {mensagem}")
        self.codigo = codigo
        self.mensagem = mensagem


class BitcoinRPC:
    def __init__(self, url: str, usuario: str, senha: str, timeout: float = 30.0) -> None:
        self.url = url.rstrip("/")
        self._usuario, self._senha = usuario, senha
        self._auth = "Basic " + base64.b64encode(f"{usuario}:{senha}".encode()).decode()
        self.timeout = timeout

    @classmethod
    def da_pasta(cls, pasta: str, rede: str = "regtest", porta: Optional[int] = None,
                 host: str = "127.0.0.1") -> "BitcoinRPC":
        """Autentica pelo arquivo .cookie que o bitcoind cria na pasta de dados."""
        sub, porta_padrao, _ = _rede(rede)
        with open(os.path.join(pasta, sub, ".cookie"), encoding="utf-8") as f:
            usuario, senha = f.read().strip().split(":", 1)
        return cls(f"http://{host}:{porta or porta_padrao}", usuario, senha)

    def conferir_rede(self, rede: str) -> None:
        """Garante que o nó está na rede esperada (evita usar a carteira errada por engano)."""
        real = self.getblockchaininfo()["chain"]
        if real != rede:
            raise SystemExit(f"o nó está na rede '{real}', mas foi pedida '{rede}'")

    def carteira(self, nome: str) -> "BitcoinRPC":
        base = self.url.split("/wallet/")[0]
        return BitcoinRPC(f"{base}/wallet/{nome}", self._usuario, self._senha, self.timeout)

    def call(self, metodo: str, *params: Any) -> Any:
        corpo = json.dumps({"jsonrpc": "1.0", "id": "cofre", "method": metodo, "params": list(params)},
                           default=str).encode()
        req = urllib.request.Request(self.url, data=corpo, headers={
            "Authorization": self._auth, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                dados = json.loads(resp.read(), parse_float=Decimal)
        except urllib.error.HTTPError as e:  # o bitcoind responde erros de RPC com HTTP 4xx/5xx
            try:
                dados = json.loads(e.read(), parse_float=Decimal)
            except ValueError:
                raise ErroRPC(e.code, e.reason) from e
        if dados.get("error"):
            raise ErroRPC(dados["error"]["code"], dados["error"]["message"])
        return dados["result"]

    def __getattr__(self, metodo: str):
        if metodo.startswith("_"):
            raise AttributeError(metodo)
        return lambda *params: self.call(metodo, *params)


def conectar_no(pasta: str, rede: str, porta: Optional[int] = None) -> BitcoinRPC:
    """Para as ferramentas de linha de comando: conecta e confere a rede, com mensagens claras."""
    try:
        rpc = BitcoinRPC.da_pasta(pasta, rede, porta)
        rpc.conferir_rede(rede)
    except FileNotFoundError:
        raise SystemExit(f"não achei o .cookie do bitcoind da rede '{rede}' em {pasta}: "
                         "o nó está rodando nessa rede, com essa pasta de dados?") from None
    except OSError as e:
        raise SystemExit(f"não consegui falar com o bitcoind da rede '{rede}': {e}") from None
    return rpc


def garantir_carteira(rpc: BitcoinRPC, nome: str) -> BitcoinRPC:
    if nome not in rpc.listwallets():
        try:
            rpc.loadwallet(nome)
        except ErroRPC:
            rpc.createwallet(nome)
    return rpc.carteira(nome)


class ErroLnd(Exception):
    pass


class LndREST:
    def __init__(self, host: str, certificado: str, macaroon: str, timeout: float = 60.0) -> None:
        self.base = f"https://{host}"
        self.timeout = timeout
        self._ctx = ssl.create_default_context(cafile=certificado)
        with open(macaroon, "rb") as f:
            self._macaroon = f.read().hex()

    @classmethod
    def da_pasta(cls, pasta: str, porta_rest: int, rede: str = "regtest") -> "LndREST":
        # 127.0.0.1 e não "localhost": no Windows "localhost" tenta IPv6 primeiro e
        # perde ~2 s por chamada.
        return cls(f"127.0.0.1:{porta_rest}", os.path.join(pasta, "tls.cert"),
                   os.path.join(pasta, "data", "chain", "bitcoin", _rede(rede)[2], "admin.macaroon"))

    def _pedir(self, metodo: str, caminho: str, corpo: Optional[dict] = None):
        dados = None if corpo is None else json.dumps(corpo).encode()
        req = urllib.request.Request(self.base + caminho, data=dados, method=metodo,
                                     headers={"Grpc-Metadata-macaroon": self._macaroon,
                                              "Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx)
        except urllib.error.HTTPError as e:
            detalhe = e.read().decode(errors="replace")
            try:
                detalhe = json.loads(detalhe).get("message", detalhe)
            except ValueError:
                pass
            raise ErroLnd(f"{metodo} {caminho}: {detalhe}") from e

    def get(self, caminho: str, **params: Any) -> dict:
        if params:
            caminho += "?" + urllib.parse.urlencode(params)
        with self._pedir("GET", caminho) as resp:
            return json.loads(resp.read())

    def post(self, caminho: str, corpo: dict) -> dict:
        with self._pedir("POST", caminho, corpo) as resp:
            return json.loads(resp.read())

    def post_fluxo(self, caminho: str, corpo: dict):
        """Endpoints de streaming do LND devolvem um JSON por linha."""
        with self._pedir("POST", caminho, corpo) as resp:
            for linha in resp:
                linha = linha.strip()
                if linha:
                    msg = json.loads(linha)
                    if "error" in msg:
                        raise ErroLnd(msg["error"].get("message", str(msg["error"])))
                    yield msg.get("result", msg)
