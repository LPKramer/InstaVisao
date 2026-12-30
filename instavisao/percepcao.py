"""Percepção da marca em 3 anos (nov/2023 a nov/2026): o levantamento à parte, com fontes públicas que guardam o
passado. A base do InstaVisão começa em ago/2026, então o histórico vem de fora:
- imprensa: o Google Notícias mês a mês (after:/before:), analisado com a régua do InstaVisão (mencoes.py e cena.py);
- cliente: o consumidor.gov.br (base mensal), as manifestações na própria distribuidora e a ouvidoria da ANEEL;
- satisfação oficial: o IASC da ANEEL;
- conflito: as ações sobre fornecimento de energia no TJTO (DataJud);
- atenção: o Google Trends (CSV baixado à mão em data/percepcao/manual);
- contexto: DEC e FEC (ANEEL);
- o InstaVisão no passado: os sites do InstaVisão pela busca da API do WordPress e uma amostra de dez perfis do Instagram lidos
  para trás pelo navegador, entre as voltas da vigia.

Nada daqui entra no InstaVisão ao vivo: o banco é data/percepcao/historico.db, as saídas ficam em data/percepcao (fora do
git, que publica o data/export) e os downloads grandes em RADAR_MIDIA_DIR/percepcao. As respostas da internet ficam em
cache, para repetir sem pedir de novo. Não rode o painel nem o `capas` sobre este banco: o capas.limpar apagaria as
capas do painel ao vivo.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import random
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

from . import cena, config, db, fatos, mencoes, municipios as mun, noticias, perfis, sites

PASTA = config.DATA_DIR / "percepcao"
BANCO = PASTA / "historico.db"
CACHE = PASTA / "cache"
MANUAL = PASTA / "manual"
BRUTOS = config.MIDIA_DIR / "percepcao"
# Os 3 anos pedidos (nov/2023 a nov/2026) em trimestres inteiros: do 4º de 2023 (out a dez) ao 4º de 2026, que
# ainda corre. As bases anuais da ANEEL já trazem outubro; assim todas as fontes cobrem os mesmos meses.
INICIO = date(2023, 10, 1)
FIM = date(2026, 12, 1)  # exclusivo: o mês corrente entra até hoje
AGENTE = noticias.AGENTE
TETO_USD = 6.5  # o que ele autorizou na DeepSeek para este levantamento (US$ 5; 6,50 com os 140 perfis, em 24/nov)

# A marca nas buscas do passado. Com "Tocantins" ou uma cidade, para não trazer a Energisa dos outros estados. Nos
# 5 primeiros meses, a primeira trouxe 52 das 57 matérias; "Energisa Tocantins" entre aspas, Porto Nacional e
# Paraíso juntaram 2 (Araguaína fica pela cobertura regional). Menos buscas, menos 429 do Google.
CONSULTAS = ['"Energisa" Tocantins', '"Energisa" Palmas', '"Energisa" Araguaína', '"Energisa" Gurupi']
LIMITE_RSS = 100  # o Google Notícias devolve até 100 itens por busca: janela cheia é dividida
PAUSA_RSS = (20.0, 40.0)  # o Google dá 429 com pedidos seguidos


# --- Banco ---------------------------------------------------------------------------------------

def _copiar(destino, origem, tabela: str, onde: str = "") -> int:
    """Copia as linhas de uma tabela pelas colunas que os dois bancos têm (a ordem delas muda com as migrações)."""
    comuns = {r[1] for r in destino.execute(f"PRAGMA table_info({tabela})")}
    colunas = [r[1] for r in origem.execute(f"PRAGMA table_info({tabela})") if r[1] in comuns]
    linhas = [tuple(l) for l in origem.execute(f"SELECT {', '.join(colunas)} FROM {tabela} {onde}")]
    destino.executemany(f"INSERT OR REPLACE INTO {tabela} ({', '.join(colunas)}) "
                        f"VALUES ({', '.join('?' * len(colunas))})", linhas)
    return len(linhas)


def abrir(caminho: Path | None = None, principal: Path | None = None):
    """O banco do levantamento, com os municípios e, do banco do InstaVisão aberto só para leitura, as contas, as
    classificações e os municípios das contas (o veículo de cada site e o tier do CENA dependem deles), e o score, as
    listas e a revisão (que dizem quais perfis do Instagram são monitorados, para a análise das menções)."""
    con = db.conectar(Path(caminho or BANCO))
    if not con.execute("SELECT 1 FROM municipios LIMIT 1").fetchone():
        mun.salvar(con, mun.ler_csv())
    principal = Path(principal or config.DB_PATH)
    if principal.exists():
        origem = db.conectar_leitura(principal)
        try:
            _copiar(con, origem, "contas", "WHERE rede IN ('instagram', 'web')")
            for tabela in ("classificacoes", "conta_municipio", "score", "listas", "revisao"):
                _copiar(con, origem, tabela)
        finally:
            origem.close()
    con.commit()
    return con


# --- Rede ----------------------------------------------------------------------------------------

def _pedido(url: str, dados: bytes | None = None, cabecalhos: dict | None = None):
    return urllib.request.Request(url, data=dados, headers={"User-Agent": AGENTE, "Accept": "*/*",
                                                             "Accept-Language": "pt-BR,pt;q=0.9", **(cabecalhos or {})})


def ler(url: str, tempo: float = 60) -> bytes:
    with urllib.request.urlopen(_pedido(url), timeout=tempo, context=noticias._contexto_tls()) as resposta:
        return resposta.read()


def baixar_arquivo(url: str, destino: Path, aviso=print, tempo: float = 120) -> Path:
    """Baixa para o disco em pedaços (arquivos de até ~150 MB), via um .part; arquivo já baixado não é baixado de
    novo."""
    if destino.exists() and destino.stat().st_size > 0:
        return destino
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_name(destino.name + ".part")
    with urllib.request.urlopen(_pedido(url), timeout=tempo, context=noticias._contexto_tls()) as resposta, \
            open(parcial, "wb") as arquivo:
        while bloco := resposta.read(1 << 20):
            arquivo.write(bloco)
    parcial.replace(destino)
    aviso(f"baixado: {destino.name} ({destino.stat().st_size / 1e6:.1f} MB)")
    return destino


def arquivo_de_cache(chave: str, pasta: Path | None = None) -> Path:
    return Path(pasta or CACHE) / f"{hashlib.sha1(chave.encode()).hexdigest()[:20]}.bin"


def em_cache(chave: str, buscar, pasta: Path | None = None) -> bytes:
    """A resposta guardada para a chave (um endereço), ou a busca dela, guardada para a próxima vez."""
    arquivo = arquivo_de_cache(chave, pasta)
    if arquivo.exists():
        return arquivo.read_bytes()
    conteudo = buscar()
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_bytes(conteudo)
    return conteudo


# --- Períodos ------------------------------------------------------------------------------------

def meses(inicio: date = INICIO, fim: date = FIM) -> list[tuple[date, date]]:
    """As janelas [primeiro dia do mês, primeiro dia do mês seguinte) de `inicio` até `fim` (exclusivo)."""
    janelas, atual = [], date(inicio.year, inicio.month, 1)
    while atual < fim:
        seguinte = date(atual.year + (atual.month == 12), atual.month % 12 + 1, 1)
        janelas.append((atual, min(seguinte, fim)))
        atual = seguinte
    return janelas


def dividir(de: date, ate: date) -> list[tuple[date, date]]:
    meio = de + (ate - de) // 2
    return [(de, meio), (meio, ate)] if de < meio < ate else [(de, ate)]


def trimestre(data: str | date | None) -> str | None:
    """'2024T1' para uma data ISO (ou date)."""
    if not data:
        return None
    texto = data.isoformat() if isinstance(data, date) else str(data)
    try:
        ano, mes = int(texto[:4]), int(texto[5:7])
    except ValueError:
        return None
    return f"{ano}T{(mes - 1) // 3 + 1}"


# --- Imprensa ------------------------------------------------------------------------------------

def coletar_imprensa(con, inicio: date = INICIO, fim: date = FIM, consultas: list[str] | None = None, aviso=print,
                     baixar_=None, dormir=time.sleep, pausa: tuple[float, float] = PAUSA_RSS) -> Counter:
    """As matérias com a marca, mês a mês, pelo Google Notícias. A janela que volta cheia (100 itens) é dividida ao
    meio até a semana. Cada resposta fica em cache: a coleta interrompida continua de onde parou, sem pedir de novo."""
    baixar_ = baixar_ or noticias.baixar
    municipios = mun.carregar(con)
    resumo, pedidos = Counter(), 0

    def uma(consulta: str, de: date, ate: date) -> None:
        nonlocal pedidos
        url = noticias.endereco(consulta, None, de.isoformat(), ate.isoformat())
        cacheado = arquivo_de_cache(url, CACHE / "imprensa").exists()
        if not cacheado and pedidos:
            dormir(random.uniform(*pausa))
        try:
            conteudo = em_cache(url, lambda: baixar_(url), CACHE / "imprensa")
        except (urllib.error.URLError, OSError) as erro:
            aviso(f"{consulta} {de:%Y-%m-%d}: falhou ({type(erro).__name__}: {erro}); fica para a próxima vez")
            resumo["com_erro"] += 1
            return
        pedidos += 0 if cacheado else 1
        todos = noticias.ler_rss(conteudo)
        itens = [i for i in todos if "energisa" not in i["dominio"]]  # o site da própria Energisa não é percepção
        resumo["da_energisa"] += len(todos) - len(itens)
        if len(todos) >= LIMITE_RSS and (ate - de).days > 7:
            resumo["divididas"] += 1
            for parte in dividir(de, ate):
                uma(consulta, *parte)
            return
        resumo.update(noticias.ingerir(con, itens, municipios, exigir_to=False))
        resumo["buscas"] += 1
        con.commit()

    for de, ate in meses(inicio, fim):
        for consulta in consultas or CONSULTAS:
            uma(consulta, de, ate)
        aviso(f"{de:%m/%Y}: {resumo['novas']} matérias novas até aqui ({pedidos} pedidos ao Google)")
    return resumo


# --- Downloads das bases abertas ---------------------------------------------------------------------

CKAN = "https://dadosabertos.aneel.gov.br/api/3/action/package_show?id="
ANOS = tuple(range(INICIO.year, FIM.year + (FIM.month > 1)))
# Conjunto da ANEEL -> (id no portal, o arquivo de cada recurso que interessa).
CONJUNTOS_ANEEL = {
    "iasc": ("indice-aneel-de-satisfacao-do-consumidor-iasc", r"indice-aneel-satisfacao-consumidor\.csv$"),
    "manifestacoes": ("manifestacoes-no-1o-e-2o-niveis-da-distribuidora",
                      r"manifestacoes-1-2-niveis-distribuidora-(\d{4})\.zip$"),
    "ouvidoria": ("ouvidoria-setorial-aneel", r"ouvidoria-aneel-(\d{4})\.csv$"),
    "continuidade": ("indicadores-coletivos-de-continuidade-dec-e-fec",
                     r"indicadores-continuidade-coletivos-2020-2029\.zip$"),
}
PUBLICACOES = "https://www.consumidor.gov.br/pages/publicacao/externo/publicacoes.json?indicadorTipoPublicacao=2"
DOWNLOAD_CONSUMIDOR = "https://www.consumidor.gov.br/pages/publicacao/externo/{codigo}/download"
RE_MENSAL = re.compile(r"finalizadas_(\d{4})-(\d{2})\.zip$")


def arquivos_aneel(chave: str, ler_=ler) -> list[tuple[str, str]]:
    """(endereço, nome) dos arquivos do conjunto, só dos anos do levantamento quando o nome tem o ano."""
    conjunto, padrao = CONJUNTOS_ANEEL[chave]
    recursos = json.loads(ler_(CKAN + conjunto))["result"]["resources"]
    saida = []
    for r in recursos:
        nome = urllib.parse.urlsplit(r.get("url") or "").path.rsplit("/", 1)[-1]
        achado = re.search(padrao, nome)
        if achado and (not achado.groups() or int(achado[1]) in ANOS):
            saida.append((r["url"], nome))
    return saida


def arquivos_consumidor(inicio: date = INICIO, fim: date = FIM, ler_=ler) -> list[tuple[str, str]]:
    """(endereço, nome) da base mensal do consumidor.gov.br ("finalizadas_AAAA-MM.zip") de cada mês do período."""
    saida = []
    for p in json.loads(ler_(PUBLICACOES).decode("latin-1")):
        achado = RE_MENSAL.search(p.get("nomeArquivo") or "")
        if achado and inicio <= date(int(achado[1]), int(achado[2]), 1) < fim:
            saida.append((DOWNLOAD_CONSUMIDOR.format(codigo=p["codigo"]), p["nomeArquivo"]))
    return sorted(set(saida), key=lambda x: x[1])


def baixar_bases(aviso=print, pasta: Path | None = None) -> dict[str, list[Path]]:
    """Baixa as bases da ANEEL e do consumidor.gov.br do período (~1 GB, uma vez só) para RADAR_MIDIA_DIR."""
    pasta = Path(pasta or BRUTOS)
    feitos: dict[str, list[Path]] = {}
    listas = {chave: (lambda c=chave: arquivos_aneel(c)) for chave in CONJUNTOS_ANEEL} | {
        "consumidor": arquivos_consumidor}
    for chave, listar in listas.items():
        destino = pasta / ("consumidor" if chave == "consumidor" else "aneel")
        try:  # os portais dão 504 de vez em quando: a base que falhar fica para a próxima vez
            feitos[chave] = [baixar_arquivo(url, destino / nome, aviso) for url, nome in listar()]
        except (urllib.error.URLError, OSError, ValueError) as erro:
            aviso(f"{chave}: falhou ({type(erro).__name__}: {erro}); o que já foi baixado continua valendo")
            feitos[chave] = []
    return feitos


# --- Justiça (DataJud) -------------------------------------------------------------------------------

DATAJUD = "https://api-publica.datajud.cnj.jus.br/api_publica_tjto/_search"
WIKI_DATAJUD = "https://datajud-wiki.cnj.jus.br/api-publica/acesso"  # a chave pública fica nesta página
ASSUNTO_ENERGIA = 7760  # Fornecimento de Energia Elétrica: no TO, a distribuidora é só a Energisa
PRIMEIRA_INSTANCIA = ["G1", "JE"]  # a ação nova (vara e juizado); G2 e TR são o recurso do mesmo processo


def chave_datajud(ler_=ler) -> str:
    texto = re.sub(r"<[^>]+>", " ", ler_(WIKI_DATAJUD).decode("utf-8", "replace"))
    achada = re.search(r"APIKey\s+([A-Za-z0-9+/=_-]{20,})", texto)
    if not achada:
        raise RuntimeError(f"A chave pública do DataJud não está mais em {WIKI_DATAJUD}.")
    return achada[1]


def _pedir_datajud(chave: str):
    def pedir(corpo: dict) -> bytes:
        pedido = _pedido(DATAJUD, json.dumps(corpo).encode(), {"Authorization": f"APIKey {chave}",
                                                               "Content-Type": "application/json"})
        with urllib.request.urlopen(pedido, timeout=120, context=noticias._contexto_tls()) as resposta:
            return resposta.read()
    return pedir


def _instante_datajud(dia: date) -> int:
    """O dia como o índice guarda a data de ajuizamento: o número AAAAMMDDhhmmss, lido como milissegundos (por isso
    o filtro com data ISO não acha nada)."""
    return int(f"{dia:%Y%m%d}000000")


PAUSA_DATAJUD = 15  # a API recusa (429, 504) ao acaso, com ou sem pedidos seguidos: vale tentar logo de novo
TENTATIVAS_DATAJUD = 40


def _com_espera(pedir, dormir, aviso):
    """O pedido que tenta de novo em 429, em erro do servidor e na resposta parcial: quando um dos blocos do índice
    recusa, a API responde 200 com a contagem pela metade."""
    def tentar(corpo: dict) -> bytes:
        for tentativa in range(1, TENTATIVAS_DATAJUD + 1):
            try:
                resposta = pedir(corpo)
                blocos = json.loads(resposta).get("_shards") or {}
                if not blocos.get("failed") and blocos.get("successful") == blocos.get("total"):
                    return resposta
                motivo = f"resposta parcial ({blocos.get('successful')} de {blocos.get('total')} blocos)"
            except urllib.error.HTTPError as erro:
                if erro.code not in (429, 500, 502, 503, 504):
                    raise
                motivo = f"HTTP {erro.code}"
            except (urllib.error.URLError, TimeoutError) as erro:
                motivo = str(erro)
            if tentativa % 10 == 0:
                aviso(f"DataJud: {tentativa} tentativas ({motivo}); continuo")
            dormir(PAUSA_DATAJUD)
        raise RuntimeError(f"O DataJud recusou {TENTATIVAS_DATAJUD} vezes seguidas; tente mais tarde.")
    return tentar


def contar_datajud(aviso=print, pedir=None, dormir=time.sleep, inicio: date = INICIO, fim: date = FIM) -> list[dict]:
    """As ações novas (vara e juizado) do assunto 7760 no TJTO, por mês e por órgão julgador, contadas pelo próprio
    índice num pedido só. A API pública recusa quase todo pedido que devolve processos, mas aceita contagens."""
    faixas = [{"key": f"{de:%Y-%m}", "from": _instante_datajud(de), "to": _instante_datajud(ate)}
              for de, ate in meses(inicio, fim)]
    corpo = {"size": 0, "track_total_hits": True,
             "query": {"bool": {"must": [
                 {"match": {"assuntos.codigo": ASSUNTO_ENERGIA}},
                 {"terms": {"grau.keyword": PRIMEIRA_INSTANCIA}},
                 {"range": {"dataAjuizamento": {"gte": str(faixas[0]["from"]), "lt": str(faixas[-1]["to"])}}}]}},
             "aggs": {"orgao": {"terms": {"field": "orgaoJulgador.nome.keyword", "size": 1000},
                                "aggs": {"mes": {"range": {"field": "dataAjuizamento", "ranges": faixas}}}}}}
    pedir = _com_espera(pedir or _pedir_datajud(chave_datajud()), dormir, aviso)
    resposta = json.loads(em_cache(json.dumps(corpo, sort_keys=True), lambda: pedir(corpo), CACHE / "datajud"))
    orgaos = resposta["aggregations"]["orgao"]
    linhas = [{"mes": m["key"], "orgao": o["key"], "acoes": m["doc_count"]}
              for o in orgaos["buckets"] for m in o["mes"]["buckets"] if m["doc_count"]]
    total, contadas = resposta["hits"]["total"]["value"], sum(l["acoes"] for l in linhas)
    if orgaos.get("sum_other_doc_count") or contadas != total:
        aviso(f"DataJud: {contadas} ações nos órgãos listados, de {total} no período")
    return sorted(linhas, key=lambda l: (l["mes"], l["orgao"]))


def comarca(orgao: str | None, municipios) -> str | None:
    """O município do órgão julgador, pelo nome ("2º Juizado Especial Cível de Palmas" -> Palmas); havendo mais de
    um, o maior."""
    ids = mun.no_texto(orgao or "", municipios)
    achados = [m for m in municipios if m["ibge_id"] in ids]
    return max(achados, key=lambda m: m["populacao"] or 0)["nome"] if achados else None


# --- Sites do InstaVisão (a busca da API do WordPress) -------------------------------------------------------
# O Google Notícias não indexa boa parte dos sites pequenos. Dos sites do InstaVisão (sites.base_candidata: a curadoria, os
# veículos do Google Notícias e os sites das contas de notícia do TO), os que deixam a API do WordPress aberta
# respondem à busca por "energisa" com data; os outros ficam de fora. A matéria que o Google Notícias já trouxe (mesmo
# site, mesmo título) não entra de novo (sites.ingerir).

BUSCA_WP = ("/wp-json/wp/v2/posts?search=energisa&after={de}T00:00:00&before={ate}T00:00:00&per_page={n}"
            "&page={pagina}&orderby=date&order=asc&_fields=id,date_gmt,link,title,excerpt")
POR_PAGINA_WP = 100
MAX_PAGINAS_WP = 20  # 2 mil matérias por site, no máximo
PAUSA_WP = 1.0


def _buscar_wp(dominio: str, baixar_, dormir, inicio: date = INICIO, fim: date = FIM) -> tuple[list[dict], str | None]:
    """(matérias, erro) da busca de um site, página a página, cada uma em cache. Resposta que não é a lista da API
    (a página inicial, um bloqueio) é erro e não fica no cache."""
    itens = []
    for pagina in range(1, MAX_PAGINAS_WP + 1):
        url = f"https://{dominio}" + BUSCA_WP.format(de=inicio.isoformat(), ate=fim.isoformat(), n=POR_PAGINA_WP,
                                                     pagina=pagina)

        def buscar():
            conteudo = baixar_(url)
            if not conteudo.lstrip().startswith(b"["):
                raise ValueError("sem a API do WordPress")
            return conteudo

        cacheado = arquivo_de_cache(url, CACHE / "wp").exists()
        try:
            lidas = sites.ler_wp(em_cache(url, buscar, CACHE / "wp"))
        except urllib.error.HTTPError as erro:
            if pagina > 1 and erro.code == 400:  # passou da última página
                break
            return itens, f"HTTP {erro.code}"
        except Exception as erro:  # sem rede, resposta fora do formato
            return itens, type(erro).__name__
        itens += lidas
        if len(lidas) < POR_PAGINA_WP:
            break
        if not cacheado:
            dormir(PAUSA_WP)
    return itens, None


def coletar_sites(con, principal: Path | None = None, aviso=print, baixar_=None, dormir=time.sleep,
                  paralelo: int = 6) -> Counter:
    """As matérias com "energisa" de cada site do InstaVisão desde `INICIO`, gravadas no banco histórico como as do
    Google Notícias (rede 'web')."""
    origem = db.conectar_leitura(Path(principal or config.DB_PATH))
    try:
        base = sites.base_candidata(origem)
    finally:
        origem.close()
    baixar_ = baixar_ or sites.baixar
    municipios = mun.carregar(con)
    agora = datetime.now(timezone.utc)
    dominios = sorted(base)
    aviso(f"Sites: {len(dominios)} na base do InstaVisão; a busca da API do WordPress em cada um...")
    with ThreadPoolExecutor(paralelo) as executor:
        respostas = list(executor.map(lambda d: _buscar_wp(d, baixar_, dormir), dominios))
    resumo = Counter(sites=len(dominios))
    for dominio, (itens, erro) in zip(dominios, respostas):
        if erro and not itens:
            resumo["sem_api"] += 1
            continue
        resumo["com_api"] += 1
        resumo["achadas"] += len(itens)
        site = {"dominio": dominio, "nome": base[dominio]["nome"], "escopo": base[dominio]["escopo"]}
        resumo.update(sites.ingerir(con, site, itens, municipios, agora, (agora.date() - INICIO).days + 1))
    con.commit()
    return resumo


# --- Instagram: dez perfis lidos para trás pelo navegador ------------------------------------------------
# O Instagram não deixa pular para uma data: o perfil é lido do post mais novo até out/2023, rolando a grade de uma
# vez (12 posts por rolagem), e a leitura interrompida recomeça do topo. Por isso a amostra é de dez perfis grandes,
# de regiões diferentes e que já postavam antes de out/2023, cada um com até ~400 rolagens: cabe numa janela entre
# as voltas da vigia (07:00 e 19:00), no ritmo delas. Os posts vão para o banco histórico, fora do painel.

PERFIS_INSTAGRAM = [
    "g1tocantins", "jornaldotocantins", "reporterto_",  # o estado
    "palmasonline_", "palmastop_",  # Palmas
    "jmnoticia1",  # Araguaína
    "gurupimilgrau_", "euamolagoa_",  # Gurupi e o sudoeste
    "biconoticias", "jornalwebsaga_picarra_xambioa",  # o norte e o Bico do Papagaio
]
# A amostra ampliada em 24/nov: os perfis monitorados com menção sobre energia no InstaVisão ao vivo, um por linha, do que
# tem mais menções para o que tem menos (escolher_perfis), em PASTA. A ordem é a da leitura.
ARQUIVO_PERFIS = "perfis_instagram.txt"
RODADA_INSTAGRAM = "percepcao-instagram"  # a fila (tabela `tarefas` do banco histórico), de uma janela à outra
POR_HORA_INSTAGRAM = 60.0  # o ritmo das voltas (RADAR_VIGIA_VOLTA_POR_HORA); mais rápido, só com o usuário de acordo
POSTS_POR_ROLAGEM = 12
FIM_DAS_JANELAS = ("06:40", "18:40")  # 20 min antes das voltas das 07:00 e 19:00, que usam as mesmas contas
FOLGA_JANELA = 1.15  # a leitura prevista mais 15% (a visita, as pausas longas) tem de caber no que falta da janela
ESCALONAR_INSTAGRAM = 60  # segundos entre a entrada de uma conta e a da seguinte
# O teto de leituras em 24 h por conta (RADAR_NAV_MAX_DIA) vale para a vigia e o histórico juntos. O histórico deixa
# para a próxima volta (~172 leituras por conta e ~2,9 h em nov/2026) o que ela vai precisar.
RESERVA_VOLTA = 200
DURACAO_VOLTA = timedelta(hours=3, minutes=15)
# O perfil que não cabe nas leituras de um dia (o teto menos duas voltas) não termina nunca: a grade não retoma do
# meio. Ele é lido de uma vez, quando a conta tem leituras de sobra, até onde der, e fica registrado com a data
# a que chegou.
LIMITE_GRANDE = 400
FOLEGO_GRANDE = 300  # leituras livres para começar um perfil grande


def perfis_instagram(arquivo: Path | None = None) -> list[str]:
    """A amostra do Instagram na ordem de leitura: os dez portais do começo e os perfis do arquivo, sem repetir."""
    try:
        extras = Path(arquivo or PASTA / ARQUIVO_PERFIS).read_text(encoding="utf-8").split()
    except FileNotFoundError:
        extras = []
    return list(dict.fromkeys(PERFIS_INSTAGRAM + extras))


def escolher_perfis(principal: Path | None = None, minimo: int = 1) -> list[tuple[str, int]]:
    """Os perfis monitorados pelo InstaVisão com `minimo` menções sobre energia ou mais no Instagram ao vivo, da maior
    contagem para a menor. Ficam de fora as contas da Energisa e as menções achadas só pelo termo da busca (muitas
    são da Energisa de outros estados)."""
    from . import monitoramento

    origem = db.conectar_leitura(Path(principal or config.DB_PATH))
    try:
        contagem = Counter(l[0] for l in origem.execute(
            "SELECT p.username FROM mencoes x JOIN posts p ON p.rede = x.rede AND p.post_id = x.post_id "
            "LEFT JOIN posts_busca b ON b.rede = p.rede AND b.post_id = p.post_id "
            "WHERE x.sobre_energia = 1 AND p.rede = 'instagram' AND COALESCE(b.estado, '') != 'pelo_termo'"))
        contas = [c["username"] for c in monitoramento.monitoradas(origem)]
    finally:
        origem.close()
    escolhidos = [(u, contagem[u]) for u in contas if contagem[u] >= minimo and "energisa" not in u.lower()]
    return sorted(escolhidos, key=lambda x: -x[1])


def gravar_perfis(perfis_: list[str], arquivo: Path | None = None) -> Path:
    arquivo = Path(arquivo or PASTA / ARQUIVO_PERFIS)
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text("\n".join(perfis_) + "\n", encoding="utf-8")
    return arquivo


def grande(rolagens: int) -> bool:
    return rolagens * FOLGA_JANELA > LIMITE_GRANDE


def leituras_livres(arquivo: Path, ate: datetime, teto: int | None = None) -> int:
    """Quantas leituras a conta ainda pode fazer no histórico até `ate` sem que a próxima volta (20 min depois)
    passe do teto de 24 h: conta as leituras gravadas que ainda estarão nas 24 h quando a volta terminar e reserva as
    dela."""
    teto = teto or config.NAV_MAX_DIA
    corte = (ate + timedelta(minutes=20) + DURACAO_VOLTA - timedelta(days=1)).timestamp()
    try:
        leituras = [float(t) for t in json.loads(Path(arquivo).read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        leituras = []
    return max(0, teto - sum(t > corte for t in leituras) - RESERVA_VOLTA)


def rolagens_previstas(principal: Path | None = None, perfis_: list[str] | None = None,
                       inicio: date = INICIO) -> dict[str, int]:
    """Rolagens da grade até `inicio`, pelo ritmo de posts de cada perfil no InstaVisão (no máximo, todos os posts dele),
    na ordem de leitura."""
    from . import monitoramento

    origem = db.conectar_leitura(Path(principal or config.DB_PATH))
    try:
        dias = (date.today() - inicio).days
        saida = {}
        for username in perfis_ or perfis_instagram():
            linha = origem.execute("SELECT n_posts FROM contas WHERE rede = 'instagram' AND username = ?",
                                   (username,)).fetchone()
            posts = monitoramento.ritmo(origem, username) * dias
            if linha and linha[0]:
                posts = min(posts, linha[0])
            saida[username] = max(1, math.ceil(posts / POSTS_POR_ROLAGEM))
        return saida
    finally:
        origem.close()


def fim_da_janela(agora: datetime | None = None, fins: tuple[str, ...] = FIM_DAS_JANELAS) -> datetime:
    """O próximo fim de janela (hora local), para o histórico largar as contas antes da volta seguinte."""
    agora = agora or datetime.now().astimezone()
    candidatos = [datetime.combine(dia, dtime(*map(int, hhmm.split(":"))), tzinfo=agora.tzinfo)
                  for dia in (agora.date(), agora.date() + timedelta(days=1)) for hhmm in fins]
    return min(c for c in candidatos if c > agora)


def reservar_perfil(con, conta: str, previstas: dict[str, int], segundos_livres: float,
                    por_hora: float = POR_HORA_INSTAGRAM, rodada: str = RODADA_INSTAGRAM,
                    leituras: int | None = None) -> str | None:
    """O primeiro perfil pendente, na ordem de `previstas`, cuja leitura cabe no que falta da janela e nas `leituras`
    livres da conta; o grande (que não cabe em dia nenhum) entra quando a conta tem fôlego. A transação imediata
    impede duas contas de pegar o mesmo."""
    capacidade = segundos_livres / 3600 * por_hora
    if leituras is not None:
        capacidade = min(capacidade, leituras)
    ordem = {u: i for i, u in enumerate(previstas)}
    if con.in_transaction:
        con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        pendentes = [l[0] for l in con.execute(
            "SELECT username FROM tarefas WHERE rodada = ? AND estado = 'pendente'", (rodada,))]
        cabem = [u for u in pendentes if previstas.get(u, 1) * FOLGA_JANELA <= capacidade
                 or (grande(previstas.get(u, 1)) and capacidade >= FOLEGO_GRANDE)]
        escolhido = min(cabem, key=lambda u: ordem.get(u, len(ordem)), default=None)
        if escolhido:
            con.execute("UPDATE tarefas SET estado = 'em_andamento', conta = ?, iniciada_em = ? "
                        "WHERE rodada = ? AND username = ?", (conta, db.agora(), rodada, escolhido))
        con.commit()
    except Exception:
        con.rollback()
        raise
    return escolhido


def coletar_perfil(con, coletor, username: str, ate: datetime, inicio: date = INICIO, relogio=None,
                   parar=lambda: False, esgotou=lambda: False, parcial: bool = False) -> dict:
    """Lê o perfil do post mais novo até `inicio`, gravando cada página no banco. Para no prazo `ate`, quando as
    leituras livres da conta acabam (`esgotou`) ou a pedido. Só a leitura que chega ao fim fica registrada em
    `historico` (a interrompida recomeça do topo); com `parcial` (o perfil grande), a que para no prazo ou nas
    leituras também fica, com a data a que chegou. A leitura que volta vazia não conta: em 21/nov, a grade do
    @euamolagoa_ não carregou e o perfil, de 9.689 posts, ficou como lido com zero."""
    relogio = relogio or (lambda: datetime.now(timezone.utc))
    lido = {"posts": 0, "paginas": 0, "mais_antigo": None, "completo": True, "parcial": False}

    def gravar(pagina: list[dict]) -> bool:
        perfis.ingerir_posts(con, username, pagina)
        con.commit()
        lido["paginas"] += 1
        lido["posts"] += len(pagina)
        datas = [p["timestamp"][:10] for p in pagina if p.get("timestamp")]
        lido["mais_antigo"] = min(datas + ([lido["mais_antigo"]] if lido["mais_antigo"] else []), default=None)
        if parar():
            lido["completo"] = False
            return False
        if relogio() >= ate or esgotou():
            lido["completo"] = False
            lido["parcial"] = parcial
            return False
        return True

    coletor.posts(username, inicio.isoformat(), ao_ler=gravar)
    if not lido["posts"]:
        lido["completo"] = lido["parcial"] = False
    if lido["completo"] or lido["parcial"]:
        desde = inicio.isoformat() if lido["completo"] else lido["mais_antigo"]
        con.execute("INSERT INTO historico (rede, username, desde, n_posts, coletado_em) VALUES "
                    "('instagram', ?, ?, ?, ?) ON CONFLICT (rede, username) DO UPDATE SET desde = excluded.desde, "
                    "n_posts = excluded.n_posts, coletado_em = excluded.coletado_em",
                    (username, desde, lido["posts"], db.agora()))
        con.commit()
    return lido


def processar_instagram(con, coletor, conta: str, previstas: dict[str, int], ate: datetime, aviso=print,
                        relogio=None, parar=lambda: False, leituras: int | None = None) -> Counter:
    """O laço de uma conta: pega o primeiro perfil da fila que cabe no que falta da janela e nas `leituras` livres
    da conta, lê e conclui, até a fila acabar, nenhum caber ou pedirem para parar. A leitura interrompida volta para
    a fila; a do perfil grande fica até onde chegou."""
    from . import paralelo

    relogio = relogio or (lambda: datetime.now(timezone.utc))
    resumo = Counter()
    ja_lidas = getattr(coletor, "leituras", 0)

    def livres() -> int | None:
        return None if leituras is None else leituras - (getattr(coletor, "leituras", 0) - ja_lidas)

    while not parar():
        username = reservar_perfil(con, conta, previstas, (ate - relogio()).total_seconds(), leituras=livres())
        if not username:
            break
        e_grande = grande(previstas.get(username, 1))
        aviso(f"{username}: ~{previstas.get(username)} rolagens" + (" (grande: lê até onde der)" if e_grande else ""))
        try:
            lido = coletar_perfil(con, coletor, username, ate, relogio=relogio, parar=parar,
                                  esgotou=lambda: livres() is not None and livres() <= 0, parcial=e_grande)
        except BaseException:
            paralelo.devolver(con, RODADA_INSTAGRAM, [username])
            raise
        resumo["posts"] += lido["posts"]
        resumo["rolagens"] += lido["paginas"]
        if lido["completo"] or lido["parcial"]:
            paralelo.concluir(con, RODADA_INSTAGRAM, [username])
            resumo["perfis"] += 1
            aviso(f"{username}: {lido['posts']} posts, até {lido['mais_antigo']}"
                  + (" (parcial)" if lido["parcial"] else ""))
            if lido["parcial"]:
                break  # o grande gastou o prazo ou as leituras da conta
        else:
            paralelo.devolver(con, RODADA_INSTAGRAM, [username])
            aviso(f"{username}: parou em {lido['mais_antigo']} ({lido['posts']} posts); recomeça do topo depois"
                  if lido["posts"] else f"{username}: a leitura voltou vazia; tenta de novo na próxima janela")
            break
    return resumo


def _parada_nova(desde: datetime) -> bool:
    """O pedido de parada da vigia (`vigiar --parar`) feito depois que o histórico começou; o arquivo deixado por uma
    volta parada antes não conta."""
    from . import vigia

    try:
        return datetime.fromtimestamp(vigia.ARQUIVO_PARAR.stat().st_mtime, timezone.utc) >= desde
    except FileNotFoundError:
        return False


def trabalhador_instagram(conta: str, previstas: dict[str, int], ate_iso: str, caminho_banco: str, visivel: bool,
                          atraso: float = 0, inicio_iso: str | None = None) -> dict:
    """Roda num processo próprio: abre o Edge da conta no ritmo das voltas e lê os perfis da fila até o prazo."""
    from . import navegador, vigia

    inicio = datetime.fromisoformat(inicio_iso) if inicio_iso else datetime.now(timezone.utc)

    def aviso(mensagem):
        print(f"[{conta}] {mensagem}", flush=True)

    def parar():
        return _parada_nova(inicio) or navegador.desativada(conta) is not None

    try:
        if atraso:
            vigia.cochilar(atraso, parar)
        ate = datetime.fromisoformat(ate_iso)
        livres = leituras_livres(navegador.arquivo_leituras(conta), ate)
        aviso(f"{livres} leituras livres até {ate:%d/%m %H:%M} (o resto fica para a próxima volta)")
        if livres < 2:
            return {"conta": conta, "parou": "sem leituras livres"}
        con = db.conectar(caminho_banco)
        with navegador.abrir(visivel, conta=conta, dormir=lambda s: vigia.cochilar(s, parar), uniforme=True,
                             por_hora=POR_HORA_INSTAGRAM) as coletor:
            return {"conta": conta, **processar_instagram(con, coletor, conta, previstas, ate, aviso, parar=parar,
                                                          leituras=livres)}
    except vigia.Parada:
        return {"conta": conta, "parou": "a pedido"}
    except navegador.ColetaInterrompida as erro:
        return {"conta": conta, "parou": str(erro), "bloqueio": True}
    except navegador.SemLogin as erro:
        return {"conta": conta, "parou": str(erro)}
    except Exception as erro:
        return {"conta": conta, "parou": f"{type(erro).__name__}: {erro}"[:300]}


def contas_livres() -> list[str]:
    """As contas do Instagram logadas, ativas e com o Edge fechado (durante a volta, todas estão em uso)."""
    from . import navegador

    return [c for c in navegador.contas_configuradas() if "instagram" in navegador.redes_da_conta(c)
            and not navegador.desativada(c) and navegador.tem_sessao(navegador.pasta_conta(c)) is True]


def contas_ativas() -> list[str]:
    """As contas do Instagram logadas e ativas, livres ou em uso (o Edge aberto esconde a sessão: None)."""
    from . import navegador

    return [c for c in navegador.contas_configuradas() if "instagram" in navegador.redes_da_conta(c)
            and not navegador.desativada(c) and navegador.tem_sessao(navegador.pasta_conta(c)) is not False]


def esperar_contas(espera_min: float, aviso=print, dormir=time.sleep, livres_=None, ativas_=None) -> list[str]:
    """As contas livres. Enquanto alguma ativa ainda está na volta, espera até `espera_min` minutos, olhando de 5 em
    5, para a janela começar com todas: a conta que chega depois não entra mais nela."""
    livres_, ativas_ = livres_ or contas_livres, ativas_ or contas_ativas
    contas, esperou = livres_(), 0.0
    while esperou < espera_min:
        ativas = ativas_()
        if contas and len(contas) >= len(ativas):
            break
        aviso(f"{len(contas)} de {len(ativas)} contas do Instagram livres (a volta ainda roda?); olho de novo em 5 min.")
        dormir(300)
        esperou += 5
        contas = livres_()
    return contas


def coletar_instagram(contas: list[str] | None = None, ate: datetime | None = None, aviso=print,
                      caminho: Path | None = None, principal: Path | None = None,
                      visivel: bool = config.NAV_VISIVEL, espera_min: float = 0, dormir=time.sleep) -> list[dict]:
    """Uma janela do histórico do Instagram: os perfis que faltam, divididos entre as contas livres, até `ate` (o
    padrão é 20 min antes da próxima volta). Sem conta livre (a volta ainda roda), espera até `espera_min` minutos,
    olhando de 5 em 5. Rodar de novo continua a fila."""
    from concurrent.futures import ProcessPoolExecutor, as_completed

    from . import paralelo, vigia

    con = abrir(caminho, principal)
    amostra = perfis_instagram()
    # Lido: o que chegou ao começo do período e o grande, lido até onde deu.
    feitos = {l[0] for l in con.execute("SELECT username FROM historico WHERE rede = 'instagram'")}
    paralelo.preparar(con, RODADA_INSTAGRAM, [u for u in amostra if u not in feitos])
    fila = [l[0] for l in con.execute("SELECT username FROM tarefas WHERE rodada = ? AND estado = 'pendente'",
                                      (RODADA_INSTAGRAM,))]
    con.close()
    previstas = rolagens_previstas(principal, amostra)
    ate = ate or fim_da_janela()
    if not fila:
        aviso(f"Os {len(amostra)} perfis já estão lidos até {INICIO:%m/%Y} (ou até onde deu, os grandes).")
        return []
    contas = contas if contas is not None else esperar_contas(espera_min, aviso, dormir)
    if not contas:
        aviso("Nenhuma conta do Instagram livre agora (a volta pode estar rodando).")
        return []
    aviso(f"Instagram: {len(fila)} perfis na fila (~{sum(previstas.get(u, 1) for u in fila)} rolagens), "
          f"{len(contas)} conta(s) até {ate:%d/%m %H:%M}: {', '.join(contas)}.")
    inicio = datetime.now(timezone.utc)
    resultados, bloqueios = [], 0
    with ProcessPoolExecutor(max_workers=len(contas)) as executor:
        futuros = [executor.submit(trabalhador_instagram, conta, previstas, ate.isoformat(),
                                   str(Path(caminho or BANCO)), visivel, i * ESCALONAR_INSTAGRAM, inicio.isoformat())
                   for i, conta in enumerate(contas)]
        for futuro in as_completed(futuros):
            resultado = futuro.result()
            resultados.append(resultado)
            aviso(f"[{resultado['conta']}] terminou: {resultado}")
            bloqueios += bool(resultado.get("bloqueio"))
            if bloqueios == 2:  # como na vigia: duas contas barradas param as outras
                vigia.pedir_parada("histórico do Instagram: duas contas barradas pelo Instagram")
    return resultados


# --- Leitura das bases baixadas ------------------------------------------------------------------------
# Os arquivos da ANEEL têm até ~4 GB descompactados por ano: as linhas são filtradas pelos bytes (o "TO" entre aspas)
# antes de virar CSV, e só o que é da Energisa Tocantins segue.

def _linhas(arquivo: Path, marcas: tuple[bytes, ...], sem_repetidas: bool = False):
    """(cabeçalho, linhas decodificadas que têm alguma das marcas) de um CSV com ';', dentro ou fora de um .zip. Com
    `sem_repetidas`, a linha idêntica a uma já lida fica de fora (as manifestações da ANEEL vêm todas em dobro)."""
    def ler_de(f):
        cabecalho = next(csv.reader([f.readline().decode("utf-8-sig")], delimiter=";"))
        yield cabecalho
        vistas: set[bytes] = set()
        for linha in f:
            if any(m in linha for m in marcas):
                if sem_repetidas:
                    if linha in vistas:
                        continue
                    vistas.add(linha)
                yield next(csv.reader([linha.decode("utf-8-sig", "replace")], delimiter=";"))
    if arquivo.suffix.lower() == ".zip":
        with zipfile.ZipFile(arquivo) as z, z.open(z.infolist()[0]) as f:
            yield from ler_de(f)
    else:
        with open(arquivo, "rb") as f:
            yield from ler_de(f)


def legivel(arquivo: Path) -> Path:
    """O arquivo que dá para ler: o .zip comum como está; o que o zipfile não abre vira CSV em extraidos/. O
    consumidor.gov.br já publicou um .7z dentro do .zip (mai/2026, que o tar do Windows abre) e um .zip em Deflate64
    (jun/2026, que só o descompactador do Windows abre)."""
    if arquivo.suffix.lower() != ".zip":
        return arquivo
    with zipfile.ZipFile(arquivo) as z:
        membro = z.infolist()[0]
        if membro.filename.lower().endswith(".csv") and membro.compress_type in (zipfile.ZIP_STORED,
                                                                                zipfile.ZIP_DEFLATED):
            return arquivo
        pasta = arquivo.parent / "extraidos"
        destino = pasta / (Path(membro.filename).stem + ".csv")
        if destino.exists() and destino.stat().st_size > 0:
            return destino
        pasta.mkdir(parents=True, exist_ok=True)
        if membro.filename.lower().endswith(".7z") and membro.compress_type == zipfile.ZIP_DEFLATED:
            z.extract(membro, pasta)
            subprocess.run([r"C:\Windows\System32\tar.exe", "-xf", membro.filename], cwd=pasta, check=True,
                           capture_output=True, timeout=900)
            return destino
    # O CopyHere volta antes de terminar: espera o arquivo chegar ao tamanho dele (até 30 min).
    comando = ("$s = New-Object -ComObject Shell.Application; "
               f"$s.NameSpace('{pasta}').CopyHere($s.NameSpace('{arquivo}').Items(), 0x14); "
               f"$fim = (Get-Date).AddMinutes(30); while ((Get-Date) -lt $fim -and -not ((Test-Path '{destino}') "
               f"-and (Get-Item '{destino}').Length -ge {membro.file_size})) {{ Start-Sleep -Seconds 1 }}")
    destino.unlink(missing_ok=True)
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", comando], check=True, capture_output=True,
                   timeout=1800)
    return destino


def _registros(arquivo: Path, marcas: tuple[bytes, ...], sem_repetidas: bool = False):
    linhas = _linhas(arquivo, marcas, sem_repetidas)
    cabecalho = next(linhas)
    for valores in linhas:
        yield dict(zip(cabecalho, valores))


def _numero(texto) -> float | None:
    texto = str(texto or "").strip().replace(".", "").replace(",", ".") if "," in str(texto or "") else str(texto or "")
    try:
        return float(texto)
    except ValueError:
        return None


def data_iso(valor: str | None, padrao: str | None = None) -> str | None:
    """A data em AAAA-MM-DD: aceita ISO, dd/mm/aaaa e o número de série do Excel (o consumidor.gov.br já publicou os
    três). Sem data legível, o `padrao` (o mês do arquivo)."""
    texto = (valor or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", texto):
        return texto[:10]
    if achada := re.fullmatch(r"(\d{2})/(\d{2})/(\d{4}).*", texto):
        return f"{achada[3]}-{achada[2]}-{achada[1]}"
    if re.fullmatch(r"\d{5}", texto):
        return (date(1899, 12, 30) + timedelta(days=int(texto))).isoformat()
    return padrao


def ler_consumidor(arquivos: list[Path]) -> list[dict]:
    """As reclamações finalizadas no consumidor.gov.br de consumidores do TO contra a Energisa."""
    saida = []
    for arquivo in arquivos:
        mes = re.search(r"(\d{4}-\d{2})", arquivo.name)
        for r in _registros(arquivo, (b"nergisa", b"NERGISA")):
            # Morador do TO reclamando da Energisa de outro estado (MT, MS, RO) fica de fora.
            if r.get("UF") != "TO" or "energisa tocantins" not in (r.get("Nome Fantasia") or "").lower():
                continue
            saida.append({"data": data_iso(r.get("Data Finalização"), f"{mes[1]}-01" if mes else None),
                          "cidade": r.get("Cidade"),
                          "empresa": r.get("Nome Fantasia"), "assunto": r.get("Assunto"),
                          "grupo": r.get("Grupo Problema"), "problema": r.get("Problema"),
                          "respondida": r.get("Respondida"), "situacao": r.get("Situação"),
                          "avaliacao": r.get("Avaliação Reclamação"), "nota": _numero(r.get("Nota do Consumidor")),
                          "dias_resposta": _numero(r.get("Tempo Resposta"))})
    return saida


def _mes(ano, mes) -> str | None:
    try:
        return f"{int(ano)}-{int(mes):02d}" if 1 <= int(mes) <= 12 else None
    except (TypeError, ValueError):
        return None


def contar_consumidor_to(arquivos: list[Path]) -> list[dict]:
    """Todas as reclamações finalizadas de consumidores do TO no consumidor.gov.br, por mês (o mês do arquivo): a base
    da parte da Energisa, porque a plataforma cresce e o volume sozinho engana."""
    saida = []
    for arquivo in arquivos:
        mes = re.search(r"(\d{4}-\d{2})", arquivo.name)
        n = sum(1 for r in _registros(arquivo, (b";TO;",)) if r.get("UF") == "TO")
        if mes:
            saida.append({"mes": mes[1], "reclamacoes_to": n})
    return saida


def ler_ouvidoria_nacional(arquivos: list[Path]) -> list[dict]:
    """As reclamações na ouvidoria da ANEEL de todas as distribuidoras, por ano: a comparação com o país."""
    soma: Counter = Counter()
    for arquivo in arquivos:
        for r in _registros(arquivo, (b'"Reclama',)):
            if r.get("NomCategoria") != "Reclamações":
                continue
            chave = ((r.get("DtCriacao") or "")[:4], (r.get("SigAgente") or "").strip())
            n = int(_numero(r.get("NumQtdReclamacoesDia")) or 1)
            soma[chave + ("reclamacoes",)] += n
            if r.get("NomDecisao") == "Procedente":
                soma[chave + ("procedentes",)] += n
    linhas: dict[tuple, dict] = {}
    for (ano, agente, campo), n in soma.items():
        linhas.setdefault((ano, agente), {"ano": ano, "agente": agente, "reclamacoes": 0, "procedentes": 0})[campo] = n
    return [linhas[k] for k in sorted(linhas)]


def consumidores_por_distribuidora(arquivo: Path) -> list[dict]:
    """Os consumidores de cada distribuidora (a soma do NumCon dos conjuntos) no último mês de cada ano da base. Cada
    conjunto conta uma vez: a base traz as linhas em dobro."""
    por_conjunto: dict[tuple, float] = {}
    for r in _registros(arquivo, (b'"NumCon"',)):
        mes = _mes(r.get("AnoIndice"), r.get("NumPeriodoIndice"))
        if r.get("SigIndicador") == "NumCon" and mes:
            chave = (mes, (r.get("SigAgente") or "").strip(), r.get("IdeConjUndConsumidoras"))
            por_conjunto[chave] = _numero(r.get("VlrIndiceEnviado")) or 0
    soma: Counter = Counter()
    for (mes, agente, _), n in por_conjunto.items():
        soma[(mes, agente)] += n
    ultimo: dict[tuple, tuple] = {}
    for (mes, agente), n in soma.items():
        chave = (mes[:4], agente)
        if chave not in ultimo or mes > ultimo[chave][0]:
            ultimo[chave] = (mes, n)
    return [{"ano": ano, "agente": agente, "mes": mes, "consumidores": int(n)}
            for (ano, agente), (mes, n) in sorted(ultimo.items())]


def ler_manifestacoes(arquivos: list[Path]) -> list[dict]:
    """As manifestações nos canais da própria distribuidora (nível 1, o atendimento; nível 2, a ouvidoria dela),
    somadas por mês, canal, tipo e município."""
    soma: dict[tuple, Counter] = {}
    for arquivo in arquivos:
        for r in _registros(arquivo, (b'"TO"',), sem_repetidas=True):
            if r.get("SigUF") != "TO" or "energisa" not in (r.get("SigAgente") or "").lower():
                continue
            mes = _mes(r.get("AnoCompetencia"), r.get("MesCompetencia"))
            if not mes:
                continue
            chave = (mes, r.get("NomCanalManifestacao"), r.get("CodTipoManifestacao"), r.get("DscManifestacao"),
                     r.get("NomMunicipio"))
            soma.setdefault(chave, Counter()).update({
                "recebidas": int(_numero(r.get("QtdManifestacoesRecebidas")) or 0),
                "procedentes": int(_numero(r.get("QtdManifestacoesProcedentes")) or 0),
                "improcedentes": int(_numero(r.get("QtdManifestacoesImprocedentes")) or 0)})
    return [{"mes": k[0], "canal": k[1], "codigo_tipo": k[2], "tipo": k[3], "municipio": k[4], **dict(v)}
            for k, v in sorted(soma.items(), key=lambda kv: tuple(str(x) for x in kv[0]))]


def ler_ouvidoria(arquivos: list[Path]) -> list[dict]:
    """As manifestações na ouvidoria da ANEEL sobre a Energisa Tocantins, somadas por mês, categoria, assunto,
    decisão e município."""
    soma: Counter = Counter()
    for arquivo in arquivos:
        for r in _registros(arquivo, (b'"TO"',)):
            if r.get("SigUF") != "TO" or (r.get("SigAgente") or "").strip() != "ETO":
                continue
            chave = ((r.get("DtCriacao") or "")[:7], r.get("NomCategoria"), r.get("NomSubCategoria"),
                     r.get("NomTipologia"), r.get("NomDecisao"), r.get("NomMunicipio"))
            soma[chave] += int(_numero(r.get("NumQtdReclamacoesDia")) or 1)
    return [{"mes": k[0], "categoria": k[1], "subcategoria": k[2], "tipologia": k[3], "decisao": k[4],
             "municipio": k[5], "quantidade": n} for k, n in sorted(soma.items(), key=lambda kv: kv[0])]


def ler_continuidade(arquivo: Path, inicio: date = INICIO) -> list[dict]:
    """DEC e FEC mensais da Energisa Tocantins: a média dos conjuntos ponderada pelos consumidores (NumCon)."""
    por_conjunto: dict[tuple, dict] = {}
    for r in _registros(arquivo, (b'"ETO',)):
        if (r.get("SigAgente") or "").strip() != "ETO" or r.get("SigIndicador") not in ("DEC", "FEC", "NumCon"):
            continue
        mes = _mes(r.get("AnoIndice"), r.get("NumPeriodoIndice"))
        if not mes or mes < f"{inicio.year - 1}-01":
            continue
        por_conjunto.setdefault((mes, r["IdeConjUndConsumidoras"]), {})[r["SigIndicador"]] = _numero(
            r.get("VlrIndiceEnviado"))
    meses_: dict[str, Counter] = {}
    for (mes, _), v in por_conjunto.items():
        consumidores = v.get("NumCon") or 0
        if consumidores and v.get("DEC") is not None and v.get("FEC") is not None:
            meses_.setdefault(mes, Counter()).update({"consumidores": consumidores, "dec_x": v["DEC"] * consumidores,
                                                      "fec_x": v["FEC"] * consumidores})
    return [{"mes": m, "dec": round(c["dec_x"] / c["consumidores"], 3), "fec": round(c["fec_x"] / c["consumidores"], 3),
             "consumidores": int(c["consumidores"])} for m, c in sorted(meses_.items())]


def ler_iasc(arquivo: Path, agente: str = "Energisa Tocantins") -> list[dict]:
    """O IASC de cada ano: o da Energisa Tocantins, a posição dela entre as concessionárias e as médias das
    concessionárias do Norte e do Brasil."""
    linhas = list(_registros(arquivo, (b"",)))
    anos = sorted({int(l["NumAno"]) for l in linhas if (l.get("NumAno") or "").isdigit()})
    saida = []
    for ano in anos:
        do_ano = [l for l in linhas if l.get("NumAno") == str(ano)
                  and "concession" in (l.get("DscClassificacao") or "").lower()]
        valor = lambda l: _numero(l.get("MdaIndicadorSatisfacao"))  # noqa: E731
        nossa = next((l for l in do_ano if (l.get("SigAgente") or "").strip() == agente), None)
        norte = [valor(l) for l in do_ano if "norte" in (l.get("DescricaoCategoria") or "").lower() and valor(l)]
        todas = [valor(l) for l in do_ano if valor(l)]
        if nossa:
            saida.append({"ano": ano, "iasc": round(valor(nossa), 2), "posicao": int(_numero(nossa.get("NumOrdemIASC")) or 0),
                          "concessionarias": len(todas),
                          "media_norte": round(sum(norte) / len(norte), 2) if norte else None,
                          "media_brasil": round(sum(todas) / len(todas), 2) if todas else None,
                          "qualidade": _numero(nossa.get("MdaIndicadorQualidade")),
                          "valor": _numero(nossa.get("MdaIndicadorValor")),
                          "confianca": _numero(nossa.get("MdaIndicadorConfianca")),
                          "fidelidade": _numero(nossa.get("MdaIndicadorFidelidade"))})
    return saida


def ler_trends(pasta: Path | None = None) -> list[dict]:
    """O CSV do Google Trends baixado à mão (data/percepcao/manual/trends*.csv): uma linha por semana (ou mês), uma
    coluna por termo. "<1" vira 0,5."""
    saida = []
    for arquivo in sorted(Path(pasta or MANUAL).glob("trends*.csv")):
        linhas = arquivo.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        inicio_ = next((i for i, l in enumerate(linhas) if re.match(r"^(Semana|Week|Mês|Month|Dia|Day|Tempo|Time)",
                                                                     l, re.I)), None)
        if inicio_ is None:
            continue
        cabecalho = next(csv.reader([linhas[inicio_]]))
        for valores in csv.reader(linhas[inicio_ + 1:]):
            if len(valores) != len(cabecalho) or not re.match(r"\d{4}-\d{2}", valores[0]):
                continue
            for termo, valor in zip(cabecalho[1:], valores[1:]):
                numero = 0.5 if valor.strip() == "<1" else _numero(valor)
                if numero is not None:
                    saida.append({"data": valores[0][:10], "termo": termo.split(":")[0].strip(), "valor": numero})
    return saida


def gravar_csv(linhas: list[dict], caminho: Path) -> Path:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    colunas = list(dict.fromkeys(k for l in linhas for k in l)) or ["vazio"]
    with open(caminho, "w", newline="", encoding="utf-8") as f:
        escritor = csv.DictWriter(f, fieldnames=colunas)
        escritor.writeheader()
        escritor.writerows(linhas)
    return caminho


def ler_csv(caminho: Path) -> list[dict]:
    if not caminho.exists():
        return []
    with open(caminho, encoding="utf-8") as f:
        return list(csv.DictReader(f))


# O que cada base vira em data/percepcao (pequeno: só a Energisa Tocantins, já somado).
SAIDAS = {"consumidor": "consumidor_energisa_to.csv", "consumidor_to": "consumidor_to_total.csv",
          "manifestacoes": "manifestacoes_distribuidora.csv", "ouvidoria": "ouvidoria_aneel.csv",
          "ouvidoria_nacional": "ouvidoria_aneel_nacional.csv", "continuidade": "dec_fec.csv",
          "consumidores": "consumidores_por_distribuidora.csv", "iasc": "iasc.csv", "justica": "justica_tjto.csv"}


def processar_bases(aviso=print, brutos: Path | None = None, refazer: bool = False) -> dict[str, int]:
    """Lê as bases baixadas (baixar_bases) e grava o que é da Energisa Tocantins em data/percepcao. Leva alguns
    minutos (as manifestações têm ~4 GB por ano)."""
    brutos = Path(brutos or BRUTOS)
    aneel, consumidor = brutos / "aneel", brutos / "consumidor"
    mensais = lambda: [legivel(a) for a in sorted(consumidor.glob("finalizadas_*.zip"))]  # noqa: E731
    continuidade = lambda: sorted(aneel.glob("indicadores-continuidade-*.zip"))  # noqa: E731
    leitores = {
        "consumidor": lambda: ler_consumidor(mensais()),
        "consumidor_to": lambda: contar_consumidor_to(mensais()),
        "manifestacoes": lambda: ler_manifestacoes(sorted(aneel.glob("manifestacoes-1-2-niveis-distribuidora-*.zip"))),
        "ouvidoria": lambda: ler_ouvidoria(sorted(aneel.glob("ouvidoria-aneel-*.csv"))),
        "ouvidoria_nacional": lambda: ler_ouvidoria_nacional(sorted(aneel.glob("ouvidoria-aneel-*.csv"))),
        "continuidade": lambda: next((ler_continuidade(a) for a in continuidade()), []),
        "consumidores": lambda: next((consumidores_por_distribuidora(a) for a in continuidade()), []),
        "iasc": lambda: next((ler_iasc(a) for a in aneel.glob("indice-aneel-satisfacao-consumidor.csv")), []),
    }
    feitos = {}
    for chave, ler_ in leitores.items():
        destino = PASTA / SAIDAS[chave]
        if destino.exists() and not refazer:
            feitos[chave] = len(ler_csv(destino))
            continue
        inicio_ = time.monotonic()
        linhas = ler_()
        gravar_csv(linhas, destino)
        feitos[chave] = len(linhas)
        aviso(f"{chave}: {len(linhas)} linhas em {time.monotonic() - inicio_:.0f} s -> {destino.name}")
    return feitos


COLUNAS_RECLAME_AQUI = ["ano", "periodo", "nota_reclame_aqui", "reclamacoes", "respondidas_pct", "voltariam_pct",
                        "solucao_pct", "nota_consumidor"]


def preparar_manuais(pasta: Path | None = None) -> Path:
    """O modelo do Reclame Aqui para preencher (o site bloqueia robôs). O CSV do Trends vai na mesma pasta."""
    pasta = Path(pasta or MANUAL)
    pasta.mkdir(parents=True, exist_ok=True)
    modelo = pasta / "reclameaqui.csv"
    if not modelo.exists():
        with open(modelo, "w", newline="", encoding="utf-8") as f:
            escritor = csv.writer(f)
            escritor.writerow(COLUNAS_RECLAME_AQUI)
            for ano in ANOS:
                escritor.writerow([ano, "ano inteiro" if ano < FIM.year else "até hoje", "", "", "", "", "", ""])
    return modelo


def ler_reclame_aqui(pasta: Path | None = None) -> list[dict]:
    arquivo = Path(pasta or MANUAL) / "reclameaqui.csv"
    if not arquivo.exists():
        return []
    with open(arquivo, encoding="utf-8-sig") as f:
        return [{k: (_numero(v) if k not in ("periodo",) and v else v) for k, v in l.items()}
                for l in csv.DictReader(f) if any((l.get(c) or "").strip() for c in COLUNAS_RECLAME_AQUI[2:])]


def gravar_justica(linhas: list[dict], municipios) -> Path:
    """As ações por mês e órgão julgador, com a comarca (o município do órgão)."""
    return gravar_csv([l | {"comarca": comarca(l.get("orgao"), municipios)} for l in linhas],
                      PASTA / SAIDAS["justica"])


# --- Indicadores -----------------------------------------------------------------------------------------

SQL_IMPRENSA = """
SELECT p.post_id, p.username AS veiculo, c.nome AS nome_veiculo, p.publicado_em, p.legenda AS titulo, p.url,
       x.cita_energisa, x.sentimento, x.tema, x.setor, x.alcance, x.resumo,
       e.sentimento AS sentimento_cena, e.abordagem, e.tier, e.icena, e.faixa, e.porta_voz, e.porta_voz_nome,
       f.fato_id, a.titulo AS fato
