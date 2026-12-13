# cofrebtc

**Chaves com data marcada sobre Bitcoin.** Você paga alguns sats (Lightning ou on-chain), recebe uma
chave pública e a promessa assinada de que a chave privada correspondente será revelada quando o
bloco que você escolheu existir.

Analogia: o serviço é uma fábrica de cadeados com data. Você recebe o cadeado aberto, tranca o que
quiser com ele, e no bloco N o serviço divulga o segredo do cadeado para todos.

> Protótipo para **regtest** (rede de teste local, moedas sem valor). O servidor se recusa a rodar
> em outra rede.

## A fragilidade é assumida

O serviço **conhece a chave privada desde o início**: poderia abrir antes da hora, vender a chave
ou simplesmente não publicar. Isso não é escondido. Quem usa combina a chave do serviço com um
segredo próprio:

```
P_total = P_N (do serviço) + P_cliente
```

É um cadeado de duas fechaduras. Para abrir é preciso a parte do serviço, revelada no bloco N,
**e** a parte do cliente. O serviço sozinho não abre nada.

Se terceiros precisam confiar no resultado (por exemplo, para selar um lance num leilão), a
combinada leva uma **prova de posse**: uma assinatura feita com a chave do cliente. Sem essa prova,
um cliente desonesto poderia escolher `P_cliente = Q − P_N`, com uma chave Q que ele já controla,
e abrir tudo sozinho fingindo depender do serviço. É o "ataque da chave trapaceira".

## Como funciona

1. **Pedido.** O cliente escolhe o bloco N (pelo menos `--margem` blocos à frente) e recebe uma
   cobrança.
2. **Recibo.** Pago antes do bloco N, o cliente recebe:
   - a chave pública do seu pedido;
   - uma assinatura Schnorr (BIP340) do serviço sobre `(serviço, N, pedido, chave)`.

   Se a chave não aparecer, o recibo é a prova pública do calote.
3. **Publicação.** Quando o bloco N existe, o serviço:
   - publica em `/api/blocos/N` um arquivo com as chaves privadas de todos os pedidos pagos para N;
   - grava o resumo desse arquivo num OP_RETURN.

   O OP_RETURN fica assim:

   ```
   "CBK1" | bloco (4 bytes) | quantidade (4) | resumo SHA-256 (32)   = 44 bytes
   ```

   A marca prova quando o arquivo existia e que ele não foi trocado depois. Ela não prova que a
   chave ficou em segredo até lá.
4. **Pagou tarde?** Se o pagamento chega quando o bloco N já existe, o pedido fica `pago_tarde`:
   não há recibo (a chave pode já ter saído) e o reembolso é manual.

### Uma chave por pedido, derivada do mestre

```
priv = HMAC-SHA256(mestre, "cofrebtc-chave-v1" | N | id_do_pedido) mod n
```

- O serviço só guarda o arquivo `mestre.chave`. Perder esse arquivo significa não conseguir
  publicar as chaves já vendidas.
- **Não se usa xpub/BIP32 comum** (derivação não "hardened"). Nela, quem tem o xpub e uma única
  chave filha revelada calcula a chave mestra, e a primeira publicação vazaria todas as futuras.
- Uma chave por pedido, e não uma por bloco. Se todos os clientes do bloco N recebessem a mesma
  chave, bastaria um pagar e repassá-la.

## Usar

Requer Python 3.10+, sem bibliotecas externas, e um bitcoind em regtest. O LND é opcional, para
Lightning.

```
python -m cofre.servidor --bitcoin-pasta <datadir-regtest> --preco 1000 --simular-pagamento --auto-minerar 10
```

Abra http://127.0.0.1:8020.

- `--lnd-pasta <pasta> --lnd-porta 8081` ativa Lightning.
- On-chain fica sempre ativo: usa a carteira `--carteira` (padrão `cofre`), que também precisa de
  saldo para pagar as marcas.

Do lado do cliente:

```
python -m cofre.cliente pedir --servidor http://127.0.0.1:8020 --bloco 1800 --forma ln
python -m cofre.cliente buscar --servidor http://127.0.0.1:8020 <id> -o recibo.json
python -m cofre.cliente combinar recibo.json --segredo segredo.txt -o combinada.json
python -m cofre.cliente selar combinada.json "meu lance: 42" -o selo.json
# ...depois do bloco 1800:
python -m cofre.cliente abrir selo.json --segredo segredo.txt --servidor http://127.0.0.1:8020 --bitcoin-pasta <datadir>
```

`selar` só precisa da combinada, que é pública. Qualquer pessoa pode selar uma mensagem que só
abre depois do bloco N e com o segredo do cliente.

### API

| Método | Caminho | O que faz |
|---|---|---|
| GET | `/api/info` | chave do serviço, altura, preço, blocos permitidos |
| POST | `/api/pedidos` | `{"bloco": N, "forma": "ln" \| "onchain" \| "simulado"}` |
| GET | `/api/pedidos/<id>` | estado; o recibo depois de pago |
| POST | `/api/pedidos/<id>/simular` | marca como pago (só com `--simular-pagamento`) |
| GET | `/api/blocos` | últimas publicações |
| GET | `/api/blocos/<N>` | arquivo com as chaves privadas do bloco N e a âncora (txid, bloco) |

## Testes

```
python -m unittest discover -s tests -t .
```

`tests/test_regtest.py` roda o ciclo completo num nó de verdade (on-chain e, com dois nós LND,
Lightning). Os testes são pulados sem as variáveis descritas no topo do arquivo, como
`COFRE_BITCOIN_PASTA`.

## Limites do protótipo

- **Confiança no serviço:** é a fragilidade assumida. Há caminhos para reduzi-la, ainda não
  feitos:
  - dividir o mestre entre vários guardiões (k-de-n);
  - uma caução que paga o cliente se a chave não sair.
- **Criptografia em Python puro:** lenta e sem proteção contra ataques de tempo. O selo usa
  SHA-256 em modo contador com HMAC. Em produção, usar libsecp256k1 e uma cifra autenticada
  auditada, como ChaCha20-Poly1305.
- **Disponibilidade:** o arquivo do bloco fica no servidor; a cadeia guarda só o resumo. Vale
  espelhar o arquivo em outros lugares (Nostr, IPFS).
- **Pagamento detectado com o serviço fora do ar:** se o pagamento chega antes do bloco N mas o
  serviço só o vê depois, o pedido vira `pago_tarde`.
- **Reembolso** de `pago_tarde` ainda é manual.
