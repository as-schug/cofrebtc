# Ideias para o cofrebtc (anotadas, ainda não decididas)

Ideias que juntam as peças que já existem: chave revelada num bloco marcado, mensagem
selada (`selar`/`abrir`), chave do cliente combinada com a do cofre (`combinar`) e pagamento
Lightning que só pode ser recebido depois do bloco N (`cofre/condicional.py`).

Ordem sugerida: urna → leilão → interruptor. O oráculo (item 4) é uma direção maior, à parte, e o
farol público (item 5) também.

## 1. Urna: votação ou palpites selados

- **Como funciona:**
  - Várias pessoas selam o voto ou palpite (um placar, uma previsão) para a mesma chave
    do cofre, a do bloco N.
  - Até o bloco N, ninguém vê o resultado parcial nem copia o palpite do outro.
  - No bloco N, uma ferramenta abre tudo de uma vez e mostra o resultado.
- **Aplicação:** bolão em que os palpites ficam escondidos até o jogo começar, o que liga
  com o superbtc.
- **O que falta:** quase nada. Uma ferramenta que junte os selos (arquivo ou URL), confira
  e abra em lote.

## 2. Leilão selado sem leiloeiro de confiança

- **Como funciona:**
  - É a urna, mais o pagamento Lightning travado.
  - Cada lance é selado para o bloco N e o valor fica num pagamento que só pode ser
    recebido depois de N.
  - No bloco N, os lances abrem juntos e só o pagamento do vencedor é concluído.
  - Os pagamentos dos perdedores não são concluídos e voltam sozinhos.
- **Limite:** os prazos da Lightning (horas ou dias) e a fragilidade de sempre: o cofre
  poderia abrir os lances antes.

## 3. Interruptor do "homem morto"

- **A ideia:**
  - Uma mensagem selada (senha, testamento, denúncia) abre no bloco N.
  - Enquanto o dono estiver bem, ele paga uns sats de vez em quando para **adiar** a data.
  - Se parar de pagar, a mensagem abre sozinha.
- **É a única das três que muda o serviço:** hoje a data de cada pedido é fixa. Precisaria de:
  - pedidos com data "adiável";
  - adiamentos assinados pelo dono;
  - um recibo cuja promessa cubra os adiamentos.

### Como impedir que o operador viole a mensagem

Com um operador só, não há garantia: quem guarda a chave pode abrir antes. Dá para tornar
isso **inútil** ou **caro**, em três camadas que se somam:

1. **O operador guarda só metade.**
   - A mensagem fica trancada com duas chaves: a do cofre e uma entregue ao herdeiro
     (em papel ou num envelope).
   - O operador sozinho não abre; o herdeiro sozinho também não, antes da data.
   - Só abre antes se os dois combinarem. Isso já existe: é o `combinar`.
2. **Vários cofres independentes (uma "junta").**
   - A chave da mensagem é cortada em 5 pedaços, cada um trancado no cofre de um operador
     diferente.
   - Quaisquer 3 pedaços bastam para abrir (divisão de segredo de Shamir).
   - Violar exige 3 operadores juntos; se 2 sumirem, a mensagem ainda abre.
3. **Caução: vazar sai caro.**
   - O operador trava uma quantia numa moeda que qualquer um que conheça a chave secreta
     pode gastar.
   - Quem comprar ou receber a chave antes da hora pode levar a caução: trair vira entregar
     o próprio dinheiro.
   - Detalhe: o Bitcoin não sabe dizer "só antes do bloco N", então o operador precisa
     recolher a caução um pouco antes da data. A proteção vale até ali.

Sugestão: começar com as camadas 1 e 2 juntas; a 3 é mais experimental.

### Outras trapaças a cobrir

- **Revelar alegando que o dono parou de pagar:**
  - cada adiamento é assinado pelo dono e gravado na fila da blockchain;
  - o vigia prova a mentira.
- **Não revelar nunca:** a junta (camada 2) resolve, porque basta a maioria cumprir.

## 4. Oráculo de eventos reais

O cofre já é um **oráculo do tempo**: diz "o bloco N chegou" revelando uma chave. O passo
seguinte é dizer **o que aconteceu**.

### A ideia central: uma chave por resultado

- **Antes do evento**, o oráculo anuncia o evento, os resultados possíveis e uma chave
  pública para cada resultado.
- **Depois do evento**, revela só a chave privada do resultado que aconteceu.

Isso encaixa no que já existe:
- **Mensagem selada:** uma mensagem para "Brasil vence" só abre se o Brasil vencer.
- **Pagamento Lightning:** um pagamento travado num resultado só é recebido se ele acontecer;
  nos outros casos, volta sozinho.
- **DLC:** apostas diretas entre duas pessoas, sem o oráculo ficar sabendo.

**Proteção contra trapaça:** seguindo o padrão dos oráculos de DLC (um "nonce" anunciado
antes), atestar **dois resultados diferentes** para o mesmo evento entrega a chave mestra do
oráculo. Com uma caução travada nessa chave, mentir para os dois lados sai caro.

