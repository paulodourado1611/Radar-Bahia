"""
Radar Bahia
===========
Robô que faz a "ronda" de pautas e manda um resumo no Telegram.

Fontes:
  - Diário Oficial do Município de Salvador: atos com valor-notícia
  - Sites baianos: Política Livre, A Tarde e Correio (política, Bahia, economia)
  - Jornais nacionais: O Globo e Folha (só o que cita a Bahia)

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
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

PASTA = Path(__file__).parent
ARQUIVO_VISTOS = PASTA / "vistos.json"
FUSO_BAHIA = timezone(timedelta(hours=-3))
NAVEGADOR = "Mozilla/5.0 (RadarBahia; uso jornalistico)"

# Jornais nacionais: só entra notícia que cite a Bahia (palavras_bahia.txt).
FEEDS_NACIONAIS = {
    "O Globo": ["https://oglobo.globo.com/rss/oglobo"],
    "Folha": [
        "https://feeds.folha.uol.com.br/emcimadahora/rss091.xml",
        "https://feeds.folha.uol.com.br/poder/rss091.xml",
        "https://feeds.folha.uol.com.br/mercado/rss091.xml",
        "https://feeds.folha.uol.com.br/cotidiano/rss091.xml",
    ],
}

# Sites baianos: o que entra depende da seção (o pedaço do endereço da matéria).
FEEDS_BAIANOS = {
    "A Tarde": ["https://atarde.com.br/rss"],
    "Correio": [
        "https://www.correio24horas.com.br/rss/politica",
        "https://www.correio24horas.com.br/rss",
    ],
}
SECOES_SEMPRE = {"politica", "salvador"}                 # entra tudo
SECOES_SE_POLITICA = {"bahia", "municipios", "minha-bahia"}  # só se o assunto for político
# Qualquer outra seção (economia, empregos, entretenimento...) fica de fora.

POLITICA_LIVRE = "https://www.politicalivre.com.br"

# Órgãos oficiais (releases). MP-BA, Prefeitura de Salvador e Diário do Estado
# ficaram de fora: esses sites só respondem para acessos de dentro do Brasil.
PF_RSS = ("https://www.gov.br/pf/pt-br/search_rss?sort_on=effective&sort_order=reverse"
          "&portal_type=collective.nitf.content")
PRF_BAHIA_API = ("https://www.gov.br/prf/++api++/pt-br/noticias/estaduais/bahia/@search"
                 "?portal_type=News%20Item&sort_on=effective&sort_order=descending&b_size=20"
                 "&metadata_fields=effective&metadata_fields=description")
MPF_BAHIA_API = ("https://www.mpf.mp.br/++api++/@search?path.query=/o-mpf/unidades/pr-ba"
                 "&portal_type=News&sort_on=effective&sort_order=reverse&b_size=20"
                 "&metadata_fields=effective&metadata_fields=description")
GOVERNO_BAHIA = "https://www.ba.gov.br/comunicacao/noticias"

# O gov.br às vezes recusa acessos vindos do GitHub. Nesse caso, PF e PRF
# são buscadas pelo Google Notícias, que indexa os releases deles.
GOOGLE_NOTICIAS = "https://news.google.com/rss/search?hl=pt-BR&gl=BR&ceid=BR:pt-419&q="
BUSCA_PF = 'site:gov.br/pf "/BA" OR Bahia when:2d'
BUSCA_PRF = "site:gov.br/prf bahia when:2d"

# Rondas: cada uma traz o que foi publicado desde a ronda anterior.
# Se a anterior foi há mais de HORAS_ABERTURA (ex.: a das 14h, depois da noite),
# a ronda vira "Abertura do dia", com as prioridades no topo.
HORAS_ABERTURA = 6
JANELA_MAXIMA_HORAS = 80   # nunca olha mais para trás (80h cobre sexta 20h -> segunda 14h)
DIAS_MEMORIA_BN = 5        # guarda os títulos do BN para comparar depois do fim de semana
MARGEM_MINUTOS = 30        # folga para matérias que entram atrasadas no feed
PRIORIDADES = 8            # quantas notícias destacar na abertura

# Bahia Notícias: o que já saiu lá não é enviado. O sitemap traz as últimas 48 horas.
BAHIA_NOTICIAS_RSS = "https://www.bahianoticias.com.br/rss.xml"
BAHIA_NOTICIAS_SITEMAP = "https://www.bahianoticias.com.br/api/v1/news-sitemap.php"

# Endereços que denunciam matéria de esporte, em qualquer site.
URL_ESPORTE = re.compile(r"/(esportes?|futebol|ecbahia|ecvitoria|ba-vi|copa)(/|-)|//ge\.globo", re.I)

DIARIO_SALVADOR = "https://dom.salvador.ba.gov.br"

# Valores (em reais) que dão "peso de notícia" a um ato do diário.
VALOR_ALTO = 1_000_000          # 💰 a partir daqui, sempre aparece
VALOR_MUITO_ALTO = 10_000_000   # 💰💰 vai para o topo
VALOR_SEM_LICITACAO = 100_000   # dispensa/inexigibilidade a partir daqui vira ⚠️

# Quantos atos do diário mostrar por ronda (os de maior peso primeiro).
MAXIMO_ATOS = 15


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
    texto = unicodedata.normalize("NFD", (texto or "").lower())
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


def chave_titulo(titulo):
    """Identifica a mesma notícia publicada em dois sites (ex.: Folha e Política Livre)."""
    return "titulo:" + re.sub(r"[^a-z0-9]", "", normalizar(titulo))[:70]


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
# Notícias: leitura das fontes
# ---------------------------------------------------------------------------

def ler_feed(url, tentativas=4):
    """Lê um feed RSS e devolve a lista de notícias."""
    xml = baixar(url, tentativas)
    noticias = []
    for bloco in re.findall(r"<item\b[^>]*>(.*?)</item>", xml, re.S):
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
            noticias.append({"titulo": titulo, "link": link, "resumo": resumo,
                             "autor": campo("dc:creator"),
                             "quando": ler_data(campo("pubDate") or campo("dc:date"))})
    return noticias


def ler_data(texto):
    """Converte a data do feed. Devolve None se não houver data ou se ela for absurda."""
    texto = (texto or "").strip()
    gov = re.match(r"(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2})", texto)  # gov.br: 2026/11/30 17:37:00 GMT-3
    try:
        if gov:
            quando = datetime(*map(int, gov.groups()), tzinfo=FUSO_BAHIA)
        else:
            quando = parsedate_to_datetime(texto)
    except (TypeError, ValueError, IndexError):
        return None
    if quando.tzinfo is None:
        quando = quando.replace(tzinfo=FUSO_BAHIA)
    agora = datetime.now(FUSO_BAHIA)
    # O Correio, por exemplo, põe 2023 em todas as matérias: data inútil.
    if not (agora - timedelta(days=30) <= quando <= agora + timedelta(hours=2)):
        return None
    return quando


def data_na_pagina(link):
    """Abre a matéria e procura a data de publicação (usado no Correio)."""
    try:
        pagina = baixar(link, tentativas=2)
    except Exception:
        return None
    achou = re.search(r'"datePublished"\s*:\s*"([^"]+)"', pagina) or re.search(
        r'article:published_time"\s+content="([^"]+)"', pagina)
    if not achou:
        # Formato brasileiro, ex.: "30/11/2026 às 18:38" (site do Governo da Bahia).
        br = re.search(r"(\d{2})/(\d{2})/(\d{4})\s*(?:às|-)?\s*(\d{1,2})[:h](\d{2})", pagina)
        if not br:
            return None
        dia, mes, ano, hora, minuto = map(int, br.groups())
        return datetime(ano, mes, dia, hora, minuto, tzinfo=FUSO_BAHIA)
    try:
        quando = datetime.fromisoformat(achou.group(1).replace("Z", "+00:00"))
    except ValueError:
        return None
    return quando if quando.tzinfo else quando.replace(tzinfo=FUSO_BAHIA)


def ler_politica_livre():
    """O Política Livre não tem RSS: os dados vêm embutidos na página inicial."""
    pagina = baixar(POLITICA_LIVRE + "/")
    achou = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', pagina, re.S)
    if not achou:
        raise RuntimeError("formato do site do Política Livre mudou")
    dados = json.loads(achou.group(1))["props"]["pageProps"]

    noticias, ids = [], set()
    for secao in ["destaqueFixo", "destaquePrincipal", "destaqueSecundario",
                  "destaqueLateral", "exclusivas", "radarPoder", "ultimas", "entrevistas"]:
        lista = dados.get(secao) or []
        if isinstance(lista, dict):
            lista = [lista]
        for item in lista:
            if not isinstance(item, dict) or not item.get("titulo") or not item.get("slug"):
                continue
            if item.get("id") in ids:
                continue
            ids.add(item.get("id"))
            quando = item.get("data_hora_publicacao") or item.get("data_hora_cadastro") or ""
            if not re.match(r"\d{4}-\d{2}", quando):
                continue
            categoria = item.get("categoria_principal") or {}
            categoria = categoria.get("titulo", "") if isinstance(categoria, dict) else str(categoria)
            exclusiva = secao == "exclusivas" or "exclusiv" in normalizar(categoria)
            noticias.append({
                "titulo": limpar_html(item["titulo"]),
                "link": f"{POLITICA_LIVRE}/{quando[:4]}/{quando[5:7]}/{item['slug']}",
                "resumo": limpar_html(item.get("chamada") or item.get("texto") or "")[:400],
                "categoria": categoria,
                "exclusiva": exclusiva,
                # O Política Livre informa a publicação no horário da Bahia.
                "quando": datetime.fromisoformat(quando[:19]).replace(tzinfo=FUSO_BAHIA),
            })
    return noticias


def ler_api_plone(url):
    """PRF e MPF usam o sistema Plone, que tem uma busca que devolve JSON."""
    pedido = urllib.request.Request(url, headers={"User-Agent": NAVEGADOR, "Accept": "application/json"})
    with urllib.request.urlopen(pedido, timeout=40) as resposta:
        dados = json.loads(resposta.read().decode("utf-8"))
    noticias = []
    for item in dados.get("items", []):
        try:
            quando = datetime.fromisoformat(item["effective"].replace("Z", "+00:00"))
        except (KeyError, ValueError, AttributeError):
            quando = None
        noticias.append({
            "titulo": limpar_html(item.get("title", "")),
            "link": item["@id"],
            "resumo": limpar_html(item.get("description") or ""),
            "quando": quando,
        })
    return noticias


def ler_governo_bahia():
    """O site do Governo não tem feed: lê a lista de notícias (a data vem da matéria)."""
    pagina = baixar(GOVERNO_BAHIA)
    noticias, links = [], set()
    padrao = r'<a href="(?:https?://www\.ba\.gov\.br)?(/comunicacao/noticias/\d{4}-\d{2}/\d+/[^"]+)"[^>]*>\s*<h3>(.*?)</h3>'
    for caminho, titulo in re.findall(padrao, pagina, re.S):
        link = "https://www.ba.gov.br" + caminho
        if link not in links:
            links.add(link)
            noticias.append({"titulo": limpar_html(titulo), "link": link, "resumo": "", "quando": None})
    return noticias


def ler_google_noticias(busca):
    """Plano B para PF e PRF. Tira o nome do site do fim do título."""
    noticias = ler_feed(GOOGLE_NOTICIAS + urllib.parse.quote(busca))
    for n in noticias:
        n["titulo"] = re.split(r"\s+[—-]\s+(?:Polícia Federal|Polícia Rodoviária Federal|GOV\.BR|Gov)",
                               n["titulo"])[0].strip()
        n["resumo"] = ""
    return noticias


def ler_pf(termos_bahia):
    try:
        pf = ler_feed(PF_RSS, tentativas=1)
    except Exception as erro:
        print(f"  PF direto falhou ({erro}); usando Google Notícias")
        return ler_google_noticias(BUSCA_PF)
    # A PF publica o Brasil todo: fica com o que é da unidade da Bahia ou cita a Bahia.
    return [n for n in pf if "/BA" in n.get("autor", "").upper()
            or achar_termos(n["titulo"] + " " + n["resumo"], termos_bahia + ["/BA", "(BA)"])]


def ler_prf():
    try:
        return ler_api_plone(PRF_BAHIA_API)
    except Exception as erro:
        print(f"  PRF direto falhou ({erro}); usando Google Notícias")
        return ler_google_noticias(BUSCA_PRF)


def cita_bairro_ambiguo(titulo, bairros):
    """Bairros com nome de palavra comum ("Liberdade", "Barra", "Comércio"...) só contam
    quando aparecem como nome próprio: com maiúscula no meio do título e depois de
    "na", "no", "da", "do", "bairro da"... Ex.: "obras na Liberdade" conta;
    "liberdade de imprensa" não conta."""
    for bairro in bairros:
        nome, *excecoes = [parte.strip() for parte in bairro.split("|")]
        padrao = (r"(?:\b(?:na|no|da|do|nas|nos|pela|pelo|à|ao|bairro d[aoe]s?)\s+)"
                  + re.escape(nome) + r"\b")
        for achou in re.finditer(padrao, titulo):  # sem ignorar maiúsculas, de propósito
            vizinhanca = titulo[max(0, achou.start() - 25):achou.end() + 25]
            if any(excecao in vizinhanca for excecao in excecoes if excecao):
                continue
            return True
    return False


def ler_governo_salvador_rms():
    """O Governo publica muito: fica só com o que cita Salvador ou a Região Metropolitana."""
    termos_rms = ler_lista("palavras_salvador_rms.txt")
    ambiguos = ler_lista("bairros_ambiguos.txt")
    return [n for n in ler_governo_bahia()
            if achar_termos(n["titulo"], termos_rms) or cita_bairro_ambiguo(n["titulo"], ambiguos)]


def ronda_orgaos(termos_bahia):
    """Releases de PF (só Bahia), PRF-BA, MPF-BA e Governo da Bahia."""
    fontes = []
    for nome, leitor in [("PF", lambda: ler_pf(termos_bahia)),
                         ("PRF", ler_prf),
                         ("MPF", lambda: ler_api_plone(MPF_BAHIA_API)),
                         ("Governo da Bahia", ler_governo_salvador_rms)]:
        try:
            fontes.append((nome, leitor()))
        except Exception as erro:
            print(f"ERRO ao ler {nome}: {erro}")
    for nome, lista in fontes:
        print(f"{nome}: {len(lista)} releases")
    return fontes


def eh_esporte(noticia, termos_esporte):
    if URL_ESPORTE.search(noticia["link"]):
        return True
    if normalizar(noticia.get("categoria", "")) in {"esporte", "esportes", "futebol"}:
        return True
    return bool(achar_termos(noticia["titulo"] + " " + noticia["resumo"], termos_esporte))


def secao_do_link(link):
    caminho = urllib.parse.urlparse(link).path.strip("/").split("/")
    return caminho[0] if caminho else ""


# --- Comparação com o Bahia Notícias ---------------------------------------

PALAVRAS_VAZIAS = set("""para sobre apos diz dizem com pela pelo pelos pelas como mais contra entre
deve devem sera serao este esta esse essa isso ainda desde quando onde sem nesta neste nessa nesse
segunda terca quarta quinta sexta sabado domingo hoje ontem amanha governo bahia baiano baiana
salvador anos anuncia afirma defende critica pede quer vai podem pode tem teve fazer feito ser ate
seus suas dele dela eles elas todo toda todos todas veja video""".split())


def palavras_chave(texto):
    """Palavras que identificam o assunto (sem acento, cortadas em 6 letras)."""
    chaves = set()
    for palavra in re.findall(r"[a-z0-9]+", normalizar(texto)):
        if palavra in PALAVRAS_VAZIAS:
            continue
        if palavra.isdigit():
            if len(palavra) >= 2:
                chaves.add(palavra)
        elif len(palavra) >= 4:
            chaves.add(palavra[:6])  # "privatizar" e "privatização" viram "privat"
    return chaves


def parecido(a, b):
    """Quantas palavras-chave em comum e que fração do menor texto elas representam."""
    A, B = palavras_chave(a), palavras_chave(b)
    if not A or not B:
        return 0, 0.0
    comuns = len(A & B)
    return comuns, comuns / min(len(A), len(B))


def mesmo_assunto(noticia, materia_bn):
    """Regra calibrada com exemplos reais: título muito parecido, ou título + linha fina."""
    t_comuns, t_fracao = parecido(noticia["titulo"], materia_bn["titulo"])
    d_comuns, d_fracao = parecido(
        noticia["titulo"] + " " + noticia["resumo"][:200],
        materia_bn["titulo"] + " " + materia_bn["resumo"][:200],
    )
    return ((t_comuns >= 5 and t_fracao >= 0.7)
            or (t_comuns >= 3 and t_fracao >= 0.5 and d_fracao >= 0.35)
            or (d_comuns >= 8 and d_fracao >= 0.5))


def materias_do_bn(vistos):
    """Matérias do BN: sitemap (48 horas) + RSS (com linha fina) + as guardadas nas
    rondas anteriores (para a segunda-feira enxergar o que o BN deu na sexta)."""
    materias = {}
    agora = datetime.now(FUSO_BAHIA)
    limite = (agora - timedelta(days=DIAS_MEMORIA_BN)).isoformat()
    for chave, quando in vistos.items():
        if chave.startswith("bn:") and quando >= limite:
            titulo, _, resumo = chave[3:].partition("||")
            materias[titulo] = {"titulo": titulo, "resumo": resumo}
    try:
        xml = baixar(BAHIA_NOTICIAS_SITEMAP)
        for titulo in re.findall(r"<news:title>(.*?)</news:title>", xml, re.S):
            titulo = limpar_html(titulo.replace("<![CDATA[", "").replace("]]>", ""))
            materias[titulo] = {"titulo": titulo, "resumo": ""}
    except Exception as erro:
        print(f"ERRO ao ler o sitemap do Bahia Notícias: {erro}")
    try:
        for m in ler_feed(BAHIA_NOTICIAS_RSS):
            materias[m["titulo"]] = m
    except Exception as erro:
        print(f"ERRO ao ler o RSS do Bahia Notícias: {erro}")
    print(f"Bahia Notícias: {len(materias)} matérias para comparar")
    for m in materias.values():  # guarda para as próximas rondas
        chave = "bn:" + m["titulo"] + "||" + m["resumo"][:150]
        vistos.setdefault(chave, agora.isoformat())
    return list(materias.values())


def nota_da_noticia(noticia, nomes, termos_politica):
    """Prioridade para a ronda: exclusiva, nomes de peso, política, Salvador."""
    texto = noticia["titulo"] + " " + noticia["resumo"]
    nota = 0
    if noticia.get("exclusiva"):
        nota += 3
    nota += 3 * min(len(achar_termos(texto, nomes)), 2)
    if achar_termos(texto, termos_politica):
        nota += 1
    if achar_termos(texto, ["Salvador", "Câmara de Salvador", "Bruno Reis"]):
        nota += 1
    if noticia["grupo"] == "baianos":
        nota += 1
    if noticia["grupo"] == "oficiais":
        nota += 2
    return nota


def ronda_noticias(vistos, desde):
    """Devolve {"baianos": [...], "nacionais": [...]} só com notícias novas."""
    termos_bahia = ler_lista("palavras_bahia.txt")
    termos_ignorar = ler_lista("palavras_ignorar.txt") + ler_lista("palavras_consumo.txt")
    termos_politica = ler_lista("palavras_politica.txt")

    def eh_politica(noticia):
        return bool(achar_termos(noticia["titulo"] + " " + noticia["resumo"], termos_politica))

    ja_nesta_rodada = set()
    resultado = {"oficiais": [], "baianos": [], "nacionais": [], "ja_no_bn": 0, "antigas": 0}
    bn = materias_do_bn(vistos)
    agora = datetime.now(FUSO_BAHIA)
    limite = desde
    # Datas já descobertas em rondas anteriores: chave "data:<link>|<data ou ?>".
    datas_guardadas = {}
    for chave in vistos:
        if chave.startswith("data:"):
            link, _, data = chave[5:].rpartition("|")
            datas_guardadas[link] = data

    def aceitar(noticia, fonte, grupo, motivos=None):
        chaves = ["noticia:" + noticia["link"], chave_titulo(noticia["titulo"])]
        if any(c in vistos or c in ja_nesta_rodada for c in chaves):
            return
        if eh_esporte(noticia, termos_ignorar):
            return

        # Só notícia fresca. Sem data no feed (Correio), procura na própria matéria
        # e guarda a resposta para não abrir a mesma página de novo.
        quando = noticia.get("quando")
        if quando is None:
            guardada = datas_guardadas.get(noticia["link"])
            if guardada and guardada != "?":
                quando = datetime.fromisoformat(guardada)
            elif guardada is None:
                quando = data_na_pagina(noticia["link"])
                data = quando.isoformat() if quando else "?"
                vistos[f"data:{noticia['link']}|{data}"] = agora.isoformat()
                datas_guardadas[noticia["link"]] = data
        if quando is not None and quando < limite:
            resultado["antigas"] += 1
            return

        if any(mesmo_assunto(noticia, m) for m in bn):
            resultado["ja_no_bn"] += 1
            ja_nesta_rodada.update(chaves)
            return
        # O mesmo assunto em duas fontes (ex.: release do Governo e matéria do A Tarde):
        # fica só a primeira que apareceu.
        aceitas = resultado["oficiais"] + resultado["baianos"] + resultado["nacionais"]
        if any(mesmo_assunto(noticia, a) for a in aceitas):
            ja_nesta_rodada.update(chaves)
            return
        ja_nesta_rodada.update(chaves)
        resultado[grupo].append({**noticia, "fonte": fonte, "motivos": motivos or [], "chaves": chaves})

    # 1) Política Livre: tudo (menos esporte). As seções "Brasil" e "Mundo"
    #    são republicação de notícia nacional: só entram se citarem a Bahia.
    try:
        lista = ler_politica_livre()
        print(f"Política Livre: {len(lista)} notícias")
        for n in lista:
            if normalizar(n["titulo"]).startswith("assista"):
                continue
            categoria = normalizar(n["categoria"])
            if categoria in {"brasil", "mundo"}:
                if not achar_termos(n["titulo"] + " " + n["resumo"], termos_bahia):
                    continue
            elif categoria == "economia":
                if not eh_politica(n):
                    continue
            aceitar(n, "Política Livre", "baianos")
    except Exception as erro:
        print(f"ERRO ao ler Política Livre: {erro}")

    # 2) A Tarde e Correio: política e Salvador sempre; Bahia e municípios só se for política.
    for fonte, feeds in FEEDS_BAIANOS.items():
        for url in feeds:
            try:
                lista = ler_feed(url)
            except Exception as erro:
                print(f"ERRO ao ler {fonte} ({url}): {erro}")
                continue
            print(f"{fonte}: {len(lista)} notícias em {url}")
            for n in lista:
                secao = secao_do_link(n["link"])
                if secao in SECOES_SEMPRE or (secao in SECOES_SE_POLITICA and eh_politica(n)):
                    aceitar(n, fonte, "baianos")

    # 3) Órgãos oficiais: todos os releases (menos esporte e consumo).
    for fonte, lista in ronda_orgaos(termos_bahia):
        for n in lista:
            aceitar(n, fonte, "oficiais")

    # 4) Globo e Folha: só o que cita a Bahia.
    for fonte, feeds in FEEDS_NACIONAIS.items():
        for url in feeds:
            try:
                lista = ler_feed(url)
            except Exception as erro:
                print(f"ERRO ao ler {fonte} ({url}): {erro}")
                continue
            print(f"{fonte}: {len(lista)} notícias em {url}")
            for n in lista:
                motivos = achar_termos(n["titulo"] + " " + n["resumo"], termos_bahia)
                if motivos:
                    aceitar(n, fonte, "nacionais", motivos)

    # Ordena pela prioridade (exclusivas, nomes de peso, política...).
    nomes = ler_lista("nomes_relevantes.txt")
    for grupo in ("oficiais", "baianos", "nacionais"):
        for n in resultado[grupo]:
            n["grupo"] = grupo
            n["nota"] = nota_da_noticia(n, nomes, termos_politica)
        resultado[grupo].sort(key=lambda n: n["nota"], reverse=True)
    return resultado


# ---------------------------------------------------------------------------
# Diário Oficial do Município de Salvador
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


CARGO_ALTO = re.compile(
    r"(nomear|nomeia|exonerar|exonera|designar|dispensar)\b.{0,250}?"
    r"(cargo|fun[cç][aã]o)[^.]{0,60}?\b("
    r"secret[aá]rio|secretária|subsecret[aá]rio|subsecretária|presidente|diretor[a]?[ -]presidente|"
    r"chefe de gabinete|procurador[a]?[ -]geral|controlador[a]?[ -]geral|"
    r"superintendente|ouvidor[a]?[ -]geral|comandante)",
    re.I | re.S,
)
SEM_LICITACAO = ["dispensa de licitação", "dispensa de licitacao", "inexigibilidade", "sem licitação"]


def avaliar_ato(titulo, texto, listas):
    """Dá uma nota de valor-notícia ao ato e diz por quê."""
    completo = titulo + " " + texto
    valor = maior_valor(texto)
    etiquetas, nota = [], 0

    # Remanejamento de orçamento ("Crédito Adicional Suplementar") é rotina:
    # sempre fala em "anulação" de dotação. Só vira destaque se citar nome relevante.
    if "decretos financeiros" in normalizar(titulo) or "credito adicional suplementar" in normalizar(texto):
        nomes = achar_termos(completo, listas["nomes"])
        if not nomes:
            return 0, [], valor

    if valor >= VALOR_MUITO_ALTO:
        etiquetas.append(f"💰💰 {formatar_reais(valor)}")
        nota += 4
    elif valor >= VALOR_ALTO:
        etiquetas.append(f"💰 {formatar_reais(valor)}")
        nota += 2

    nomes = achar_termos(completo, listas["nomes"])
    if nomes:
        etiquetas.append("👤 " + ", ".join(nomes[:3]))
        nota += 3

    alertas = achar_termos(completo, listas["alertas"])
    if achar_termos(completo, SEM_LICITACAO) and valor >= VALOR_SEM_LICITACAO:
        alertas.insert(0, "sem licitação")
    if alertas:
        etiquetas.append("⚠️ " + ", ".join(alertas[:3]))
        nota += 2 + min(len(alertas), 3)

    cargo = CARGO_ALTO.search(texto)
    if cargo:
        etiquetas.append("🎯 cargo alto: " + cargo.group(3).lower())
        nota += 3

    temas = achar_termos(completo, listas["temas"])
    if temas:
        etiquetas.append("🔥 " + ", ".join(temas[:3]))
        nota += 2

    if 1_000 <= valor < VALOR_ALTO and etiquetas:
        etiquetas.insert(0, f"💵 {formatar_reais(valor)}")

    return nota, etiquetas, valor


def ronda_diario_salvador(vistos, data=None):
    data = data or datetime.now(FUSO_BAHIA).strftime("%Y-%m-%d")
    listas = {
        "nomes": ler_lista("nomes_relevantes.txt"),
        "alertas": ler_lista("sinais_de_alerta.txt"),
        "temas": ler_lista("temas_quentes.txt"),
    }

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

    avaliados = []
    for ato, conteudo in zip(novos, conteudos):
        ementa = re.search(r'class="ato-ementa"[^>]*>(.*?)</p>', conteudo, re.S)
        ementa = limpar_html(ementa.group(1)) if ementa else ""
        texto = limpar_html(conteudo)
        nota, etiquetas, valor = avaliar_ato(ato["titulo"], texto, listas)
        avaliados.append({
            "chave": f"salvador:{ato['id']}",
            "titulo": ato["titulo"],
            "numero": ato.get("numero") or "",
            "orgao": ato.get("secretaria_exibicao") or ato.get("orgao") or "",
            "ementa": ementa or resumir_objeto(texto),
            "valor": valor,
            "nota": nota,
            "etiquetas": etiquetas,
            "link": f"{DIARIO_SALVADOR}/diario/{ato['id']}",
        })

    destaques = sorted((a for a in avaliados if a["nota"] > 0),
                       key=lambda a: (a["nota"], a["valor"]), reverse=True)
    return {
        "data": data,
        "numero_edicao": capa.get("numero_edicao"),
        "resumo_oficial": capa.get("resumo") or "",
        "pdf": f"{DIARIO_SALVADOR}/diario/dia/pdf?data={data}",
        "destaques": destaques[:MAXIMO_ATOS],
        "destaques_extras": max(0, len(destaques) - MAXIMO_ATOS),
        "rotina": len(avaliados) - len(destaques),
        "todos": avaliados,
        "primeira_vez_hoje": f"salvador-edicao:{data}" not in vistos,
    }


# ---------------------------------------------------------------------------
# Montar e enviar a mensagem
# ---------------------------------------------------------------------------

def montar_mensagens(noticias, diario, abertura, desde):
    agora = datetime.now(FUSO_BAHIA)
    if abertura:
        dias = (agora.date() - desde.date()).days
        if dias == 0:
            quando = f"{desde:%H:%M} de hoje"
        elif dias == 1:
            quando = f"{desde:%H:%M} de ontem"
        else:
            semana = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
            quando = f"{semana[desde.weekday()]} ({desde:%d/%m}) às {desde:%H:%M}"
        blocos = [f"☀️ <b>Radar Bahia · Abertura do dia</b> · {agora:%d/%m %H:%M}"
                  f"\n<i>Tudo desde {quando}, sem o que o BN já deu.</i>"]
    else:
        blocos = [f"📡 <b>Radar Bahia</b> · {agora:%d/%m %H:%M}"]

    if diario and diario["todos"]:
        blocos.append(
            f"\n\n🏛️ <b>Diário Oficial de Salvador</b> · edição {diario['numero_edicao']}"
            f" · <a href=\"{diario['pdf']}\">PDF</a>"
        )
        if diario["primeira_vez_hoje"] and diario["resumo_oficial"]:
            blocos.append(f"\n<i>Resumo da prefeitura:</i> {esc(diario['resumo_oficial'])}")
        for a in diario["destaques"]:
            cabecalho = a["titulo"]
            if a["numero"] and a["numero"] not in cabecalho:
                cabecalho += " " + a["numero"]
            blocos.append(
                f"\n\n• <a href=\"{a['link']}\">{esc(cabecalho[:120])}</a>"
                f"\n  {esc(' · '.join(a['etiquetas']))}"
                f"\n  <i>{esc(a['orgao'])}</i>"
                f"\n  {esc(a['ementa'][:260])}"
            )
        resto = []
        if diario["destaques_extras"]:
            resto.append(f"+ {diario['destaques_extras']} atos de menor peso")
        if diario["rotina"]:
            resto.append(f"+ {diario['rotina']} atos de rotina")
        if resto:
            blocos.append("\n\n" + " · ".join(resto) + ".")

    def linha(n):
        selo = "⭐ " if n.get("exclusiva") else ""
        return (f"\n• {selo}<b>{esc(n['fonte'])}</b>: "
                f"<a href=\"{esc(n['link'])}\">{esc(n['titulo'])}</a>")

    def lista_noticias(titulo_secao, itens):
        if itens:
            blocos.append(f"\n\n{titulo_secao} ({len(itens)})")
            blocos.extend(linha(n) for n in itens)

    oficiais, baianos, nacionais = noticias["oficiais"], noticias["baianos"], noticias["nacionais"]
    if abertura:
        # As de maior nota, de qualquer fonte, vão para o topo (antes do diário).
        todas = sorted(oficiais + baianos + nacionais, key=lambda n: n["nota"], reverse=True)
        prioridades = [n for n in todas[:PRIORIDADES] if n["nota"] >= 3]
        if prioridades:
            blocos[1:1] = ["\n\n🎯 <b>Prioridades para a sua ronda</b>"] + [linha(n) for n in prioridades]
            oficiais = [n for n in oficiais if n not in prioridades]
            baianos = [n for n in baianos if n not in prioridades]
            nacionais = [n for n in nacionais if n not in prioridades]
        lista_noticias("🚨 <b>Outros releases oficiais</b>", oficiais)
        lista_noticias("🗞️ <b>Outras dos sites baianos</b>", baianos)
        lista_noticias("📰 <b>Outras dos jornais nacionais</b>", nacionais)
    else:
        lista_noticias("🚨 <b>Releases oficiais</b>", oficiais)
        lista_noticias("🗞️ <b>Sites baianos</b>", baianos)
        lista_noticias("📰 <b>Jornais nacionais</b>", nacionais)

    if len(blocos) == 1:
        return []
    if noticias["ja_no_bn"]:
        blocos.append(f"\n\n🔁 {noticias['ja_no_bn']} notícias ocultas porque o BN já deu o assunto.")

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
    token = token.replace("—", "--").replace("–", "-").replace(" ", "")

    if not token or not chat_id:
        print("\n--- TELEGRAM NÃO CONFIGURADO: mostrando aqui o que seria enviado ---\n")
        for m in mensagens:
            print(m)
            print("\n" + "-" * 60)
        return
    if not token.isascii():
        sys.exit("\nERRO NO TELEGRAM: o TELEGRAM_TOKEN tem caracteres estranhos (acento ou símbolo). "
                 "Copie de novo do @BotFather pelo computador.\n")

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
    agora_dt = datetime.now(FUSO_BAHIA)
    agora = agora_dt.isoformat()

    # Desde quando olhar: a ronda anterior (com uma folga), no máximo 24 horas.
    ultima = vistos.get("ronda:ultima")
    ultima = datetime.fromisoformat(ultima) if ultima else None
    mais_antigo = agora_dt - timedelta(hours=JANELA_MAXIMA_HORAS)
    if ultima is None or ultima < mais_antigo:
        desde = mais_antigo
    else:
        desde = ultima - timedelta(minutes=MARGEM_MINUTOS)
    abertura = ultima is None or agora_dt - ultima >= timedelta(hours=HORAS_ABERTURA)
    print(f"Ronda {'de ABERTURA' if abertura else 'normal'}: notícias desde {desde:%d/%m %H:%M}")

    noticias = ronda_noticias(vistos, desde)

    diario = None
    try:
        diario = ronda_diario_salvador(vistos)
    except Exception as erro:
        print(f"ERRO no diário de Salvador: {erro}")

    mensagens = montar_mensagens(noticias, diario, abertura, desde)
    if mensagens:
        enviar_telegram(mensagens)
    else:
        print("Nada novo nesta ronda.")

    # Só marca como visto depois de enviar com sucesso.
    for grupo in ("oficiais", "baianos", "nacionais"):
        for n in noticias[grupo]:
            for chave in n["chaves"]:
                vistos[chave] = agora
    if diario and diario["todos"]:
        for a in diario["todos"]:
            vistos[a["chave"]] = agora
        # Só marca a edição como vista quando ela já tem atos (senão o resumo oficial
        # da prefeitura não apareceria quando os atos fossem publicados mais tarde).
        vistos[f"salvador-edicao:{diario['data']}"] = agora
    vistos["ronda:ultima"] = agora
    salvar_vistos(vistos)


if __name__ == "__main__":
    sys.exit(main())
