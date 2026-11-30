"""
Radar Bahia
===========
Robô que faz a "ronda" de pautas e manda um resumo no Telegram.

Fontes (versão 1):
  - O Globo e Folha de S.Paulo: notícias que citam a Bahia
  - Diário Oficial do Município de Salvador: atos do dia que parecem pauta

Como funciona, em resumo:
  1. Baixa as notícias e os atos do diário.
  2. Filtra usando as listas de palavras dos arquivos .txt desta pasta.
  3. Ignora o que já foi enviado antes (guardado em vistos.json).
  4. Manda o resultado para o Telegram.

Para mudar O QUE o robô procura, você não precisa mexer neste arquivo:
basta editar os arquivos .txt (uma palavra ou expressão por linha).
"""

import gzip
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

PASTA = Path(__file__).parent
ARQUIVO_VISTOS = PASTA / "vistos.json"
FUSO_BAHIA = timezone(timedelta(hours=-3))
NAVEGADOR = "Mozilla/5.0 (RadarBahia; uso jornalistico)"

FEEDS_JORNAIS = {
    "O Globo": ["https://oglobo.globo.com/rss/oglobo"],
    "Folha": [
        "https://feeds.folha.uol.com.br/emcimadahora/rss091.xml",
        "https://feeds.folha.uol.com.br/poder/rss091.xml",
        "https://feeds.folha.uol.com.br/mercado/rss091.xml",
        "https://feeds.folha.uol.com.br/cotidiano/rss091.xml",
    ],
}

DIARIO_SALVADOR = "https://dom.salvador.ba.gov.br"

# Atos do diário com valor a partir deste (em reais) sempre vão para "Para olhar",
# mesmo sem nenhuma palavra de alerta.
VALOR_ALTO = 1_000_000


# ---------------------------------------------------------------------------
# Ferramentas básicas
# ---------------------------------------------------------------------------

def baixar(url, tentativas=4):
    """Baixa uma página e devolve o texto. Tenta de novo se falhar."""
    for tentativa in range(1, tentativas + 1):
        try:
            pedido = urllib.request.Request(
                url, headers={"User-Agent": NAVEGADOR, "Accept-Encoding": "identity"}
            )
            with urllib.request.urlopen(pedido, timeout=40) as resposta:
                bruto = resposta.read()
                codificacao = resposta.headers.get_content_charset()
            if bruto[:2] == b"\x1f\x8b":  # alguns sites mandam compactado mesmo sem pedir
                bruto = gzip.decompress(bruto)
            if not codificacao:
                achou = re.search(rb'encoding="([^"]+)"', bruto[:200])
                codificacao = achou.group(1).decode() if achou else "utf-8"
            return bruto.decode(codificacao, errors="replace")
        except Exception as erro:
            if tentativa == tentativas:
                raise
            print(f"  (falhou {url}: {erro}; tentando de novo)")
            time.sleep(10 * tentativa)


def normalizar(texto):
    """Minúsculas e sem acento, para 'Jerônimo' e 'jeronimo' serem iguais."""
    texto = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def limpar_html(texto):
    texto = re.sub(r"<[^>]+>", " ", texto or "")
    texto = html.unescape(texto)
    return re.sub(r"\s+", " ", texto).strip()


def ler_lista(nome_arquivo):
    """Lê um .txt com uma expressão por linha. Linhas com # são comentários."""
    caminho = PASTA / nome_arquivo
    if not caminho.exists():
        return []
    itens = []
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.split("#", 1)[0].strip()
        if linha:
            itens.append(linha)
    return itens


def achar_termos(texto, termos):
    """Devolve quais termos da lista aparecem no texto (palavra inteira)."""
    alvo = normalizar(texto)
    achados = []
    for termo in termos:
        padrao = r"(?<!\w)" + re.escape(normalizar(termo)) + r"(?!\w)"
        if re.search(padrao, alvo):
            achados.append(termo)
    return achados


def esc(texto):
    """Protege o texto para o formato do Telegram."""
    return html.escape(texto or "", quote=False)


# ---------------------------------------------------------------------------
# Memória: o que já foi enviado
# ---------------------------------------------------------------------------