### Mapa dos eventos, do mais fácil ao mais difícil

| Tipo | Exemplos | Onde está a verdade | Confiança |
|---|---|---|---|
| 1. Da própria blockchain | bloco N chegou, taxa passou de X | qualquer um confere | nenhuma (é o cofre de hoje) |
| 2. Públicos com várias fontes | preço do BTC, câmbio do BC, jogo, loteria oficial, clima, eleição | sites públicos | no operador, mas conferível depois |
| 3. Privados ou subjetivos | "a mercadoria chegou?", "o trabalho foi entregue?" | só as partes | precisa de árbitro humano |

Como reduzir a confiança no tipo 2:
- **Anúncio assinado e ancorado antes:** a pergunta e as fontes ficam registradas e não
  podem ser trocadas depois.
- **Várias fontes:** usar a mediana; uma fonte mentindo não muda o resultado.
- **Vários oráculos:** a junta, em que 3 de 5 precisam concordar.
- **O vigia:** consulta as mesmas fontes e alerta se o oráculo atestou algo diferente.

Primeiros candidatos: **preço do BTC** (várias fontes, fácil de conferir) ou **resultado de
jogo** (liga com o bolão).

### De uma frase real para um evento: a "ficha do evento"

A criptografia é fácil; o difícil é **escrever a pergunta sem margem para dúvida**. Toda ficha
responde a cinco perguntas:

1. **Qual é exatamente a pergunta?** Exemplo: "Quem será declarado eleito prefeito de Cidade
   X na eleição de 2028?"
2. **Quais são os resultados possíveis?** A lista cobre todos os casos, sempre com
   **Indefinido** (anulada, adiada, sem resultado até a data). Indefinido normalmente quer
   dizer "devolve o dinheiro de todo mundo".
3. **Quem diz a verdade (a fonte)?** Exemplo: "resultado oficial do TSE". Não vale imprensa
   nem contagem parcial.
4. **Quando se olha?** Exemplo: "primeiro bloco depois de 10/10/2028 12:00". A escolha da
   data decide o que conta (um 2º turno, por exemplo).
5. **E os casos esquisitos?** Regras escritas **antes**:
   - recontagem depois da data: vale o que estava publicado na data;
   - cassação depois: a pergunta era "declarado eleito", então não muda;
   - empate ou imprevisto: indefinido.

Regra geral: **na dúvida, Indefinido**.

Exemplo de anúncio:

```
Evento:      eleicao-prefeito-cidadex-2028
Pergunta:    Quem será declarado eleito prefeito de Cidade X?
Fonte:       resultado oficial do TSE
Momento:     primeiro bloco depois de 10/10/2028 12:00
Resultados:  Fulano | Beltrano | Outro | Indefinido
Chaves:      (uma chave pública para cada resultado)
```

### O que já existe e onde entraríamos

Já existe, segundo uma busca rápida de 13/12/2026 que trouxe mais documentação de bibliotecas
do que as especificações (conferir antes de construir):
- **O formato de oráculo dos DLCs** ("dlcspecs", arquivo Oracle.md): mensagens de
  **anúncio** e **atestado**, com hashes marcados `DLC/oracle/announcement/v0` e
  `DLC/oracle/attestation/v0`.
- **Oráculos prontos:** **Kormir** (Rust, do ecossistema dlcdevkit, publica pelo Nostr) e
  **Pythia** (eventos numéricos; um artigo diz que é usado pelo DLC Markets).
- **Publicação pelo Nostr:** um rascunho, **NIP-88** (anúncio = tipo 88, atestado = tipo 89,
  mensagens de DLC = tipo 8888). É rascunho e não vi sinal de que tenha sido aprovado.

O que falta no mundo: nesse formato, a pergunta é basicamente um nome e uma lista de
resultados. Fonte, momento, casos esquisitos e "indefinido" ficam de fora ou viram texto
livre.

Nosso protocolo seria uma camada **compatível** (as carteiras de DLC funcionariam com ele),
acrescentando:
1. a **ficha do evento**, com as cinco perguntas obrigatórias em formato fixo, que um programa
   consegue conferir;
2. o **anúncio ancorado** na fila do cofre;
3. o **vigia** conferindo as fontes;
4. um **hash de pagamento por resultado**, para pagamentos Lightning condicionados ao
   resultado;
5. a **junta** de vários oráculos.

Recomendação: não inventar a criptografia. Seguir o formato dos DLCs e dedicar o esforço à
ficha do evento.

### Quem cria e como se nomeia

- **Quem cria:** o próprio oráculo (curadoria), quem precisa (pede, paga, o oráculo aceita ou
  recusa) ou qualquer um, com os oráculos "adotando" a ficha. Sugestão: começar pela segunda,
  desenhando a ficha como documento independente para a terceira vir depois.
- **Nome:** a ficha é uma mensagem Nostr; o nome do evento é o **id dessa mensagem**. Uma
  etiqueta com o hash só do conteúdo liga fichas "irmãs".
