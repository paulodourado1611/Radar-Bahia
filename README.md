# 📡 Radar Bahia

Robô que faz a ronda de pautas e manda um resumo no Telegram, **de hora em hora,
das 14h às 20h, de segunda a sexta** (horário da Bahia).

- **14h, Abertura do dia:** tudo o que saiu desde a ronda das 20h da véspera
  (na **segunda**, desde a ronda das 20h de **sexta**: cobre o fim de semana),
  com as **🎯 prioridades** no topo, mais o Diário Oficial do dia.
- **15h às 20h:** só o que saiu desde a ronda anterior.
- Nunca repete o que já foi enviado nem o que o **Bahia Notícias** já deu.

As prioridades levam em conta: exclusivas do Política Livre (⭐), nomes de
`nomes_relevantes.txt`, assunto político e Salvador.

## O que ele vigia

| Fonte | O que entra |
|---|---|
| **Diário Oficial de Salvador** | Atos com valor-notícia (veja abaixo), os de maior peso primeiro |
| **Política Livre** | Tudo (⭐ = exclusivas do site). Seções Brasil/Mundo só se citarem a Bahia |
| **A Tarde** e **Correio** | Política e Salvador sempre; Bahia e municípios só se o assunto for político. Economia fica de fora |
| **O Globo** e **Folha** | Só o que cita a Bahia, cidades ou políticos baianos |
| 🚨 **Releases oficiais** | **PF** (só unidade da Bahia), **PRF-BA**, **MPF-BA** e **Governo da Bahia** (só Salvador e Região Metropolitana: `palavras_salvador_rms.txt` e `bairros_ambiguos.txt`) |

Regras para as notícias:
- **Só notícia nova:** publicada desde a ronda anterior. O diário continua com a edição do dia.
- **Nada que o Bahia Notícias já deu:** o robô compara cada notícia com as matérias do BN
  dos últimos 5 dias e esconde as do mesmo assunto (aparece só a contagem 🔁 no fim).
- Esporte é cortado de todas as fontes.
- O mesmo assunto em duas fontes (ex.: release do Governo e matéria do A Tarde) só chega uma vez.

## Como o diário é filtrado (valor-notícia)

Cada ato ganha etiquetas e uma nota. Só aparecem os que têm alguma etiqueta:

| Etiqueta | Quando aparece | Lista que você pode editar |
|---|---|---|
| 💰 / 💰💰 | Valor a partir de R$ 1 milhão / R$ 10 milhões | (no começo do `radar.py`) |
| 👤 | Cita um nome relevante (político, empresa, grupo) | `nomes_relevantes.txt` |
| ⚠️ | Sinal de algo estranho: emergencial, reconhecimento de dívida, multa, rescisão, Ministério Público... e contratação **sem licitação acima de R$ 100 mil** | `sinais_de_alerta.txt` |
| 🎯 | Nomeação ou exoneração de cargo alto (secretário, presidente, diretor-presidente...) | (automático) |
| 🔥 | Tema quente: Carnaval, metrô, encosta, tarifa... | `temas_quentes.txt` |

Remanejamentos de orçamento ("Decretos Financeiros") são tratados como rotina,
a não ser que citem um nome relevante.

## Como ajustar (sem programar)

Abra o arquivo aqui no GitHub e clique no lápis ✏️. Uma expressão por linha;
maiúsculas e acentos não importam. Depois clique em **Commit changes**.

- `palavras_bahia.txt`: o que faz uma notícia nacional entrar
- `palavras_ignorar.txt`: o que faz uma notícia ser descartada (esporte)
- `palavras_consumo.txt`: também descarta (Black Friday, BPC, loterias...)
- `palavras_politica.txt`: o que faz uma notícia de "Bahia"/"Municípios" contar como política
- `palavras_salvador_rms.txt`: cidades da RMS e bairros de Salvador (releases do Governo)
- `bairros_ambiguos.txt`: bairros com nome de palavra comum ("Liberdade", "Barra"...).
  Só contam com maiúscula e depois de "na", "no", "da", "do": "obras **na Liberdade**" conta,
  "liberdade de imprensa" não
- `nomes_relevantes.txt`, `sinais_de_alerta.txt`, `temas_quentes.txt`: filtros do diário

## Rodar agora, fora do horário

(Se rodar fora do horário, a ronda seguinte considera esta como a anterior.)

Aba **Actions** → **Radar Bahia** → botão **Run workflow**.

## Configuração (uma vez só)

Em **Settings → Secrets and variables → Actions**: `TELEGRAM_TOKEN` e `TELEGRAM_CHAT_ID`.

## Próximas fontes

Estes sites só respondem para acessos de dentro do Brasil (o GitHub roda nos EUA).
Precisam de um computador ou servidor no Brasil:

- [ ] MP-BA
- [ ] Prefeitura de Salvador (comunicacao.salvador.ba.gov.br)
- [ ] Diário Oficial do Estado
- [ ] TCM-BA e TCE-BA
- [ ] Bnews
- [ ] Diário Oficial da União filtrado por Bahia
- [ ] IA para dizer "por que é pauta" em cada destaque