def carregar_vistos():
    if ARQUIVO_VISTOS.exists():
        return json.loads(ARQUIVO_VISTOS.read_text(encoding="utf-8"))
    return {}


def salvar_vistos(vistos):
    # Esquece o que tem mais de 10 dias, para o arquivo não crescer para sempre.
    limite = (datetime.now(FUSO_BAHIA) - timedelta(days=10)).isoformat()
    vistos = {chave: quando for chave, quando in vistos.items() if quando >= limite}
    ARQUIVO_VISTOS.write_text(
        json.dumps(vistos, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Fonte 1: jornais (O Globo e Folha)
# ---------------------------------------------------------------------------

def ler_feed(url):
    """Lê um feed RSS e devolve a lista de notícias."""
    xml = baixar(url)
    noticias = []
    for bloco in re.findall(r"<item>(.*?)</item>", xml, re.S):
        def campo(nome):
            achou = re.search(rf"<{nome}[^>]*>(.*?)</{nome}>", bloco, re.S)
            if not achou:
                return ""
            valor = achou.group(1).replace("<![CDATA[", "").replace("]]>", "")
            return limpar_html(html.unescape(valor))

        link = campo("link")
        # A Folha usa um link de redirecionamento: fica só com o endereço real.
        if "*https://" in link:
            link = "https://" + link.split("*https://", 1)[1]
        titulo = campo("title")
        resumo = campo("atom:subtitle") or campo("description")
        if titulo and link:
            noticias.append({"titulo": titulo, "link": link, "resumo": resumo})
    return noticias


def ronda_jornais(vistos):
    termos_bahia = ler_lista("palavras_bahia.txt")
    termos_ignorar = ler_lista("palavras_ignorar.txt")
    encontradas = []
    links_nesta_rodada = set()

    for jornal, feeds in FEEDS_JORNAIS.items():
        for url in feeds:
            try:
                noticias = ler_feed(url)
            except Exception as erro:
                print(f"ERRO ao ler {jornal} ({url}): {erro}")
                continue
            print(f"{jornal}: {len(noticias)} notícias em {url}")
            for n in noticias:
                chave = "noticia:" + n["link"]
                if chave in vistos or n["link"] in links_nesta_rodada:
                    continue
                texto = n["titulo"] + " " + n["resumo"]
                motivos = achar_termos(texto, termos_bahia)
                if not motivos:
                    continue
                if achar_termos(texto, termos_ignorar):
                    continue
                links_nesta_rodada.add(n["link"])
                encontradas.append({**n, "jornal": jornal, "motivos": motivos, "chave": chave})
    return encontradas


# ---------------------------------------------------------------------------
# Fonte 2: Diário Oficial do Município de Salvador
# ---------------------------------------------------------------------------

def dados_da_pagina_salvador(url):
    """O site do diário guarda os dados da página num atributo data-page."""
    pagina = baixar(url)
    achou = re.search(r'data-page="([^"]+)"', pagina)
    if not achou:
        raise RuntimeError("formato do site do diário de Salvador mudou")
    return json.loads(html.unescape(achou.group(1)))["props"]


def maior_valor(texto):
    """Acha o maior valor em reais citado no texto (ex.: 'R$ 1.234.567,89')."""
    maior = 0.0
    for numero in re.findall(r"R\$\s*([\d.]+(?:,\d{1,2})?)", texto):
        try:
            maior = max(maior, float(numero.replace(".", "").replace(",", ".")))
        except ValueError:
            pass
    return maior


def formatar_reais(valor):
    if valor >= 1_000_000:
        return f"R$ {valor / 1_000_000:.1f} mi".replace(".", ",")
    if valor >= 1_000:
        return f"R$ {valor / 1_000:.0f} mil"
    return f"R$ {valor:.0f}"


def resumir_objeto(texto):
    """Em extratos de contrato, o trecho mais útil é o OBJETO."""
    achou = re.search(r"OBJETO\s*:?\s*(.{20,260})", texto, re.I)
    return achou.group(1) if achou else texto[:220]


def ronda_diario_salvador(vistos, data=None):
    data = data or datetime.now(FUSO_BAHIA).strftime("%Y-%m-%d")
    termos_alerta = ler_lista("palavras_diario.txt")

    capa = dados_da_pagina_salvador(f"{DIARIO_SALVADOR}/diario/dia?data={data}")
    if capa.get("date") != data:
        print(f"Diário de Salvador: ainda sem edição em {data}")
        return None

    # Junta todos os atos do dia: edição ordinária + edições extras, todas as páginas.
    atos = []
    for edicao in capa.get("edicoes_do_dia") or [{}]:
        filtros = {"data": data}
        if edicao.get("tipo_edicao"):
            filtros["tipo_edicao"] = edicao["tipo_edicao"]
            filtros["sequencia_edicao"] = edicao.get("sequencia_edicao", 1)
        pagina_num = 1
        while True:
            filtros["page"] = pagina_num
            url = f"{DIARIO_SALVADOR}/diario/dia?" + urllib.parse.urlencode(filtros)
            lista = dados_da_pagina_salvador(url)["publicacoes"]
            atos.extend(lista["data"])
            if pagina_num >= lista.get("last_page", 1):
                break
            pagina_num += 1

    novos = [a for a in atos if f"salvador:{a['id']}" not in vistos]
    print(f"Diário de Salvador: {len(atos)} atos hoje, {len(novos)} novos")

    def abrir_ato(ato):
        try:
            detalhe = dados_da_pagina_salvador(f"{DIARIO_SALVADOR}/diario/{ato['id']}")
            return detalhe["publication"].get("conteudo_bruto") or ""
        except Exception as erro:
            print(f"  não consegui abrir o ato {ato['id']}: {erro}")
            return ""

    # Abre 2 atos ao mesmo tempo: mais que isso o site da prefeitura reclama.
    with ThreadPoolExecutor(max_workers=2) as equipe:
        conteudos = list(equipe.map(abrir_ato, novos))

    destaques, outros = [], []
    for ato, conteudo in zip(novos, conteudos):
        ementa = re.search(r'class="ato-ementa"[^>]*>(.*?)</p>', conteudo, re.S)
        ementa = limpar_html(ementa.group(1)) if ementa else ""
        texto = limpar_html(conteudo)
        motivos = achar_termos(ato["titulo"] + " " + texto, termos_alerta)
        valor = maior_valor(texto)
        if valor >= VALOR_ALTO:
            motivos.append("valor alto")
        item = {
            "chave": f"salvador:{ato['id']}",
            "titulo": ato["titulo"],
            "numero": ato.get("numero") or "",
            "orgao": ato.get("secretaria_exibicao") or ato.get("orgao") or "",
            "ementa": ementa or resumir_objeto(texto),
            "valor": valor,
            "link": f"{DIARIO_SALVADOR}/diario/{ato['id']}",
            "motivos": motivos,
        }
        (destaques if motivos else outros).append(item)

    # Os de maior valor primeiro.
    destaques.sort(key=lambda a: a["valor"], reverse=True)

    return {
        "data": data,
        "numero_edicao": capa.get("numero_edicao"),
        "resumo_oficial": capa.get("resumo") or "",
        "pdf": f"{DIARIO_SALVADOR}/diario/dia/pdf?data={data}",
        "destaques": destaques,
        "outros": outros,
        "primeira_vez_hoje": not any(k.startswith(f"salvador-edicao:{data}") for k in vistos),
    }


# ---------------------------------------------------------------------------
# Montar e enviar a mensagem
# ---------------------------------------------------------------------------

def montar_mensagens(noticias, diario):
    agora = datetime.now(FUSO_BAHIA).strftime("%d/%m %H:%M")
    blocos = [f"📡 <b>Radar Bahia</b> · {agora}"]

    if noticias:
        blocos.append(f"\n📰 <b>Jornais nacionais</b> ({len(noticias)} novas)")
        for n in noticias:
            blocos.append(
                f"\n• <b>{esc(n['jornal'])}</b>: <a href=\"{esc(n['link'])}\">{esc(n['titulo'])}</a>"
                f"\n  <i>{esc(', '.join(n['motivos'][:4]))}</i>"
            )

    if diario and (diario["destaques"] or diario["outros"]):
        blocos.append(
            f"\n\n🏛️ <b>Diário Oficial de Salvador</b> · edição {diario['numero_edicao']}"
            f" · <a href=\"{diario['pdf']}\">PDF</a>"
        )
        if diario["primeira_vez_hoje"] and diario["resumo_oficial"]:
            blocos.append(f"\n<i>Resumo da prefeitura:</i> {esc(diario['resumo_oficial'])}")
        if diario["destaques"]:
            blocos.append(f"\n<b>Para olhar</b> ({len(diario['destaques'])}):")
            for a in diario["destaques"]:
                cabecalho = a["titulo"]
                if a["numero"] and a["numero"] not in cabecalho:
                    cabecalho += " " + a["numero"]
                valor = f" 💰 <b>{formatar_reais(a['valor'])}</b>" if a["valor"] else ""
                blocos.append(
                    f"\n• <a href=\"{a['link']}\">{esc(cabecalho[:120])}</a>{valor}"
                    f"\n  <i>{esc(a['orgao'])}</i>"
                    f"\n  {esc(a['ementa'][:280])}"
                )
        if diario["outros"]:
            blocos.append(f"\n+ {len(diario['outros'])} atos de rotina sem palavras de alerta.")

    if len(blocos) == 1:
        return []

    # O Telegram aceita até 4096 caracteres por mensagem: divide se precisar.
    mensagens, atual = [], ""
    for bloco in blocos:
        if len(atual) + len(bloco) > 3900:
            mensagens.append(atual)
            atual = ""
        atual += bloco
    mensagens.append(atual)
    return mensagens


def enviar_telegram(mensagens):
    # strip() tira espaços e quebras de linha coladas sem querer.
    token = (os.environ.get("TELEGRAM_TOKEN") or "").strip().strip('"').strip("'")
    chat_id = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if token.lower().startswith("bot") and ":" in token:
        token = token[3:]
    # O iPad/iPhone troca "--" por "—" (travessão) e "-" por "–". Desfaz isso.
    token = token.replace("\u2014", "--").replace("\u2013", "-").replace(" ", "")
    if not token.isascii():
        sys.exit("\nERRO NO TELEGRAM: o TELEGRAM_TOKEN tem caracteres estranhos (acento ou símbolo). "
                 "Copie de novo do @BotFather pelo computador.\n")
    if not token or not chat_id:
        print("\n--- TELEGRAM NÃO CONFIGURADO: mostrando aqui o que seria enviado ---\n")
        for m in mensagens:
            print(m)
            print("\n" + "-" * 60)
        return
    for m in mensagens:
        dados = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": m,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }).encode()
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            urllib.request.urlopen(url, data=dados, timeout=30).close()
        except urllib.error.HTTPError as erro:
            explicacao = {
                401: "o TELEGRAM_TOKEN está errado (confira se colou o token inteiro)",
                404: "o TELEGRAM_TOKEN está errado (confira se colou o token inteiro)",
                400: "o TELEGRAM_CHAT_ID está errado, ou você ainda não mandou um 'oi' para o robô",
                403: "o robô foi bloqueado no Telegram; abra a conversa com ele e mande 'oi'",
            }.get(erro.code, erro.read().decode(errors="replace"))
            sys.exit(f"\nERRO NO TELEGRAM: {explicacao}\n")
        time.sleep(1)
    print(f"Enviadas {len(mensagens)} mensagens para o Telegram.")


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------

def main():
    vistos = carregar_vistos()
    agora = datetime.now(FUSO_BAHIA).isoformat()

    noticias = ronda_jornais(vistos)

    diario = None
    try:
        diario = ronda_diario_salvador(vistos)
    except Exception as erro:
        print(f"ERRO no diário de Salvador: {erro}")

    mensagens = montar_mensagens(noticias, diario)
    if mensagens:
        enviar_telegram(mensagens)
    else:
        print("Nada novo nesta ronda.")

    # Só marca como visto depois de enviar com sucesso.
    for n in noticias:
        vistos[n["chave"]] = agora
    if diario:
        for a in diario["destaques"] + diario["outros"]:
            vistos[a["chave"]] = agora
        vistos[f"salvador-edicao:{diario['data']}"] = agora
    salvar_vistos(vistos)


if __name__ == "__main__":
    sys.exit(main())
