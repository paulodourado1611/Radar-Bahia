# 📡 Radar Bahia

Robô que faz a ronda de pautas e manda um resumo no Telegram, 5 vezes por dia
(7h, 10h, 13h, 16h e 19h, horário da Bahia).

## O que ele vigia

| Fonte | O que entra no alerta |
|---|---|
| **O Globo** e **Folha** | Notícias que citam a Bahia, cidades baianas ou políticos baianos (sem futebol) |
| **Diário Oficial de Salvador** | Nomeações e exonerações, dispensas e inexigibilidades de licitação, valores a partir de R$ 1 milhão e temas quentes (Carnaval, metrô...) |

Cada coisa só é enviada **uma vez**: o robô anota o que já mandou no `vistos.json`.

## Como ajustar (sem programar)

Edite os arquivos de texto direto no site do GitHub (abra o arquivo e clique no lápis ✏️):

- `palavras_bahia.txt`: o que faz uma notícia de jornal entrar
- `palavras_ignorar.txt`: o que faz uma notícia ser descartada (ex.: futebol)
- `palavras_diario.txt`: o que faz um ato do diário virar destaque

Uma expressão por linha. Maiúsculas e acentos não importam.

## Rodar agora, fora do horário

Aba **Actions** → **Radar Bahia** → botão **Run workflow**.

## Configuração (uma vez só)

Em **Settings → Secrets and variables → Actions → New repository secret**, crie:

- `TELEGRAM_TOKEN`: o token que o @BotFather te deu
- `TELEGRAM_CHAT_ID`: o seu número de identificação no Telegram (pegue com o @userinfobot)

## Próximas fontes

- [ ] Diário Oficial do Estado (dool.egba.ba.gov.br)
- [ ] TCM-BA e TCE-BA
- [ ] Sites baianos (A Tarde, Bnews, Correio, Política Livre)
- [ ] Diário Oficial da União filtrado por Bahia