- **Rascunho do padrão:** [FICHA.md](FICHA.md).

Fontes consultadas:
- https://docs.rs/crate/kormir/latest/source/README.md
- https://docs.rs/crate/ddk/1.1.0/source/src/nostr/messages.rs
- https://docs.rs/crate/ddk-messages/1.0.11/source/src/oracle_msgs.rs
- https://www.spark.money/research/bitcoin-dlc-oracle-attestation-markets

## 5. Farol público: uma chave por bloco, de graça

- **A ideia:**
  - Um serviço livre e gratuito publica de antemão a chave pública de cada bloco futuro.
  - Revela a privada correspondente quando o bloco chega, **nunca antes** (no mínimo
    depois de algumas confirmações, por exemplo 6, para uma reorganização não bagunçar
    a ordem).
  - É o cofrebtc sem pedido nem pagamento.
- **Vazar não é problema:**
  - quem usa faz a própria derivação por cima da chave do farol;
  - o protocolo fica fechado entre as partes interessadas;
  - o farol só entrega o "relógio".
- **Cadeia de hashes (custo quase zero):**
  - a chave do bloco *h* é o hash da chave do bloco *h+1*: `k_h = H(k_{h+1})`;
  - a cadeia é gerada de trás para frente, a partir de **um único segredo** lá no fim
    (por exemplo 1 milhão de blocos, uns 19 anos);
  - todas as chaves públicas são publicadas de uma vez, no começo;
  - a cada bloco sai só um número de 32 bytes, e qualquer um confere que `H(k_h)` bate
    com a chave revelada antes;
  - revelar a chave de hoje entrega todas as do passado e nenhuma do futuro;
  - não há banco de dados nem cobrança.
- **O único risco de verdade: o farol sumir e parar de revelar.**
  - Defesa: o segredo do fim da cadeia é dividido em partes (Shamir, por exemplo 2 de 3)
    entregues a pessoas ou lugares de confiança.
  - Se o servidor morrer, duas partes reconstroem o segredo e o farol continua de onde
    parou.
  - Quem guarda uma parte não aprende nada sozinho.
- **Onde publicar:** o relay Nostr próprio, quando estiver no ar, mais uma página simples.
- **Serve para:** urna, leilão selado, mensagem para o futuro e o "homem morto" (itens 1 a 3).

### Desenho preferido: API com caminho `m/bloco'/blocos'`

- **O caminho diz quando abre:** `m/980939'/15'` é a chave que abre 15 blocos depois do
  980939, ou seja, no 980954.
- **Pedir a pública:** a API calcula na hora a chave pública de qualquer caminho, sem
  precisar publicar lista antes.
- **Pedir o segredo:** a mesma API só entrega a privada depois que o bloco de abertura foi
  minerado, com as confirmações combinadas.
- **Derivação endurecida (o `'`) é obrigatória:**
  - No BIP32 normal, quem tem a xpub deriva sozinho as públicas filhas, mas basta **uma**
    privada filha revelada para calcular a privada mestra, por subtração.
  - No farol, a primeira revelação entregaria todas as chaves futuras de uma vez e
    acabaria com o relógio.
  - Endurecida, revelar uma chave não entrega a mestra nem as outras.
- **Continua sendo chave do Bitcoin** (secp256k1): serve para `combinar` e para DLC.
- **Um segredo só:** tudo sai de uma semente, guardada dividida com Shamir, como acima.
  A cadeia de hashes fica como alternativa mais simples, de uma chave por bloco de abertura.
- **Resposta assinada:**
  - a API assina cada resposta, por exemplo "a pública de m/980939'/15' é X e abre no
    980954", como o recibo do cofrebtc;
  - o usuário fica com prova da promessa;
  - se o farol der públicas diferentes a pessoas diferentes para o mesmo caminho, fica
    provado.
- **Calcular sozinho, sem a API:**
  - com chave do Bitcoin não dá com segurança;
  - só com criptografia baseada em identidade, como o drand/tlock: uma pública mestra e
    qualquer um deriva a pública de qualquer nome (`980939/15`), sem que revelar um nome
    entregue os outros;
  - usa outra curva (BLS12-381), então serve só para selar mensagens, não como chave do
    Bitcoin nem para DLC;
  - fica como extra, se algum uso precisar selar sem consultar a API.

## Outras anotações

- **OpenTimestamps:** ancorar os arquivos de publicação de graça, como segunda prova ao lado
  da fila (hoje cada âncora é uma transação paga).
- **Sinal de vida:**
  - o serviço gasta um elo da fila periodicamente, mesmo sem publicação;
  - o vigia passa a notar quando o sinal falta.
- **Na L1, travar dinheiro no tempo já é nativo** (timelock "só depois do bloco N"). Nela, o
  valor do cofre é revelar **dados e segredos** numa data, não travar pagamentos.
- **Para o superbtc:**
  - os vigias atestam o resultado como um oráculo, o que permite apostas diretas entre
    duas pessoas (DLC);
  - pagar os prêmios com mais privacidade (Silent Payments, PayJoin).
