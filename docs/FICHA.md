# Ficha do evento — rascunho, versão 0

> **Estado:** rascunho para discussão, com uma primeira implementação em `cofre/oraculo/`
> (ficha, adoção, atestado e vigia, sobre um relay de pasta). Os números de "kind" do Nostr são
> provisórios. A mensagem assinada para cada resultado ainda é própria, não a do padrão dos DLCs,
> que precisa ser conferida na especificação original.

## O que já está implementado

| Parte | Onde | Situação |
|---|---|---|
| Mensagens Nostr (id, assinatura) e relay de pasta | `cofre/oraculo/nostr.py` | feito; sem vetor oficial do NIP-01 conferido |
| Ficha: campos, regras, nome do evento | `cofre/oraculo/ficha.py` | feito, para `lista` e `numero` |
| Adoção e atestado, com um hash de pagamento por resultado | `cofre/oraculo/atestado.py` | feito só para `lista` |
| Atestar dois resultados revela a chave do oráculo | `atestado.recuperar_chave` | feito e testado |
| Vigia de oráculos, com alertas assinados (kind 3883) | `cofre/oraculo/vigia.py` | feito |
| Linha de comando | `python -m cofre.oraculo` | feito |
| Selar mensagem por resultado, com junta m de n (Shamir) | `cofre/oraculo/selo_resultado.py` | feito |
| Pagamento Lightning recebível só se o resultado acontecer | `cofre/oraculo/pagamento.py` | feito e testado na regtest |
| Relay Nostr de verdade | — | a fazer (passo 5) |
| Formato exato do dlcspecs, eventos numéricos | — | a fazer |

A mensagem assinada para o resultado `i` é
`hash_marcado("cofrebtc/oraculo/resultado/v0", id_da_ficha | i (4 bytes) | texto)`, e o nonce
do oráculo para cada ficha é derivado da chave dele e do id da ficha: o mesmo para a mesma
ficha, nunca repetido entre fichas.

## Para que serve

