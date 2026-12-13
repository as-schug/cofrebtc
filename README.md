# cofrebtc

**Chaves com data marcada sobre Bitcoin.** Você paga alguns sats (Lightning ou on-chain), recebe uma
chave pública e a promessa assinada de que a chave privada correspondente será revelada quando o
bloco que você escolheu existir.

Analogia: o serviço é uma fábrica de cadeados com data. Você recebe o cadeado aberto, tranca o que
quiser com ele, e no bloco N o serviço divulga o segredo do cadeado para todos.

> Protótipo feito e testado na **regtest** (rede de teste local, moedas sem valor). Em outra rede, o
> servidor mostra os riscos e só sobe com `--aceito-riscos` (veja [Redes](#redes)).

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
   - uma assinatura Schnorr (BIP340) do serviço sobre `(serviço, N, pedido, chave, na_cadeia)`.
     O campo `na_cadeia` diz se o serviço prometeu gravar a chave na blockchain (abaixo).
     Recibos da versão 1, sem esse campo, continuam válidos.
   - um **hash de pagamento** assinado, para pagamentos Lightning condicionados ao bloco N (abaixo).

   Se a chave não aparecer, o recibo é a prova pública do calote.
3. **Publicação.** Quando o bloco N existe, o serviço:
   - publica em `/api/blocos/N` um arquivo com as chaves privadas de todos os pedidos pagos para N;
   - grava o resumo desse arquivo num OP_RETURN, num novo elo da fila (abaixo).

   A marca prova quando o arquivo existia e que ele não foi trocado depois. Ela não prova que a
   chave ficou em segredo até lá.
4. **Chave na blockchain (opcional).** Se o pedido marcou essa opção, a chave privada também é
   gravada num elo próprio da fila (abaixo), logo depois da publicação.
5. **Pagou tarde?** Se o pagamento chega quando o bloco N já existe, o pedido fica `pago_tarde`:
   não há recibo (a chave pode já ter saído) e o reembolso é manual.

### A fila de publicações

As publicações formam uma **corrente** na blockchain, como um livro de atas com as páginas
numeradas e costuradas umas nas outras:

- Cada publicação é uma transação que **gasta o "fio"** deixado pela anterior e deixa um fio
  novo na saída 0.
- O fio fica no **endereço da fila**: um taproot cuja chave interna é a própria chave do serviço,
  a mesma que assina os recibos.
  - Quem conhece a chave do serviço calcula esse endereço sozinho.
  - Só o serviço consegue gastar dele, então **ninguém falsifica um elo**.
- A primeira transação (seq 0) é o **início da fila**. `/api/info` informa onde ela está.

A marca v2, no OP_RETURN de cada elo, tem 56 bytes:

```
"CBK2" | id do serviço (8) | seq (4) | bloco (4) | quantidade (4) | resumo SHA-256 (32)
```

- O **id do serviço** são os 8 primeiros bytes da chave dele, e serve para filtrar as marcas
  de cada serviço.
- O **seq** numera os elos: 0 no início, depois 1, 2, 3...

### Chave gravada na blockchain (opção de quem pede)

Por padrão, a chave privada fica só no arquivo do site, e a blockchain guarda o resumo. Quem
quiser não depender do site paga um adicional (`--taxa-cadeia`, padrão 2.000 sats) e a chave
também vai para a blockchain, num elo próprio da fila:

```
"CBC2" | id do serviço (8) | seq (4) | bloco (4) | chave privada (32)      = 52 bytes
```

- **Autenticidade:** é um elo da fila, gasta o fio anterior, então só o serviço o grava.
- **Sem número do pedido:** quem tem o recibo calcula a chave pública e reconhece a sua. A
  blockchain não diz de qual pedido é.
- **Compatibilidade:** cabe no limite tradicional de 80 bytes do OP_RETURN e não depende da regra
  nova do Bitcoin Core v30, que aceita OP_RETURN maiores.
- **Custo:** uma transação por chave, por isso a opção é paga à parte.
- **Permanente:** a chave fica para sempre na blockchain. Por isso é escolha de quem pede.

Com `--bitcoin-pasta`, o `abrir` do cliente procura a chave na blockchain quando o site não
responde ou o arquivo não traz a chave.

O elo é gravado no banco **antes** de ser transmitido. Se o serviço cair no meio, ele
retransmite o mesmo elo, em vez de criar outro que gaste o mesmo fio.

### O vigia

Um programa que qualquer um pode rodar com o próprio nó, sem confiar no serviço:

```
python -m cofre.vigia --servidor http://127.0.0.1:8020 --bitcoin-pasta <datadir> \
    --servico <chave do serviço> --recibo recibo.json --estado vigia.json
```

Bloco a bloco, ele segue a corrente a partir do início. Avisa com `[ALERTA]` quando:

| Alerta | Quando |
|---|---|
| `alerta_cedo` | o elo foi gravado **no bloco prometido ou antes**: a chave saiu antes da hora |
| `alerta_arquivo` | o arquivo do bloco não pode ser baixado, ou não bate com a marca (assinatura, chaves ou resumo) |
| `alerta_calote` | um recibo vigiado: o bloco passou (mais `--tolerancia`) sem a chave, ou a publicação saiu sem ela |
| `alerta_cadeia` | um recibo vigiado prometia a chave na blockchain, e ela não foi gravada até o bloco prometido mais `--tolerancia` |
| `alerta_falsa` | uma marca com o id do serviço **fora** da fila: falsificação, ignorada |
| `alerta_fila` | o fio foi gasto sem marca válida, ou um elo não deixou fio: a corrente quebrou |

Detalhes:
- Chaves gravadas na blockchain aparecem como `chave_na_cadeia`. Elas confirmam o recibo mesmo
  que o site esteja fora do ar.
- O estado do vigia fica num arquivo JSON, então ele continua de onde parou.
- `--espelho` acrescenta outras fontes para baixar os arquivos.
- `--atraso N` só olha blocos com N confirmações. O vigia ainda não trata reorganizações da
  cadeia.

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

## Pagamento Lightning recebível só depois do bloco N

A Lightning sabe dizer "devolva se não for recebido até o bloco T", mas não sabe dizer "não deixe
receber antes do bloco N". O cofre preenche essa lacuna.

1. **O recibo traz um hash.** Da chave privada de cada pedido sai também um "segredo de
   pagamento" (a preimagem). O recibo traz o hash dele, `H`, assinado pelo serviço.
2. **Quem vai receber cria a invoice.** Ela é uma *hold invoice* com o hash `H`. O nó dele aceita
   o pagamento, mas não consegue concluí-lo, porque não conhece a preimagem.
3. **Quem vai pagar confere e paga.** Antes, confere que a invoice usa o `H` do recibo e que o
   prazo dela passa do bloco N. Depois de pago, o dinheiro fica "pendurado" no caminho.
4. **No bloco N, quem recebe conclui.** O cofre revela a chave; dela sai a preimagem, e quem
   recebe conclui o pagamento.
5. **Se o cofre não revelar a tempo, o dinheiro volta.** Sem a chave até o prazo da invoice, o
   pagamento volta sozinho para quem pagou.

```
# quem recebe
python -m cofre.condicional receber --recibo recibo.json --sats 5000 --lnd-pasta <lnd> --lnd-porta 8081
# quem paga, antes de pagar
python -m cofre.condicional conferir --recibo recibo.json --invoice lnbcrt... --lnd-pasta <lnd> --lnd-porta 8082
# quem recebe, que pode deixar rodando até o bloco N
python -m cofre.condicional liberar --recibo recibo.json --servidor http://127.0.0.1:8020     --lnd-pasta <lnd> --lnd-porta 8081 --aguardar
```

Testado na regtest com dois nós LND (`tests/test_condicional.py`):
- o pagamento fica pendurado e não conclui nem com uma preimagem chutada;
- no bloco N ele conclui, e quem pagou recebe a preimagem como comprovante;
- com um cofre que nunca revela, o pagamento volta e o saldo de quem pagou fica igual ao de antes.

**Limites**
- **Prazos curtos:** o dinheiro fica preso em cada canal da rota até o bloco N. Os nós limitam isso
  (o LND recusa rotas acima de cerca de 2.016 blocos) e não gostam de pagamentos pendurados por
  muito tempo. Serve para horas ou dias, não para meses.
- **Prazo mínimo:** o LND exige pelo menos 25 blocos de prazo na invoice. O pagamento sempre
  pode ficar pendurado pelo menos esse tempo.
- **A fragilidade de sempre:** o cofre conhece a preimagem desde o início e poderia entregá-la
  antes a quem recebe.

## Oráculo de eventos (rascunho)

Generalização do cofre: em vez de "o bloco N chegou", o oráculo responde a uma pergunta do mundo
real ("quem vence o jogo?"), com uma chave por resultado. O protocolo está em
[docs/FICHA.md](docs/FICHA.md), e a primeira implementação em `cofre/oraculo/`:
- **ficha:** a pergunta, como mensagem Nostr; o id dela é o nome do evento;
- **adoção:** o oráculo se compromete antes do momento, anunciando o nonce;
- **atestado:** a resposta; atestar dois resultados revela a chave privada do oráculo;
- **vigia de oráculos:** confere prazos, assinaturas, hashes prometidos, calotes e divergências,
  e publica os alertas assinados.

- **usar o resultado:**
  - selar uma mensagem que só abre se m de n oráculos atestarem um resultado;
  - cobrar por Lightning um pagamento que só é recebido se o resultado acontecer e que volta,
    se não acontecer.

Por enquanto as mensagens circulam por uma pasta que faz o papel de relay Nostr.

```
python -m cofre.oraculo chave   --arquivo oraculo.chave
python -m cofre.oraculo ficha   --arquivo ficha.json --chave emissor.chave --relay relay/
python -m cofre.oraculo adotar  --ficha <id> --chave oraculo.chave --relay relay/
python -m cofre.oraculo atestar --ficha <id> --resultado "Time A" --chave oraculo.chave --relay relay/
python -m cofre.oraculo ver     --ficha <id> --relay relay/
python -m cofre.oraculo vigiar  --relay relay/ --estado vigia.json --chave vigia.chave

# usar o resultado
python -m cofre.oraculo selar   --ficha <id> --oraculo <pub> [--oraculo <pub2> ...] --minimo 1     --resultado "Time A" --mensagem "texto" --saida selo.json --relay relay/
python -m cofre.oraculo abrir   --selo selo.json --relay relay/
python -m cofre.oraculo cobrar  --ficha <id> --oraculo <pub> --resultado "Time A" --sats 5000     --lnd-pasta <lnd> --lnd-porta 8081 --relay relay/
python -m cofre.oraculo conferir-invoice --ficha <id> --oraculo <pub> --resultado "Time A"     --invoice lnbcrt... --lnd-pasta <lnd> --lnd-porta 8082 --relay relay/
python -m cofre.oraculo liberar --ficha <id> --oraculo <pub> --resultado "Time A"     --lnd-pasta <lnd> --lnd-porta 8081 --relay relay/ --aguardar
```

## Usar

Requer Python 3.10+, sem bibliotecas externas, e um bitcoind. O LND é opcional, para Lightning.

```
python -m cofre.servidor --bitcoin-pasta <datadir-regtest> --preco 1000 --simular-pagamento --auto-minerar 10
```

Abra http://127.0.0.1:8020.

- `--lnd-pasta <pasta> --lnd-porta 8081` ativa Lightning.
- `--taxa-cadeia 2000` é o adicional para gravar a chave na blockchain; `0` desliga a opção.
- On-chain fica sempre ativo: usa a carteira `--carteira` (padrão `cofre`), que também precisa de
  saldo para pagar as marcas.

Do lado do cliente:

```
python -m cofre.cliente pedir --servidor http://127.0.0.1:8020 --bloco 1800 --forma ln [--na-cadeia]
python -m cofre.cliente buscar --servidor http://127.0.0.1:8020 <id> -o recibo.json
python -m cofre.cliente combinar recibo.json --segredo segredo.txt -o combinada.json
python -m cofre.cliente selar combinada.json "meu lance: 42" -o selo.json
# ...depois do bloco 1800:
python -m cofre.cliente abrir selo.json --segredo segredo.txt --servidor http://127.0.0.1:8020 --bitcoin-pasta <datadir>
```

`selar` só precisa da combinada, que é pública. Qualquer pessoa pode selar uma mensagem que só
abre depois do bloco N e com o segredo do cliente.

### Redes

As três ferramentas (servidor, cliente e vigia) aceitam a opção `--rede`, com estes valores:

| `--rede` | Rede | Porta RPC padrão |
|---|---|---|
| `regtest` (padrão) | rede local de testes | 18443 |
| `signet` | rede pública de testes | 38332 |
| `testnet4` | rede pública de testes | 48332 |
| `test` | testnet3 | 18332 |
| `main` | Bitcoin de verdade | 8332 |

- A rede define onde procurar o `.cookie` dentro da pasta do nó e qual porta usar. `--rpc-porta`
  troca a porta.
- As ferramentas conferem que o nó está mesmo na rede pedida, para evitar usar a carteira errada
  por engano.
- Fora da regtest:
  - o servidor lista os riscos deste protótipo e só sobe com `--aceito-riscos`;
  - `--auto-minerar` não funciona;
  - `--simular-pagamento` funciona, mas avisa que qualquer um recebe chaves sem pagar.

### API

| Método | Caminho | O que faz |
|---|---|---|
| GET | `/api/info` | chave do serviço, altura, preço, blocos permitidos |
| POST | `/api/pedidos` | `{"bloco": N, "forma": "ln" \| "onchain" \| "simulado", "na_cadeia": false}` |
| GET | `/api/pedidos/<id>` | estado; o recibo depois de pago |
| POST | `/api/pedidos/<id>/simular` | marca como pago (só com `--simular-pagamento`) |
| GET | `/api/blocos` | últimas publicações |
| GET | `/api/blocos/<N>` | arquivo com as chaves privadas do bloco N, a âncora (txid, seq, bloco) e os elos das chaves gravadas na blockchain |
| GET | `/api/fila` | elos da fila (seq, tipo, bloco prometido, txid, altura) |

## Testes

```
python -m unittest discover -s tests -t .
```

- `tests/test_fila_vigia.py` testa o vigia contra um nó falso, com todos os alertas.
- `tests/test_oraculo.py` testa o oráculo de eventos: fichas válidas e inválidas, selos por
  resultado, chave revelada por dois atestados e todos os alertas do vigia de oráculos.
- `tests/test_oraculo_ln.py` testa o pagamento Lightning por resultado do oráculo (precisa dos
  dois nós LND).
- `tests/test_condicional.py` testa o pagamento Lightning recebível só depois do bloco N (precisa
  dos dois nós LND).
- `tests/test_regtest.py` roda o ciclo completo num nó de verdade:
  - on-chain e, com dois nós LND, Lightning;
  - o vigia seguindo a fila e pegando uma revelação antecipada e uma marca falsificada.

  Esses testes são pulados sem as variáveis descritas no topo do arquivo, como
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
- **Reorganizações:** nem o serviço nem o vigia tratam uma cadeia que "volta". Na mainnet, use
  `--atraso` no vigia.
- **Fundos da fila:** a carteira do serviço precisa de saldo para as taxas de cada elo. Sem saldo,
  o arquivo sai no site, mas o elo fica esperando.