FROM posts p
JOIN mencoes x ON x.rede = p.rede AND x.post_id = p.post_id AND x.sobre_energia = 1
LEFT JOIN contas c ON c.rede = p.rede AND c.username = p.username
LEFT JOIN cena e ON e.rede = p.rede AND e.post_id = p.post_id
LEFT JOIN fato_mencao f ON f.rede = p.rede AND f.post_id = p.post_id
LEFT JOIN fatos a ON a.id = f.fato_id
WHERE p.rede = 'web'
ORDER BY p.publicado_em
"""


# Os posts dos perfis da amostra do Instagram, com a leitura da IA quando passaram no filtro de palavras.
SQL_INSTAGRAM = """
SELECT p.post_id, p.username, p.publicado_em, COALESCE(p.curtidas, 0) + COALESCE(p.comentarios, 0) AS interacoes,
       COALESCE(x.sobre_energia, 0) AS sobre_energia, x.sentimento, x.tema, x.cita_energisa, e.icena
FROM posts p
LEFT JOIN mencoes x ON x.rede = p.rede AND x.post_id = p.post_id
LEFT JOIN cena e ON e.rede = p.rede AND e.post_id = p.post_id
WHERE p.rede = 'instagram' AND COALESCE(p.tipo, '') != 'Story'
"""


def _instagram(con, perfis_: list[str] | None = None) -> list[dict]:
    perfis_ = set(perfis_ or perfis_instagram())
    return [dict(l) for l in con.execute(SQL_INSTAGRAM)
            if l["username"] in perfis_ and INICIO.isoformat() <= (l["publicado_em"] or "")[:10] < FIM.isoformat()]


def _linha_instagram(posts: list[dict]) -> dict:
    """Por trimestre: os posts lidos da amostra, as menções sobre energia (também por mil posts, o que desconta o
    ritmo de cada perfil), o tom, o iCena e as interações por menção."""
    energia = [p for p in posts if p["sobre_energia"]]
    return {"posts_instagram": len(posts), "mencoes_instagram": len(energia),
            "mencoes_por_mil_instagram": round(1000 * len(energia) / len(posts), 1) if posts else None,
            "pct_negativas_instagram": _pct(sum(p["sentimento"] == "negativo" for p in energia), len(energia)),
            "icena_instagram": _media(p["icena"] for p in energia if p["icena"] is not None),
            "interacoes_por_mencao_instagram": round(sum(p["interacoes"] for p in energia) / len(energia))
            if energia else None}


def cobertura_instagram(con) -> list[dict]:
    """Até onde cada perfil da amostra foi lido, e se a leitura chegou ao começo do período."""
    completos = {l[0] for l in con.execute("SELECT username FROM historico WHERE rede = 'instagram' AND desde <= ?",
                                           (INICIO.isoformat(),))}
    saida = []
    for username in perfis_instagram():
        n, antigo = con.execute("SELECT COUNT(*), MIN(publicado_em) FROM posts WHERE rede = 'instagram' "
                                "AND username = ? AND publicado_em >= ?", (username, INICIO.isoformat())).fetchone()
        saida.append({"perfil": username, "posts": n, "mais_antigo": (antigo or "")[:10] or None,
                      "completo": username in completos})
    return saida


def trimestres(inicio: date = INICIO, fim: date = FIM) -> list[str]:
    return list(dict.fromkeys(trimestre(de) for de, _ in meses(inicio, fim)))


def _media(valores) -> float | None:
    numeros = [v for v in (_numero(x) if isinstance(x, str) else x for x in valores) if v is not None]
    return round(sum(numeros) / len(numeros), 2) if numeros else None


def _pct(parte: int, todo: int) -> float | None:
    return round(100 * parte / todo, 1) if todo else None


def _por(linhas: list[dict], chave) -> dict[str, list[dict]]:
    grupos: dict[str, list[dict]] = {}
    for l in linhas:
        k = chave(l)
        if k:
            grupos.setdefault(k, []).append(l)
    return grupos


def _ibge(nome: str | None, municipios) -> int | None:
    return mun.casar_nome(nome, municipios) if nome else None


def indicadores(con, pasta: Path | None = None, principal: Path | None = None) -> dict:
    """Junta as lentes: a série por trimestre, os números por ano (IASC e Reclame Aqui), os municípios, a linha do
    tempo e o retrato atual do InstaVisão. Grava data/percepcao/percepcao_3anos.xlsx e .json (fora do git)."""
    pasta = Path(pasta or PASTA)
    municipios = mun.carregar(con)
    imprensa = [dict(l) for l in con.execute(SQL_IMPRENSA)
                if INICIO.isoformat() <= (l["publicado_em"] or "")[:10] < FIM.isoformat()]
    consumidor = ler_csv(pasta / SAIDAS["consumidor"])
    manifestacoes = ler_csv(pasta / SAIDAS["manifestacoes"])
    ouvidoria = ler_csv(pasta / SAIDAS["ouvidoria"])
    justica = ler_csv(pasta / SAIDAS["justica"])
    continuidade = ler_csv(pasta / SAIDAS["continuidade"])
    trends = ler_trends(pasta / "manual")
    soma = lambda linhas, campo: sum(int(_numero(l.get(campo)) or 0) for l in linhas)  # noqa: E731
    # Nos canais da distribuidora, reclamação é a tipologia que a distribuidora julga procedente ou não; o resto são
    # pedidos de serviço (segunda via, religação), que não dizem nada da percepção.
    reclamacao = {m["codigo_tipo"] for m in manifestacoes
                  if (_numero(m.get("procedentes")) or 0) + (_numero(m.get("improcedentes")) or 0) > 0}
    total_to = _por(ler_csv(pasta / SAIDAS["consumidor_to"]), lambda l: trimestre(f"{l['mes']}-01"))

    serie = []
    grupos = {
        "imprensa": _por(imprensa, lambda l: trimestre(l["publicado_em"])),
        "consumidor": _por(consumidor, lambda l: trimestre(l.get("data"))),
        "manifestacoes": _por(manifestacoes, lambda l: trimestre(f"{l['mes']}-01")),
        "ouvidoria": _por(ouvidoria, lambda l: trimestre(f"{l['mes']}-01")),
        "justica": _por(justica, lambda l: trimestre(f"{l['mes']}-01")),
        "continuidade": _por(continuidade, lambda l: trimestre(f"{l['mes']}-01")),
        "trends": _por(trends, lambda l: trimestre(l.get("data"))),
        "instagram": _por(_instagram(con), lambda l: trimestre(l["publicado_em"])),
    }
    for t in trimestres():
        imp = grupos["imprensa"].get(t, [])
        cons = grupos["consumidor"].get(t, [])
        avaliadas = [c for c in cons if c.get("avaliacao") in ("Resolvida", "Não Resolvida")]
        ouv = grupos["ouvidoria"].get(t, [])
        cont = grupos["continuidade"].get(t, [])
        man = grupos["manifestacoes"].get(t, [])
        linha = {
            "trimestre": t,
            "materias": len(imp),
            "noticias": len({l["fato_id"] or l["post_id"] for l in imp}),
            "pct_negativas": _pct(sum(l["sentimento"] == "negativo" for l in imp), len(imp)),
            "pct_positivas": _pct(sum(l["sentimento"] == "positivo" for l in imp), len(imp)),
            "icena": _media(l["icena"] for l in imp if l["icena"] is not None),
            "tema_principal": Counter(l["tema"] for l in imp).most_common(1)[0][0] if imp else None,
            "reclamacoes_consumidor_gov": len(cons),
            "pct_resolvidas_consumidor_gov": _pct(sum(c["avaliacao"] == "Resolvida" for c in avaliadas),
                                                  len(avaliadas)),
            "nota_consumidor_gov": _media(c.get("nota") for c in cons),
            "pct_energisa_no_consumidor_gov_to": _pct(len(cons), soma(total_to.get(t, []), "reclamacoes_to")),
            "reclamacoes_distribuidora": soma([m for m in man if m["codigo_tipo"] in reclamacao], "recebidas"),
            "procedentes_distribuidora": soma(man, "procedentes"),
            "reclamacoes_ouvidoria_aneel": soma([o for o in ouv if o.get("categoria") == "Reclamações"],
                                                "quantidade"),
            "procedentes_ouvidoria_aneel": soma([o for o in ouv if o.get("decisao") == "Procedente"], "quantidade"),
            "acoes_justica": soma(grupos["justica"].get(t, []), "acoes"),
            "dec_horas": round(sum(_numero(c["dec"]) or 0 for c in cont), 2) if cont else None,
            "fec_vezes": round(sum(_numero(c["fec"]) or 0 for c in cont), 2) if cont else None,
        }
        for termo, valores in _por(grupos["trends"].get(t, []), lambda l: l["termo"]).items():
            linha[f"trends_{termo}"] = _media(v["valor"] for v in valores)
        linha.update(_linha_instagram(grupos["instagram"].get(t, [])))
        serie.append(linha)

    anos = {}
    for a in ler_csv(pasta / SAIDAS["iasc"]):
        ano = int(_numero(a["ano"]))
        anos[ano] = {k: _numero(v) if v not in (None, "") else None for k, v in a.items()} | {"ano": ano}
    for r in ler_reclame_aqui(pasta / "manual"):
        anos.setdefault(int(r["ano"]), {"ano": int(r["ano"])}).update(
            {f"reclame_aqui_{k}": v for k, v in r.items() if k != "ano"})
    for linha in continuidade:
        ano = int(linha["mes"][:4])
        if ano in anos:
            anos[ano]["dec_ano"] = round(anos[ano].get("dec_ano", 0) + (_numero(linha["dec"]) or 0), 2)
            anos[ano]["fec_ano"] = round(anos[ano].get("fec_ano", 0) + (_numero(linha["fec"]) or 0), 2)
    for ano, dados in _ouvidoria_por_consumidor(ler_csv(pasta / SAIDAS["ouvidoria_nacional"]),
                                                ler_csv(pasta / SAIDAS["consumidores"])).items():
        anos.setdefault(ano, {"ano": ano}).update(dados)

    resultado = {"serie": serie, "anos": [anos[a] for a in sorted(anos)],
                 "municipios": _municipios(con, municipios, imprensa, consumidor, manifestacoes, ouvidoria, justica),
                 "eventos": _eventos(imprensa, continuidade, trends),
                 "retrato_atual": retrato_atual(principal),
                 "instagram": {"perfis": cobertura_instagram(con),
                               "temas": dict(Counter(p["tema"] for p in _instagram(con) if p["sobre_energia"]))},
                 "totais": {"materias": len(imprensa), "reclamacoes_consumidor_gov": len(consumidor),
                            "acoes_justica": soma(justica, "acoes")}}
    _gravar_planilha(resultado, imprensa, pasta / "percepcao_3anos.xlsx")
    (pasta / "percepcao_3anos.json").write_text(json.dumps(resultado, ensure_ascii=False, indent=1, default=str),
                                                encoding="utf-8")
    return resultado


CONSUMIDORES_MINIMO = 100_000  # na comparação da ouvidoria, só distribuidoras desse porte para cima


def _ouvidoria_por_consumidor(nacional: list[dict], consumidores: list[dict], agente: str = "ETO") -> dict[int, dict]:
    """Por ano: as reclamações na ouvidoria da ANEEL por 10 mil consumidores, da Energisa Tocantins e do país, e a
    posição dela entre as distribuidoras de 100 mil consumidores ou mais (1ª = a com menos reclamações)."""
    saida = {}
    for ano in sorted({l["ano"] for l in nacional}):
        base = {c["agente"]: _numero(c["consumidores"]) or 0 for c in consumidores if c["ano"] == ano}
        queixas = {l["agente"]: _numero(l["reclamacoes"]) or 0 for l in nacional if l["ano"] == ano}
        comuns = [a for a in queixas if base.get(a)]
        if agente not in comuns:
            continue
        taxa = {a: 10_000 * queixas[a] / base[a] for a in comuns if base[a] >= CONSUMIDORES_MINIMO}
        ordem = sorted(taxa, key=taxa.get)
        saida[int(ano)] = {
            "ouvidoria_eto_por_10mil": round(10_000 * queixas[agente] / base[agente], 2),
            "ouvidoria_brasil_por_10mil": round(10_000 * sum(queixas[a] for a in comuns) / sum(base[a] for a in comuns), 2),
            "posicao_ouvidoria": ordem.index(agente) + 1 if agente in taxa else None,
            "distribuidoras_comparadas": len(taxa), "consumidores_eto": int(base[agente])}
    return saida


def _municipios(con, municipios, imprensa, consumidor, manifestacoes, ouvidoria, justica) -> list[dict]:
    """Por município: as reclamações (consumidor.gov.br, distribuidora e ouvidoria da ANEEL), as ações e as matérias
    negativas, também por 10 mil habitantes."""
    porte = {m["ibge_id"]: m for m in municipios}
    contagem: dict[int, Counter] = {}

    def somar(ibge, campo, n=1):
        if ibge:
            contagem.setdefault(ibge, Counter())[campo] += n

    for c in consumidor:
        somar(_ibge(c.get("cidade"), municipios), "consumidor_gov")
    for m in manifestacoes:
        somar(_ibge(m.get("municipio"), municipios), "procedentes_distribuidora", int(_numero(m.get("procedentes")) or 0))
    for o in ouvidoria:
        if o.get("categoria") == "Reclamações":
            somar(_ibge(o.get("municipio"), municipios), "ouvidoria_aneel", int(_numero(o.get("quantidade")) or 0))
    for j in justica:
        somar(_ibge(j.get("comarca"), municipios), "acoes_justica", int(_numero(j.get("acoes")) or 0))
    negativas = {l["post_id"] for l in imprensa if l["sentimento"] == "negativo"}
    for post_id, ibge in con.execute("SELECT post_id, ibge_id FROM mencao_municipio WHERE rede = 'web'"):
        if post_id in negativas:
            somar(ibge, "materias_negativas")
    saida = []
    for ibge, c in contagem.items():
        habitantes = (porte.get(ibge) or {}).get("populacao") or 0
        linha = {"municipio": (porte.get(ibge) or {}).get("nome"), "ibge": ibge, "populacao": habitantes, **dict(c)}
        reclamacoes = c["consumidor_gov"] + c["ouvidoria_aneel"]
        linha["reclamacoes_por_10mil"] = round(10_000 * reclamacoes / habitantes, 2) if habitantes else None
        linha["acoes_por_10mil"] = round(10_000 * c["acoes_justica"] / habitantes, 2) if habitantes else None
        saida.append(linha)
    return sorted(saida, key=lambda l: -(l["populacao"] or 0))


def _eventos(imprensa, continuidade, trends) -> list[dict]:
    """A linha do tempo: em cada trimestre, as notícias com mais matérias e a negativa mais repetida; os meses de pior
    DEC; as semanas de pico no Google Trends."""
    eventos = []
    for t, linhas in _por(imprensa, lambda l: trimestre(l["publicado_em"])).items():
        noticias_ = _por(linhas, lambda l: str(l["fato_id"] or l["post_id"]))
        ordem = sorted(noticias_.values(), key=lambda g: (-len(g), g[0]["publicado_em"]))
        escolhidas = ordem[:2] + [g for g in ordem if g[0]["sentimento"] == "negativo"][:1]
        for g in list({id(g): g for g in escolhidas}.values()):
            eventos.append({"trimestre": t, "data": g[0]["publicado_em"][:10], "tipo": "imprensa",
                            "titulo": g[0]["fato"] or g[0]["resumo"] or g[0]["titulo"], "materias": len(g),
                            "sentimento": Counter(l["sentimento"] for l in g).most_common(1)[0][0],
                            "tema": g[0]["tema"]})
    for c in sorted(continuidade, key=lambda c: -(_numero(c["dec"]) or 0))[:4]:
        if INICIO.isoformat()[:7] <= c["mes"] < FIM.isoformat()[:7]:
            eventos.append({"trimestre": trimestre(f"{c['mes']}-01"), "data": f"{c['mes']}-01", "tipo": "DEC alto",
                            "titulo": f"DEC de {c['dec']} h no mês", "materias": None, "sentimento": None, "tema": None})
    for termo, linhas in _por(trends, lambda l: l["termo"]).items():
        for l in sorted(linhas, key=lambda l: -l["valor"])[:3]:
            eventos.append({"trimestre": trimestre(l["data"]), "data": l["data"], "tipo": "pico de busca",
                            "titulo": f"{termo}: {l['valor']:g} no Google Trends", "materias": None,
                            "sentimento": None, "tema": None})
    return sorted(eventos, key=lambda e: e["data"])


def retrato_atual(principal: Path | None = None, desde: str = "2026-08-01") -> dict:
    """O que o InstaVisão viu desde que começou (ago/2026): as menções por rede e sentimento, o CENA, os temas e o tom
    dos comentários. O banco do InstaVisão é aberto só para leitura."""
    caminho = Path(principal or config.DB_PATH)
    if not caminho.exists():
        return {}
    con = db.conectar_leitura(caminho)
    try:
        mencoes_ = [dict(l) for l in con.execute(
            "SELECT p.rede, p.tipo, x.sentimento, x.tema, x.cita_energisa FROM mencoes x JOIN posts p ON p.rede = x.rede "
            "AND p.post_id = x.post_id WHERE x.sobre_energia = 1 AND p.publicado_em >= ? "
            "AND p.username NOT LIKE '%energisa%'", (desde,))]
        notas = [l[0] for l in con.execute("SELECT icena FROM cena WHERE icena IS NOT NULL")]
        comentarios = dict(con.execute("SELECT sentimento, COUNT(*) FROM comentario_analise GROUP BY sentimento"))
    finally:
        con.close()
    return {"desde": desde, "mencoes": len(mencoes_), "citam_energisa": sum(m["cita_energisa"] or 0 for m in mencoes_),
            "por_rede": dict(Counter(m["rede"] for m in mencoes_)),
            "por_sentimento": dict(Counter(m["sentimento"] for m in mencoes_)),
            "temas": dict(Counter(m["tema"] for m in mencoes_).most_common(6)),
            "icena": round(sum(notas) / len(notas), 1) if notas else None, "avaliadas_cena": len(notas),
            "comentarios": comentarios}


def _gravar_planilha(resultado: dict, imprensa: list[dict], caminho: Path) -> Path:
    import pandas as pd

    caminho.parent.mkdir(parents=True, exist_ok=True)
    retrato = resultado["retrato_atual"]
    with pd.ExcelWriter(caminho, engine="openpyxl") as escritor:
        pd.DataFrame(resultado["serie"]).to_excel(escritor, sheet_name="Trimestres", index=False)
        pd.DataFrame(resultado["anos"]).to_excel(escritor, sheet_name="Anos", index=False)
        pd.DataFrame(resultado["municipios"]).to_excel(escritor, sheet_name="Municípios", index=False)
        pd.DataFrame(resultado["eventos"]).to_excel(escritor, sheet_name="Eventos", index=False)
        pd.DataFrame(imprensa).to_excel(escritor, sheet_name="Matérias", index=False)
        pd.DataFrame([{"medida": k, "valor": json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v}
                      for k, v in retrato.items()]).to_excel(escritor, sheet_name="Retrato atual", index=False)
    return caminho


def custo_da_analise(n: int) -> float:
    """Menção (US$ 0,0004), CENA (0,0006, no máximo uma por matéria) e a mesma notícia (~0,0001)."""
    return n * (mencoes.CUSTO_POR_POST + cena.CUSTO_POR_MENCAO + 0.0001)


class Caro(RuntimeError):
    pass


def analisar(con, cliente, teto_usd: float = TETO_USD, aviso=print, modelo: str = config.MODELO) -> dict:
    """A régua do InstaVisão no passado: a análise das menções (tema, setor, sentimento), o CENA das que citam a Energisa e
    a consolidação da mesma notícia. Para antes de chamar a IA se o custo estimado passar do teto. Entram as matérias
    (Google Notícias e sites) e os posts da amostra do Instagram que passam no filtro de palavras do InstaVisão."""
    materias, instagram = noticias.candidatos(con), mencoes.candidatos(con)
    posts = materias + instagram
    estimativa = custo_da_analise(len(posts))
    if estimativa > teto_usd:
        raise Caro(f"{len(materias)} matérias e {len(instagram)} posts custariam ~US$ {estimativa:.2f}, acima do teto "
                   f"de US$ {teto_usd:.2f}.")
    resumo = {"materias": len(materias), "posts_instagram": len(instagram), "estimativa_usd": round(estimativa, 2)}
    if posts:
        resumo["mencoes"] = mencoes.analisar(con, cliente, posts, modelo, aviso=aviso)
    itens = cena.escopo(con)
    if itens:
        resumo["cena"] = cena.classificar(con, cliente, itens, modelo, aviso=aviso)
    resumo["notas"] = cena.calcular(con)
    resumo["mesma_noticia"] = dict(fatos.consolidar_tudo(con, cliente, "percepcao", esperar=0) or {})
    return resumo