Transformar um acontecimento do mundo real ("fulano ganhou a eleição", "o BTC passou de
100 mil dólares") num **evento digital sem margem para dúvida**:
- que qualquer pessoa possa criar;
- que oráculos possam se comprometer a responder;
- e cuja resposta sirva para abrir mensagens seladas, liberar pagamentos Lightning ou liquidar
  contratos (DLCs).

O padrão de oráculos dos DLCs já define o formato da **resposta**. Esta ficha acrescenta o
que falta: o **significado da pergunta** (fonte, momento, casos esquisitos, "indefinido").

## As três mensagens

Tudo circula como mensagens Nostr (NIP-01): JSON assinado com uma chave secp256k1 (BIP340),
publicado em relays, que são servidores públicos de mensagens. A assinatura usa a mesma
matemática do `cofre/secp.py`.

| # | Mensagem | Quem assina | Kind (provisório) | Quando |
|---|---|---|---|---|
| 1 | **Ficha**: a pergunta | o emissor (qualquer pessoa) | 3880 | antes do evento |
| 2 | **Adoção**: "eu respondo a esta ficha" | cada oráculo | 3881 | antes do momento |
| 3 | **Atestado**: "o resultado foi X" | o oráculo que adotou | 3882 | depois do momento, até o limite |

Os kinds ficam na faixa 1000–9999, de mensagens **regulares**, que não podem ser editadas.
Mensagens "substituíveis" (10000–19999) e "endereçáveis" (30000–39999) são **proibidas**: o
emissor poderia trocar a pergunta depois das apostas.

### O nome do evento

- O **nome oficial** do evento é o **id da mensagem da ficha**. O Nostr o calcula como o hash
  de autor + data + kind + etiquetas + conteúdo.
- Na tela, mostra-se o título com o começo do id: `eleicao-prefeito-cidadex-2028 #3fa9c2e1`.
- A ficha leva também a etiqueta `x` com o SHA-256 **só do conteúdo**. Duas pessoas que
  publicarem a mesma ficha geram eventos diferentes, mas com o mesmo `x`; assim dá para achar
  as "irmãs".
- Um **resultado** é identificado por id da ficha + posição na lista: `#3fa9c2e1/0`.

## 1. A ficha (kind 3880)

O `content` da mensagem é a ficha em **JSON canônico**: chaves em ordem alfabética, sem
espaços, UTF-8. É o mesmo `json_canonico` do cofre.

### Campos

| Campo | Obrigatório | O que é |
|---|---|---|
| `v` | sim | versão da ficha; hoje `0` |
| `titulo` | sim | apelido curto, só letras minúsculas, números e hífens |
| `idioma` | sim | idioma do texto, como `pt-BR` |
| `pergunta` | sim | a pergunta, em uma frase sem ambiguidade |
| `tipo` | sim | `lista` (um entre vários resultados) ou `numero` (um valor) |
| `resultados` | se `lista` | lista de textos; o **último é obrigatoriamente `Indefinido`** |
| `numero` | se `numero` | formato do valor (abaixo) |
| `fontes` | sim | uma ou mais fontes: `{"nome": ..., "url": ...}` |
| `regra_fontes` | sim | `unica`, `mediana` (números) ou `maioria` (listas) |
| `momento` | sim | data e hora UTC em que se olha a fonte (ISO 8601, `Z`) |
| `limite` | sim | até quando o oráculo deve atestar; depois disso, vale o reembolso |
| `casos` | sim | regras para casos esquisitos, escritas antes; pode ser lista vazia, mas precisa existir |
| `modelo` | não | o modelo usado, como `eleicao/v0` (ver Modelos) |

Regras que valem sempre, mesmo que não estejam escritas na ficha:
1. **Na dúvida, Indefinido.** Fonte fora do ar, resultado contraditório ou caso não previsto
   resultam em `Indefinido`. Num evento numérico, resultam em **nenhum atestado**.
2. **Vale o que a fonte dizia no momento.** Mudanças posteriores (recontagem, correção) não
   alteram o resultado.
3. **Sem atestado até o `limite`, os contratos se desfazem.** Os DLCs já têm um caminho de
   reembolso por prazo; pagamentos Lightning travados voltam sozinhos.

### Formato `numero`

Segue o "digit decomposition" dos DLCs: o valor é escrito dígito a dígito e o oráculo assina
cada dígito. Isso permite contratos do tipo "acima de X".

| Campo | Exemplo | O que é |
|---|---|---|
| `unidade` | `"USD"` | unidade do valor |
| `base` | `2` | base dos dígitos (os DLCs costumam usar 2) |
| `digitos` | `20` | quantos dígitos; com base 2 e 20 dígitos, vai de 0 a 1.048.575 |
| `sinal` | `false` | se aceita negativos |
| `precisao` | `0` | casas decimais (`2` → o valor é dividido por 100) |
| `fora_da_faixa` | `"satura"` | acima do máximo, atesta o máximo; abaixo do mínimo, o mínimo |

### Exemplo: eleição

```json
{
  "v": 0,
  "titulo": "eleicao-prefeito-cidadex-2028",
  "idioma": "pt-BR",
  "modelo": "eleicao/v0",
  "pergunta": "Quem será declarado eleito prefeito de Cidade X na eleição municipal de 2028?",
  "tipo": "lista",
  "resultados": ["Fulano", "Beltrano", "Outro", "Indefinido"],
  "fontes": [{"nome": "TSE, resultado oficial", "url": "https://…"}],
  "regra_fontes": "unica",
  "momento": "2028-10-10T15:00:00Z",
  "limite": "2028-10-17T15:00:00Z",
  "casos": [
    "Recontagem ou mudança depois do momento não altera o resultado.",
    "Cassação depois do momento não altera o resultado: a pergunta é 'declarado eleito'.",
    "Sem eleito declarado no momento (2º turno pendente, eleição adiada ou anulada): Indefinido."
  ]
}
```

(Mostrado com espaços para leitura; o `content` real é a versão canônica, sem espaços.)

### Exemplo: preço do BTC

```json
{
  "v": 0,
  "titulo": "preco-btc-usd-2027-01-01",
  "idioma": "pt-BR",
  "modelo": "preco/v0",
  "pergunta": "Qual o preço do BTC em dólares às 00:00 UTC de 1/1/2027?",
  "tipo": "numero",
  "numero": {"unidade": "USD", "base": 2, "digitos": 20, "sinal": false, "precisao": 0,
             "fora_da_faixa": "satura"},
  "fontes": [{"nome": "Corretora A", "url": "https://…"},
             {"nome": "Corretora B", "url": "https://…"},
             {"nome": "Corretora C", "url": "https://…"}],
  "regra_fontes": "mediana",
  "momento": "2027-01-01T00:00:00Z",
  "limite": "2027-01-02T00:00:00Z",
  "casos": [
    "Usa o último negócio do par BTC/USD até o momento em cada corretora.",
    "Corretora fora do ar: usa a mediana das restantes; com menos de duas, nenhum atestado."
  ]
}
```

### A mensagem Nostr

```json
{
  "kind": 3880,
  "pubkey": "<chave do emissor>",
  "created_at": 1797000000,
  "tags": [
    ["x", "<sha256 do content>"],
    ["titulo", "eleicao-prefeito-cidadex-2028"],
    ["momento", "2028-10-10T15:00:00Z"],
    ["t", "ficha-evento"]
  ],
  "content": "<ficha em JSON canônico>",
  "id": "<calculado pelo Nostr: este é o nome do evento>",
  "sig": "<assinatura do emissor>"
}
```

As etiquetas `titulo` e `momento` repetem dados da ficha só para facilitar a busca nos relays.
Em caso de diferença, **vale o `content`**.

## 2. A adoção (kind 3881)

Um oráculo diz: "vou responder a esta ficha". A mensagem leva o **anúncio no formato dos
DLCs**:
- o compromisso com os "nonces": um número secreto por evento, com a parte pública anunciada
  antes;
- o nome do evento no padrão DLC, que é **o id da ficha em hexadecimal**.

```json
{
  "kind": 3881,
  "pubkey": "<chave do oráculo>",
  "tags": [
    ["e", "<id da ficha>"],
    ["x", "<sha256 do content da ficha>"]
  ],
  "content": {
    "anuncio_dlc": "<anúncio do oráculo no formato dlcspecs, em hexadecimal>",
    "hashes_pagamento": ["<H0>", "<H1>", "<H2>", "<H3>"],
    "caucao": {"txid": "…", "vout": 0, "sats": 1000000},
    "ancora": {"servico": "<id do cofre>", "seq": 42}
  }
}
```

Regras:
- **Adoção depois do `momento` não vale.** O vigia alerta.
- **Dois oráculos podem adotar a mesma ficha;** é assim que se forma a junta (3 de 5, por
  exemplo).
- `hashes_pagamento` (opcional): um hash por resultado, para pagamentos Lightning
  condicionados ao resultado (como em `cofre/condicional.py`). Antes, o oráculo calcula, para
  cada resultado, a assinatura que daria se ele acontecesse, e publica o hash de um segredo
  derivado dela. Depois do atestado, qualquer um confere se o hash prometido bate.
- `caucao` (opcional): uma moeda travada na chave do oráculo. Se ele atestar **dois
  resultados diferentes** com o mesmo nonce, a matemática revela a chave privada dele, e
  qualquer um pode levar a caução.
- `ancora` (opcional): a adoção também gravada na fila do cofre, para provar a data sem
  depender dos relays.

## 3. O atestado (kind 3882)

```json
{
  "kind": 3882,
  "pubkey": "<chave do oráculo>",
  "tags": [
    ["e", "<id da ficha>"],
    ["e", "<id da adoção>"]
  ],
  "content": {
    "resultado": 0,
    "texto": "Fulano",
    "atestado_dlc": "<atestado no formato dlcspecs, em hexadecimal>",
    "evidencias": [
      {"fonte": 0, "url": "https://…", "sha256": "<hash do que foi baixado>",
       "horario": "2028-10-10T15:00:04Z"}
    ]
  }
}
```

Regras:
- **No máximo um atestado por oráculo e ficha.** Um segundo atestado diferente revela a chave
  dele.
- **`evidencias`:** o que o oráculo viu na fonte e o hash do que baixou. O vigia confere se
  outras pessoas viram o mesmo.
- **Atestado depois do `limite` não vale.** Os contratos já terão seguido para o reembolso.
- Quando o NIP-88 se firmar, o oráculo pode publicar o mesmo atestado também no kind 89, para
  as carteiras de DLC que já o leem.

## Usar o resultado (passo 4)

### Mensagem selada por resultado

1. Sorteia-se uma chave `t`, e a mensagem é selada para `t·G`.
2. `t` é cortada em n pedaços (Shamir): quaisquer m pedaços a refazem.
3. O pedaço j é selado para a chave pública do resultado escolhido, na adoção do oráculo j.
4. Com m atestados desse resultado, entre o momento e o limite, juntam-se os pedaços e a
   mensagem abre.

Com um oráculo só, é m = n = 1. Atestados fora da janela (antes do momento ou depois do
limite) não contam.

### Pagamento Lightning por resultado

1. Quem recebe cria uma hold invoice com o hash que o oráculo prometeu, na adoção, para o
   resultado.
2. Quem paga confere que o hash é o prometido, que o prazo passa do limite e que o momento ainda
   não chegou. Então paga, e o dinheiro fica pendurado.
3. Quando o oráculo atesta:
   - se atestou esse resultado, quem recebe tira a preimagem do atestado e conclui;
   - se atestou outro, ou não atestou até o limite, quem recebe cancela e o dinheiro volta na
     hora. Se ninguém fizer nada, volta sozinho no prazo da invoice.

**Cuidado:** o hash é o mesmo para todos que usam aquele oráculo e aquele resultado. Depois do
atestado a preimagem é pública, e um pagamento feito com esse hash poderia ficar com um nó do
caminho. Por isso `conferir-invoice` e `cobrar` recusam depois do momento. Pelo mesmo motivo,
esses pagamentos podem ser ligados entre si. PTLCs resolveriam as duas coisas.

## Modelos

Fichas prontas para os casos comuns, para ninguém escrever do zero. O modelo fixa a forma da
pergunta, os resultados típicos e os casos esquisitos; quem cria preenche os espaços.

| Modelo | Preenche | Casos já escritos |
|---|---|---|
| `eleicao/v0` | cargo, local, ano, candidatos | recontagem, cassação, 2º turno, anulação |
| `jogo/v0` | campeonato, times, data | adiamento, abandono, prorrogação ou pênaltis contam? |
| `preco/v0` | ativo, moeda, data, corretoras | corretora fora do ar, menos de duas fontes |
| `cambio/v0` | moedas, data, fonte oficial | feriado, dia sem cotação |

## O que o vigia confere

- **Na ficha:** os campos obrigatórios; o último resultado é `Indefinido`; o `momento` vem
  antes do `limite`.
- **Na adoção:** foi publicada antes do `momento`.
- **No atestado:**
  - existe um só por oráculo;
  - saiu entre o `momento` e o `limite`;
  - a assinatura confere com o anúncio;
  - o hash de pagamento prometido bate;
  - o próprio vigia viu nas fontes a mesma coisa que o oráculo viu.
- **Na junta:** os oráculos concordam. Se não concordarem, alerta e mostra quem divergiu.

## Quem faz o quê

- **Qualquer pessoa** publica uma ficha (a pergunta).
- **Qualquer oráculo** pode adotá-la, **antes do momento**. A adoção é o compromisso: o
  anúncio do nonce, sobre o qual as pessoas montam contratos, selam mensagens e travam
  pagamentos. Um veredito sem adoção prévia é só uma opinião assinada e não abre nada.
- **Cada usuário** escolhe em quais oráculos confiar ("A, B e C, com 2 de 3 concordando").
  Pesam nessa escolha:
  - a reputação (atestados passados, públicos no Nostr);
  - a caução;
  - os alertas do vigia.
- **Trapacear** (atestar dois resultados) entrega a chave do próprio oráculo.

## Como os oráculos são remunerados

Nos DLCs os contratos são privados, então o oráculo nem sabe quem usou o veredito dele. Não dá
para cobrar "por contrato". Modelos possíveis:

1. **Pagar pela adoção**, como o cofre hoje: quem quer o evento respondido paga uns sats para
   o oráculo adotar a ficha.
2. **Pagar só se ele cumprir** (pagamento Lightning travado, como em `cofre/condicional.py`):
   - na adoção, o oráculo publica o hash de um segredo de "cumprimento";
   - no atestado, revela o segredo e, com ele, recebe;
   - se não atestar até o limite, o pagamento volta sozinho.

   Isso garante que ele respondeu, não que respondeu certo (para isso servem a caução e o
   vigia). Limite: prazos de horas ou dias, por causa da Lightning.
3. **Assinatura** para quem usa muito: mercados, carteiras e plataformas pagam por mês, ou por
   chamada de API (L402).
4. **Gorjetas** (zaps no Nostr) de quem ganhou um contrato: voluntárias, ajudam na reputação.

**Regra para todos:** o pagamento **nunca** pode depender do resultado. O preço é fixo e
combinado antes, seja qual for o veredito; senão o oráculo teria motivo para mentir.

Sugestão: juntar 1 e 2. Paga-se pela adoção, e o pagamento só é recebido se o oráculo cumprir.

## Vários oráculos (juntas)

| Tamanho | Caminho |
|---|---|
| Pequena (2 de 3, 3 de 5) | O padrão dos DLCs já prevê vários oráculos: o contrato prepara uma chave por combinação que pode concordar. Com 3 de 5 são 10 combinações por resultado. |
| Grande (ex.: 10 de 50) | Não dá do jeito direto: são uns 10 bilhões de combinações. Há dois caminhos (abaixo). |

1. **Oráculo coletivo (FROST):**
   - os 50 criam juntos **uma chave só**, dividida em pedaços; quaisquer 10 assinam em nome do
     grupo;
   - para quem usa, parece um oráculo único: um anúncio, um atestado, um contrato simples;
   - custo: os oráculos precisam conversar para criar a chave e para assinar, e pelo menos
     10 precisam estar online.
2. **Divisão do segredo (Shamir), só para mensagens seladas:**
   - a chave da mensagem é cortada em 50 pedaços, cada um trancado na chave de resultado de um
     oráculo;
   - quaisquer 10 atestados do mesmo resultado abrem a mensagem;
   - os oráculos nem precisam se conhecer;
   - não serve para pagamentos Lightning, que só aceitam um hash.

**Cuidado com o mínimo:** com 10 de 50, podem existir 10 oráculos dizendo "Fulano" e outros
10 dizendo "Beltrano", e os dois resultados abririam. Para garantir um vencedor só, o mínimo
precisa ser **mais da metade** (26 de 50, por exemplo).

## Que perguntas cabem

Em resumo: **qualquer pergunta, escolhendo os oráculos que responderão**, com três ressalvas.

1. **A resposta precisa ser conferível.**
   - Bom: "quem foi declarado eleito segundo o TSE?", "qual o preço do BTC às 00h segundo
     estas 3 corretoras?".
   - Ruim: "o filme é bom?", "qual a sua cor preferida?". O oráculo vira juiz, e só a
     reputação sustenta a resposta.
   - Regra prática: se duas pessoas honestas, olhando a mesma fonte no mesmo momento, podem
     discordar, a ficha ainda não está pronta.
2. **Escolher os oráculos não obriga ninguém a responder.** Cada oráculo decide se adota a
   ficha, e pode cobrar por isso. Ficha sem adoção fica sem resposta.
3. **A resposta vale o que valem os oráculos.** A matemática garante que o oráculo não muda de
   ideia nem responde duas coisas; não garante que ele seja honesto. Isso vem da junta, da
   caução, do vigia e da reputação.

**Cuidado legal:** apostas em eleições e esportes têm regras próprias em muitos países,
inclusive no Brasil. O protocolo é neutro (serve para seguros, entregas, mensagens seladas),
mas, antes de oferecer apostas como serviço, é preciso checar a lei.

### Transformar subjetivo em objetivo: defina quem responde

Uma pergunta subjetiva vira objetiva quando a ficha define **quem é a fonte**:

| Subjetiva | Objetiva |
|---|---|
| "Qual a cor preferida do Fulano?" | "Que cor o Fulano declarar, assinando com a chave Nostr dele, até 31/12?" |
| "O filme é bom?" | "Que nota o filme terá no site X às 00h de tal dia?" |
| "O filme é bom?" | "O que 3 de 5 críticos escolhidos responderem?" |

O oráculo não precisa ter opinião: só registra a opinião da fonte que a ficha definiu. Quando
a fonte assina com chave própria, ela mesma é o oráculo (ver a pergunta 7, abaixo), e esse
talvez seja o caso mais limpo de todos.

## O fluxo de um pedido: o oráculo como generalização do cofre

O cliente pede ao oráculo que avalie o evento que ele escolheu e assine A ou B em tal data.
É quase o mesmo fluxo do cofre:

| Passo | Cofre de hoje | Oráculo |
|---|---|---|
| 1. Pedido | "Revele uma chave no bloco N" | "Avalie esta ficha e assine A ou B na data T" |
| 2. Conferência | N está no futuro? | A ficha é clara e a fonte é pública? Pode **recusar** |
| 3. Pagamento | Sats (LN ou L1) | Sats, de preferência só recebidos se ele cumprir |
| 4. Compromisso | Recibo com a chave pública | Adoção com o anúncio: uma chave pública **por resultado** (A, B, Indefinido) |
| 5. Uso, antes da data | Selar, combinar, pagamento condicionado | O mesmo, escolhendo o resultado: "selar para A", "pagar se B" |
| 6. Na data | Revela a chave do bloco N | Olha a fonte e revela só a chave do resultado que aconteceu |
| 7. Prova pública | Arquivo de publicação ancorado na fila | Atestado no Nostr, ancorado na fila |
| 8. Fiscalização | Vigia: prazos e calotes | Vigia: prazos, calotes e fontes |

O cofre responde sempre à mesma pergunta ("o bloco N chegou?"), com um único resultado e uma
fonte que todos conferem (a blockchain). O oráculo responde a qualquer pergunta, com vários
resultados.

Quase tudo pode ser aproveitado: pedido, pagamento, fila, vigia, mensagens seladas e pagamento
condicionado. O que muda: o pedido leva uma ficha em vez de um bloco, o serviço tem uma chave
por resultado e alguém olha a fonte.

## Liquidar uma aposta: 2 de 3 ou DLC

### Escrow 2 de 3 (o jeito mais antigo)

1. A e B depositam numa moeda que exige 2 assinaturas entre 3 chaves: A, B e oráculo.
2. Se A e B concordam sobre o resultado, os dois assinam e o oráculo nem é chamado.
3. Se discordam, o oráculo olha o evento e **assina junto com o vencedor**.
4. Se todos sumirem: no início, A e B já assinam uma transação de **reembolso** que só vale
   depois de uma data.

Funciona hoje, com carteiras comuns de multisig. Plataformas de troca entre pessoas (Bisq,
Hodl Hodl) usam algo parecido, com um árbitro.

Problemas:
- **O oráculo conhece o contrato:** quem são A e B, quanto está em jogo e onde está o dinheiro.
- **Ele pode ser comprado caso a caso:** oráculo + perdedor também são "2 de 3" e levam tudo.
- **Ele trabalha em cada contrato:** uma assinatura diferente por par de apostadores.

### DLC (a versão "assina e publica")

O oráculo **não assina transação nenhuma**. Só publica o atestado ("o resultado foi A"), e o
contrato de A e B foi montado para que esse atestado público **complete** a assinatura do
vencedor (assinaturas adaptadoras).

| | 2 de 3 | DLC |
|---|---|---|
| O oráculo sabe do contrato? | Sim | Não |
| Pode ser comprado caso a caso? | Sim, ele sabe quanto está em jogo | Difícil: um atestado vale para todos os contratos |
| Trabalho do oráculo | Uma assinatura por contrato | Um atestado por evento |
| Complexidade | Baixa, funciona hoje | Maior: assinaturas adaptadoras e transações preparadas antes |
| Reembolso se o oráculo sumir | Transação preparada com data | Igual, já faz parte do padrão |

Conclusão: o 2 de 3 serve de protótipo para entender o fluxo; o DLC é o que combina com a
ficha e o Nostr. Os dois podem ser montados na regtest para comparar.

## Perguntas em aberto

1. **Kinds:** conferir se 3880–3882 estão livres, ou se vale propor um NIP próprio, ou estender
   o NIP-88.
2. **Formato exato da assinatura:** como o padrão dos DLCs monta a mensagem assinada para cada
   resultado e para cada dígito (dlcspecs, arquivo Oracle.md).
3. **Tempo:** usar só a hora UTC, ou também um bloco do Bitcoin (o "primeiro bloco com horário
   mediano ≥ momento"), para não depender do relógio do oráculo?
4. **Idiomas:** a mesma ficha em dois idiomas gera dois ids. Aceitar traduções como fichas
   "irmãs", ligadas pela tradução, ou exigir um idioma só?
5. **Fonte que muda de endereço** (site trocou a URL): conta como fonte fora do ar?
6. **Ficha com erro de digitação:** não há edição. Publica-se uma ficha nova, e a antiga fica
   sem adoções. Vale uma etiqueta "substitui X" só como aviso?
7. **Fonte que assina:** se a própria fonte (um campeonato, uma corretora, um órgão oficial)
   publicar o resultado assinado com chave Nostr, ela vira o oráculo. Prever um campo para a
   chave da fonte nas `fontes`?
