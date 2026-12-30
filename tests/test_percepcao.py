"""Percepção da marca em 3 anos (percepcao.py): o banco à parte, a imprensa do passado pelo Google Notícias, o DataJud
e a análise com teto de custo. Nada de rede: os pedidos são falsos e o cache fica no tmp_path."""
import json
import urllib.error
from datetime import date

import pytest

from datetime import datetime, timedelta, timezone

from instavisao import db, mencoes, noticias, paralelo, percepcao

from conftest import analise, conta, deepseek_falso, post, resposta_deepseek


@pytest.fixture(autouse=True)
def pastas(tmp_path, monkeypatch):
    monkeypatch.setattr(percepcao, "PASTA", tmp_path / "percepcao")
    monkeypatch.setattr(percepcao, "CACHE", tmp_path / "percepcao" / "cache")
    monkeypatch.setattr(percepcao, "BRUTOS", tmp_path / "brutos")


def rss(itens) -> bytes:
    """O RSS do Google Notícias com os itens (id, título, domínio, data)."""
    corpo = "".join(
        f"<item><title>{t} - {d}</title><link>https://news.google.com/rss/articles/{i}</link><guid>{i}</guid>"
        f"<pubDate>{p}</pubDate><source url=\"https://{d}\">{d}</source></item>" for i, t, d, p in itens)
    return f"<rss><channel>{corpo}</channel></rss>".encode()


def test_janelas_trimestres_e_endereco_com_periodo():
    assert percepcao.meses(date(2023, 11, 1), date(2024, 2, 1)) == [
        (date(2023, 11, 1), date(2023, 12, 1)), (date(2023, 12, 1), date(2024, 1, 1)), (date(2024, 1, 1), date(2024, 2, 1))]
    assert percepcao.dividir(date(2024, 3, 1), date(2024, 4, 1)) == [
        (date(2024, 3, 1), date(2024, 3, 16)), (date(2024, 3, 16), date(2024, 4, 1))]
    assert [percepcao.trimestre(d) for d in ("2023-11-30T10:00:00Z", "2024-03-31", "2024-04-01", None)] == [
        "2023T4", "2024T1", "2024T2", None]
    url = noticias.endereco('"Energisa" Tocantins', None, "2024-03-01", "2024-04-01")
    assert "after%3A2024-03-01+before%3A2024-04-01" in url and "when" not in url
    assert "when%3A3d" in noticias.endereco("x", 3)  # a busca do InstaVisão ao vivo não muda


def test_ingerir_sem_exigir_o_to_no_titulo(con, municipios):
    itens = [{"id": "a", "titulo": "Energisa abre 50 vagas", "veiculo": "Portal", "dominio": "portal.com.br",
              "site": "https://portal.com.br", "link": "https://x/a", "publicado_em": "2024-03-01T10:00:00Z"},
             {"id": "b", "titulo": "Energisa MT reajusta a tarifa", "veiculo": "MT", "dominio": "mt.com.br",
              "site": "https://mt.com.br", "link": "https://x/b", "publicado_em": "2024-03-01T10:00:00Z"}]
    assert noticias.ingerir(con, itens, municipios)["fora_do_to"] == 2  # o InstaVisão ao vivo exige o TO no título
    resumo = noticias.ingerir(con, itens, municipios, exigir_to=False)
    assert (resumo["novas"], resumo["fora_do_to"]) == (1, 1)  # outra distribuidora continua fora


def test_banco_a_parte_com_as_referencias_do_radar(tmp_path, municipios, con):
    principal = tmp_path / "radar.db"
    origem = db.conectar(principal)
    db.upsert_conta(origem, {"username": "portalto", "nome": "Portal TO", "seguidores": 90_000, "origem": "busca"})
    db.upsert_conta(origem, {"username": "portal.com.br", "nome": "Portal", "origem": "google_noticias"}, rede="web")
    origem.commit()
    origem.close()
    historico = percepcao.abrir(tmp_path / "historico.db", principal)
    assert historico.execute("SELECT COUNT(*) FROM municipios").fetchone()[0] == 139
    assert {tuple(l) for l in historico.execute("SELECT rede, username FROM contas")} == {
        ("instagram", "portalto"), ("web", "portal.com.br")}
    assert historico.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0  # nada do InstaVisão ao vivo


def test_sites_pela_busca_do_wordpress_com_cache(con, municipios, tmp_path, monkeypatch):
    principal = tmp_path / "radar.db"
    db.conectar(principal).close()
    monkeypatch.setattr(percepcao.sites, "base_candidata", lambda _: {
        "a.com.br": {"nome": "A", "escopo": "to"}, "b.com.br": {"nome": "B", "escopo": "to"}})
    monkeypatch.setattr(percepcao, "POR_PAGINA_WP", 2)
    db.upsert_conta(con, {"username": "a.com.br", "nome": "A", "origem": "google_noticias"}, rede="web")
    con.execute("INSERT INTO posts (rede, post_id, username, url, tipo, publicado_em, legenda, medido_em) VALUES "
                "('web', 'g1', 'a.com.br', 'https://news/g1', 'Materia', '2024-03-05T10:00:00Z', "
                "'Energisa corta energia no centro', 'x')")
    materia = lambda n, titulo: {"id": n, "date_gmt": "2024-03-05T10:00:00", "link": f"https://a.com.br/{n}",  # noqa: E731
                                 "title": {"rendered": titulo}, "excerpt": {"rendered": "<p>Falta de energia.</p>"}}
    paginas = {1: [materia(1, "Energisa corta energia no centro"), materia(2, "Bairro sem energia em Palmas")],
               2: [materia(3, "Energisa anuncia obra em Gurupi")]}
    pedidos = []

    def baixar(url):
        pedidos.append(url)
        if url.startswith("https://b.com.br"):
            return b"<html>sem API</html>"
        assert "search=energisa" in url and "after=2023-10-01T00:00:00" in url
        return json.dumps(paginas[int(url.split("&page=")[1].split("&")[0])]).encode()

    resumo = percepcao.coletar_sites(con, principal, aviso=lambda _: None, baixar_=baixar, dormir=lambda _: None)
    assert (resumo["com_api"], resumo["sem_api"], resumo["achadas"]) == (1, 1, 3)
    assert (resumo["novas"], resumo["repetidas"]) == (2, 1)  # a do Google Notícias não entra de novo
    assert {l[0] for l in con.execute("SELECT post_id FROM posts WHERE rede = 'web'")} == {
        "g1", "https://a.com.br/2", "https://a.com.br/3"}
    pedidos.clear()
    percepcao.coletar_sites(con, principal, aviso=lambda _: None, baixar_=baixar, dormir=lambda _: None)
    assert all(p.startswith("https://b.com.br") for p in pedidos)  # o site com API vem do cache


def test_fim_da_janela_antes_da_proxima_volta():
    fuso = timezone(timedelta(hours=-3))
    assert percepcao.fim_da_janela(datetime(2026, 11, 21, 10, 28, tzinfo=fuso)) == \
        datetime(2026, 11, 21, 18, 40, tzinfo=fuso)
    assert percepcao.fim_da_janela(datetime(2026, 11, 21, 19, 30, tzinfo=fuso)) == \
        datetime(2026, 11, 22, 6, 40, tzinfo=fuso)


class ColetorDePaginas:
    """Faz o papel do Navegador.posts: entrega as páginas do perfil e avança o relógio a cada uma."""

    def __init__(self, paginas: dict[str, list[list[dict]]], agora: list[datetime], passo: dict[str, float]):
        self.paginas, self.agora, self.passo, self.lidos = paginas, agora, passo, []

    def posts(self, username, desde, ao_ler=None):
        for pagina in self.paginas[username]:
            self.agora[0] += timedelta(seconds=self.passo[username])
            self.lidos.append(username)
            if ao_ler(pagina) is False:
                return


def test_instagram_le_o_maior_perfil_que_cabe_e_retoma_o_interrompido(con):
    t0 = datetime(2026, 11, 21, 13, 0, tzinfo=timezone.utc)
    agora = [t0]
    for u in ("p1", "p2"):
        db.upsert_conta(con, {"username": u, "nome": u, "origem": "busca"})
    paralelo.preparar(con, percepcao.RODADA_INSTAGRAM, ["p1", "p2"])
    paginas = {"p1": [[post(1, codigo="a1"), post(400, codigo="a2")], [post(700, codigo="a3")]],
               "p2": [[post(2, codigo="b1")], [post(300, codigo="b2")], [post(800, codigo="b3")]]}
    coletor = ColetorDePaginas(paginas, agora, {"p1": 60, "p2": 200})
    previstas = {"p1": 2, "p2": 5}  # a 60 por hora, com a folga: 138 s e 345 s
    # Janela de 5 min: o p2 não cabe; o p1 cabe, é lido até o fim e fica registrado.
    resumo = percepcao.processar_instagram(con, coletor, "c1", previstas, t0 + timedelta(seconds=300),
                                           aviso=lambda _: None, relogio=lambda: agora[0])
    assert (resumo["perfis"], resumo["posts"], coletor.lidos) == (1, 3, ["p1", "p1"])
    assert tuple(con.execute("SELECT desde, n_posts FROM historico WHERE username = 'p1'").fetchone()) == \
        ("2023-10-01", 3)
    # Outra janela: o p2 cabe pela previsão, mas o prazo acaba no meio; o lido fica gravado e ele volta para a fila.
    resumo = percepcao.processar_instagram(con, coletor, "c1", previstas, agora[0] + timedelta(seconds=400),
                                           aviso=lambda _: None, relogio=lambda: agora[0])
    assert (resumo["perfis"], resumo["posts"]) == (0, 2)
    assert con.execute("SELECT COUNT(*) FROM posts WHERE username = 'p2'").fetchone()[0] == 2
    assert con.execute("SELECT 1 FROM historico WHERE username = 'p2'").fetchone() is None
    assert dict(con.execute("SELECT username, estado FROM tarefas")) == {"p1": "feita", "p2": "pendente"}


def test_instagram_leitura_vazia_volta_para_a_fila(con):
    """A grade que não carrega não pode deixar o perfil como lido."""
    t0 = datetime(2026, 11, 21, 13, 0, tzinfo=timezone.utc)
    db.upsert_conta(con, {"username": "p3", "nome": "p3", "origem": "busca"})
    paralelo.preparar(con, percepcao.RODADA_INSTAGRAM, ["p3"])
    avisos = []
    resumo = percepcao.processar_instagram(con, ColetorDePaginas({"p3": []}, [t0], {"p3": 60}), "c1", {"p3": 2},
                                           t0 + timedelta(hours=1), aviso=avisos.append, relogio=lambda: t0)
    assert resumo["perfis"] == 0 and "voltou vazia" in avisos[-1]
    assert con.execute("SELECT COUNT(*) FROM historico").fetchone()[0] == 0
    assert con.execute("SELECT estado FROM tarefas WHERE username = 'p3'").fetchone()[0] == "pendente"


class ColetorQueConta(ColetorDePaginas):
    """Como o Navegador: conta as leituras (uma por página)."""

    leituras = 0

    def posts(self, username, desde, ao_ler=None):
        def contar(pagina):
            self.leituras += 1
            return ao_ler(pagina)
        super().posts(username, desde, ao_ler=contar)


def test_instagram_segue_a_ordem_da_fila_dentro_das_leituras_livres(con):
    t0 = datetime(2026, 11, 24, 13, 0, tzinfo=timezone.utc)
    for u in ("a", "b"):
        db.upsert_conta(con, {"username": u, "nome": u, "origem": "busca"})
    paralelo.preparar(con, percepcao.RODADA_INSTAGRAM, ["b", "a"])
    previstas = {"a": 10, "b": 5}  # "a" vem antes na ordem de leitura
    janela = t0 + timedelta(hours=8)
    # Com 8 leituras livres, o "a" (10 rolagens) não cabe: vai o "b".
    assert percepcao.reservar_perfil(con, "c1", previstas, (janela - t0).total_seconds(), leituras=8) == "b"
    assert percepcao.reservar_perfil(con, "c2", previstas, (janela - t0).total_seconds()) == "a"


def test_perfil_grande_e_lido_ate_acabarem_as_leituras_e_fica_registrado(con, monkeypatch):
    monkeypatch.setattr(percepcao, "LIMITE_GRANDE", 5)
    monkeypatch.setattr(percepcao, "FOLEGO_GRANDE", 2)
    t0 = datetime(2026, 11, 24, 13, 0, tzinfo=timezone.utc)
    agora = [t0]
    for u in ("g", "p"):
        db.upsert_conta(con, {"username": u, "nome": u, "origem": "busca"})
    paralelo.preparar(con, percepcao.RODADA_INSTAGRAM, ["g", "p"])
    paginas = {"g": [[post(1, codigo="g1")], [post(200, codigo="g2")], [post(600, codigo="g3")]], "p": [[post(3)]]}
    coletor = ColetorQueConta(paginas, agora, {"g": 60, "p": 60})
    avisos = []
    resumo = percepcao.processar_instagram(con, coletor, "c1", {"g": 50, "p": 1}, t0 + timedelta(hours=8),
                                           aviso=avisos.append, relogio=lambda: agora[0], leituras=2)
    # Duas páginas gastam as duas leituras livres: o grande fica com o que leu e a conta para.
    assert (resumo["perfis"], resumo["posts"], coletor.lidos) == (1, 2, ["g", "g"])
    desde = con.execute("SELECT desde FROM historico WHERE username = 'g'").fetchone()[0]
    assert desde == (datetime.now(timezone.utc) - timedelta(days=200)).date().isoformat()
    assert dict(con.execute("SELECT username, estado FROM tarefas")) == {"g": "feita", "p": "pendente"}
    assert "(parcial)" in avisos[-1]


def test_janela_espera_a_volta_liberar_todas_as_contas():
    livres = iter([["c2"], ["c2"], ["c2", "c3"], ["c2", "c3"]])
    pausas = []
    contas = percepcao.esperar_contas(90, aviso=lambda _: None, dormir=pausas.append, livres_=lambda: next(livres),
                                      ativas_=lambda: ["c2", "c3"])
    assert (contas, len(pausas)) == (["c2", "c3"], 2)
    # Passou da espera: vai com as que estão livres.
    contas = percepcao.esperar_contas(10, aviso=lambda _: None, dormir=pausas.append, livres_=lambda: ["c2"],
                                      ativas_=lambda: ["c2", "c3"])
    assert contas == ["c2"]


def test_leituras_livres_reservam_a_proxima_volta(tmp_path, monkeypatch):
    monkeypatch.setattr(percepcao.config, "NAV_MAX_DIA", 800)
    fuso = timezone(timedelta(hours=-3))
    ate = datetime(2026, 11, 24, 18, 40, tzinfo=fuso)  # a volta das 19:00 termina por volta das 22:15
    arquivo = tmp_path / "leituras.json"
    antes = datetime(2026, 11, 23, 21, 0, tzinfo=fuso).timestamp()  # sai das 24 h antes de a volta acabar
    volta = datetime(2026, 11, 24, 8, 0, tzinfo=fuso).timestamp()
    arquivo.write_text(json.dumps([antes] * 100 + [volta] * 170), encoding="utf-8")
    assert percepcao.leituras_livres(arquivo, ate) == 800 - 170 - percepcao.RESERVA_VOLTA
    assert percepcao.leituras_livres(tmp_path / "nao_existe.json", ate) == 800 - percepcao.RESERVA_VOLTA


def test_perfis_escolhidos_pelas_mencoes_ao_vivo(tmp_path):
    principal = db.conectar(tmp_path / "radar.db")
    contagem = {"portal_a": 3, "portal_b": 1, "energisatocantins": 5, "sem_mencao": 0}
    for u, n in contagem.items():
        db.upsert_conta(principal, {"username": u, "nome": u, "origem": "busca"})
        principal.execute("INSERT INTO score (rede, username, valor, prioridade, calculado_em) "
                          "VALUES ('instagram', ?, 60, 'A', 'x')", (u,))
        for i in range(n):
            principal.execute("INSERT INTO posts (rede, post_id, username, publicado_em, medido_em) "
                              "VALUES ('instagram', ?, ?, '2026-11-10T10:00:00Z', 'x')", (f"{u}{i}", u))
            principal.execute("INSERT INTO mencoes (rede, post_id, sobre_energia, cita_energisa, analisada_em) "
                              "VALUES ('instagram', ?, 1, 0, 'x')", (f"{u}{i}",))
    # A menção achada só pelo termo da busca não conta: o portal_b fica sem nenhuma.
    principal.execute("INSERT INTO posts_busca (rede, post_id, termo, estado, achado_em) "
                      "VALUES ('instagram', 'portal_b0', 'energisa gurupi', 'pelo_termo', 'x')")
    principal.commit()
    principal.close()
    assert percepcao.escolher_perfis(tmp_path / "radar.db") == [("portal_a", 3)]
    percepcao.gravar_perfis(["portal_a", "g1tocantins"])
    assert percepcao.perfis_instagram() == percepcao.PERFIS_INSTAGRAM + ["portal_a"]


def test_coleta_da_imprensa_mes_a_mes_com_cache_e_divisao(con, municipios):
    pedidos = []
    cheio = [(f"c{i}", f"Energisa nota {i} Palmas", "portal.com.br", "Fri, 01 Mar 2024 10:00:00 GMT")
             for i in range(100)]

    def baixar(url):
        pedidos.append(url)
        if "after%3A2024-03-01+before%3A2024-04-01" in url:
            return rss(cheio)  # o mês cheio é dividido em duas quinzenas
        if "after%3A2024-03-01+before%3A2024-03-16" in url:
            return rss([("q1", "Energisa religa bairro em Gurupi", "portal.com.br", "Sat, 02 Mar 2024 10:00:00 GMT"),
                        ("e1", "Energisa informa", "energisa.com.br", "Sat, 02 Mar 2024 10:00:00 GMT")])
        return rss([])

    pausas = []
    resumo = percepcao.coletar_imprensa(con, date(2024, 3, 1), date(2024, 4, 1), ['"Energisa" Tocantins'],
                                        aviso=lambda _: None, baixar_=baixar, dormir=pausas.append)
    assert (resumo["divididas"], resumo["novas"], resumo["da_energisa"]) == (1, 1, 1)
    assert [p for (p,) in con.execute("SELECT post_id FROM posts")] == ["q1"]  # o site da Energisa fica fora
    assert len(pedidos) == 3 and len(pausas) == 2  # pausa entre os pedidos, nunca antes do primeiro
    # De novo: tudo vem do cache, sem pedido nem pausa.
    percepcao.coletar_imprensa(con, date(2024, 3, 1), date(2024, 4, 1), ['"Energisa" Tocantins'],
                               aviso=lambda _: None, baixar_=lambda _: pytest.fail("pediu de novo"),
                               dormir=lambda _: pytest.fail("esperou à toa"))


def test_datajud_conta_por_mes_e_orgao_e_repete_a_resposta_parcial(municipios):
    meses_ = lambda contagens: [{"key": k, "doc_count": n} for k, n in contagens]  # noqa: E731
    completa = {"_shards": {"total": 2, "successful": 2, "failed": 0}, "hits": {"total": {"value": 3}},
                "aggregations": {"orgao": {"sum_other_doc_count": 0, "buckets": [
                    {"key": "Juízo do 2º Juizado Especial Cível de Palmas", "doc_count": 2,
                     "mes": {"buckets": meses_([("2024-03", 2), ("2024-04", 0)])}},
                    {"key": "Núcleo de Justiça 4.0", "doc_count": 1,
                     "mes": {"buckets": meses_([("2024-03", 0), ("2024-04", 1)])}}]}}}
    parcial = completa | {"_shards": {"total": 2, "successful": 1, "failed": 1}}
    respostas = [urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None), parcial, completa]
    corpos, pausas = [], []

    def pedir(corpo):
        corpos.append(corpo)
        r = respostas.pop(0)
        if isinstance(r, Exception):
            raise r
        return json.dumps(r).encode()

    linhas = percepcao.contar_datajud(aviso=lambda _: None, pedir=pedir, dormir=pausas.append,
                                      inicio=date(2024, 3, 1), fim=date(2024, 5, 1))
    assert linhas == [{"mes": "2024-03", "orgao": "Juízo do 2º Juizado Especial Cível de Palmas", "acoes": 2},
                      {"mes": "2024-04", "orgao": "Núcleo de Justiça 4.0", "acoes": 1}]
    assert len(corpos) == 3 and pausas == [percepcao.PAUSA_DATAJUD] * 2  # o 429 e a parcial: tenta de novo
    faixas = corpos[0]["aggs"]["orgao"]["aggs"]["mes"]["range"]["ranges"]
    assert faixas[0] == {"key": "2024-03", "from": 20240301000000, "to": 20240401000000}
    # De novo: só a resposta completa ficou no cache.
    assert percepcao.contar_datajud(aviso=lambda _: None, pedir=lambda _: pytest.fail("pediu de novo"),
                                    inicio=date(2024, 3, 1), fim=date(2024, 5, 1)) == linhas
    gravadas = percepcao.ler_csv(percepcao.gravar_justica(linhas, municipios))
    assert [(l["mes"], l["comarca"]) for l in gravadas] == [("2024-03", "Palmas"), ("2024-04", "")]


CONSUMIDOR = ("Região;UF;Cidade;Sexo;Faixa Etária;Data Finalização;Tempo Resposta;Nome Fantasia;Segmento de Mercado;"
              "Área;Assunto;Grupo Problema;Problema;Como Comprou Contratou;Procurou Empresa;Respondida;Situação;"
              "Avaliação Reclamação;Nota do Consumidor\n"
              "N;TO;Palmas;F;31 a 40;2024-03-05;3;Energisa Tocantins;Energia;Água, Energia, Gás;Energia Elétrica;"
              "Cobrança;Cobrança indevida;Não comprei;S;S;Finalizada avaliada;Resolvida;4\n"
              "N;TO;Gurupi;M;41 a 50;2024-03-20;10;Energisa Tocantins;Energia;Água, Energia, Gás;Energia Elétrica;"
              "Qualidade;Falta de energia;Não comprei;S;S;Finalizada avaliada;Não Resolvida;1\n"
              "CO;MT;Cuiabá;M;41 a 50;2024-03-20;5;Energisa Mato Grosso;Energia;;;;;;S;S;;Resolvida;5\n"
              "N;TO;Palmas;F;31 a 40;2024-03-05;3;Saneatins;Água;;;;;;S;S;;Resolvida;5\n")
MANIFESTACOES = ('"DatGeracaoConjuntoDados";"DatReferencia";"SigAgente";"NumCPFCNPJ";"CodMunicipio";"NomMunicipio";'
                 '"SigUF";"SigRegiao";"NomClassificacaoAgente";"CodTipoManifestacao";"NomCanalManifestacao";'
                 '"DscManifestacao";"QtdManifestacoesRecebidas";"QtdManifestacoesImprocedentes";'
                 '"QtdManifestacoesProcedentes";"NumPrazoMedioSolucao";"DscFormaContato";'
                 '"NumSacPrazoMedioSolucaoImproc";"NumOuvPrazoMedioSolucaoImproc";"IdeTipoRCA";"AnoCompetencia";'
                 '"MesCompetencia"\n'
                 '"x";"x";"Energisa TO";"1";"1721000";"Palmas";"TO";"N";"C";"1";"Nível 1";"Tarifas / Fatura";"10";"2";'
                 '"5";",00";"Telefone";",00";"";"1";"2024";"2"\n'
                 '"x";"x";"Energisa TO";"1";"1721000";"Palmas";"TO";"N";"C";"1";"Nível 1";"Tarifas / Fatura";"4";"0";'
                 '"1";",00";"Internet";",00";"";"1";"2024";"2"\n'
                 '"x";"x";"Amazonas Energia";"2";"1300409";"Barcelos";"AM";"N";"C";"1";"Nível 1";"x";"9";"0";"9";",00";'
                 '"x";",00";"";"1";"2024";"2"\n')
OUVIDORIA = ('"DatGeracaoConjuntoDados";"SigAgente";"NumCPFCNPJAgente";"SigUF";"NomMunicipio";"NomCategoria";'
             '"NomSubCategoria";"NomTipologia";"NomDecisao";"DscSituacao";"DtCriacao";"NumQtdReclamacoesDia";'
             '"CodigoMunicipio"\n'
             '"x";"ETO";"1";"TO";"GURUPI";"Reclamações";"Fornecimento";"Falta de energia";"Procedente";"F";'
             '"2024-05-23";"2";"1709500"\n'
             '"x";"ERO";"2";"RO";"ARIQUEMES";"Reclamações";"x";"x";"Procedente";"F";"2024-05-23";"7";"1"\n')
CONTINUIDADE = ('"DatGeracaoConjuntoDados";"IdeConjUndConsumidoras";"DscConjUndConsumidoras";"SigAgente";"NumCNPJ";'
                '"SigIndicador";"AnoIndice";"NumPeriodoIndice";"VlrIndiceEnviado"\n'
                + "".join(f'"x";"{c}";"C{c}";"ETO         ";"1";"{i}";"2024";"1";"{v}"\n'
                          for c, i, v in (("1", "DEC", "2,00"), ("1", "FEC", "1,00"), ("1", "NumCon", "100"),
                                          ("1", "NumCon", "100"),  # a base traz as linhas em dobro
                                          ("2", "DEC", "4,00"), ("2", "FEC", "2,00"), ("2", "NumCon", "300")))
                + '"x";"9";"C9";"EAC         ";"2";"DEC";"2024";"1";"99,00"\n')
IASC = ("NumAno;DscClassificacao;DescricaoCategoria;SigAgente;NumOrdemIASC;MdaIndicadorSatisfacao;"
        "MdaIndicadorQualidade;MdaIndicadorValor;MdaIndicadorConfianca;MdaIndicadorFidelidade\n"
        "2024;Concessionária;Norte;Energisa Tocantins;25;63,0;70;60;55;50\n"
        "2024;Concessionária;Norte;Equatorial Pará;30;61,0;;;;\n"
        "2024;Concessionária;Sul;Copel;1;80,0;;;;\n"
        "2024;Permissionária;Sul;Coop;1;90,0;;;;\n")
TRENDS = ("Categoria: Todas as categorias\n\nSemana,Energisa: (Tocantins),falta de energia: (Tocantins)\n"
          "2024-03-03,40,<1\n2024-03-10,100,12\n2024-06-02,20,3\n")


def _zip(caminho, nome, texto):
    import zipfile

    caminho.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(nome, ("﻿" + texto).encode("utf-8"))
    return caminho


def test_le_as_bases_so_da_energisa_tocantins(tmp_path):
    brutos = tmp_path / "brutos"
    _zip(brutos / "consumidor" / "finalizadas_2024-03.zip", "finalizadas_2024-03.csv", CONSUMIDOR)
    _zip(brutos / "aneel" / "manifestacoes-1-2-niveis-distribuidora-2024.zip", "m.csv", MANIFESTACOES)
    (brutos / "aneel" / "ouvidoria-aneel-2024.csv").write_text("﻿" + OUVIDORIA, encoding="utf-8")
    _zip(brutos / "aneel" / "indicadores-continuidade-coletivos-2020-2029.zip", "c.csv", CONTINUIDADE)
    (brutos / "aneel" / "indice-aneel-satisfacao-consumidor.csv").write_text(IASC, encoding="utf-8")
    feitos = percepcao.processar_bases(aviso=lambda _: None, brutos=brutos)
    assert feitos == {"consumidor": 2, "consumidor_to": 1, "manifestacoes": 1, "ouvidoria": 1, "ouvidoria_nacional": 2,
                      "continuidade": 1, "consumidores": 1, "iasc": 1}
    assert percepcao.ler_csv(percepcao.PASTA / "consumidor_to_total.csv") == [{"mes": "2024-03", "reclamacoes_to": "3"}]
    assert percepcao.ler_csv(percepcao.PASTA / "consumidores_por_distribuidora.csv") == [
        {"ano": "2024", "agente": "ETO", "mes": "2024-01", "consumidores": "400"}]
    consumidor = percepcao.ler_csv(percepcao.PASTA / "consumidor_energisa_to.csv")
    assert [(c["cidade"], c["avaliacao"], c["nota"]) for c in consumidor] == [("Palmas", "Resolvida", "4.0"),
                                                                               ("Gurupi", "Não Resolvida", "1.0")]
    [m] = percepcao.ler_csv(percepcao.PASTA / "manifestacoes_distribuidora.csv")
    assert (m["mes"], m["recebidas"], m["procedentes"], m["improcedentes"]) == ("2024-02", "14", "6", "2")
    [o] = percepcao.ler_csv(percepcao.PASTA / "ouvidoria_aneel.csv")
    assert (o["mes"], o["municipio"], o["quantidade"]) == ("2024-05", "GURUPI", "2")
    [c] = percepcao.ler_csv(percepcao.PASTA / "dec_fec.csv")  # ponderado pelos consumidores: (2×100 + 4×300) / 400
    assert (c["mes"], c["dec"], c["fec"], c["consumidores"]) == ("2024-01", "3.5", "1.75", "400")
    [i] = percepcao.ler_csv(percepcao.PASTA / "iasc.csv")  # a permissionária fica fora das médias
    assert (i["ano"], i["iasc"], i["posicao"], i["media_norte"], i["media_brasil"]) == (
        "2024", "63.0", "25", "62.0", "68.0")
    # De novo: o que já foi lido não é lido outra vez.
    assert percepcao.processar_bases(aviso=lambda _: pytest.fail("leu de novo"), brutos=brutos) == feitos
    assert percepcao.legivel(brutos / "consumidor" / "finalizadas_2024-03.zip").suffix == ".zip"


def test_manifestacoes_repetidas_contam_uma_vez(tmp_path):
    linha = MANIFESTACOES.splitlines()[1]
    arquivo = _zip(tmp_path / "m.zip", "m.csv", "\n".join([MANIFESTACOES.splitlines()[0], linha, linha]) + "\n")
    [m] = percepcao.ler_manifestacoes([arquivo])
    assert (m["recebidas"], m["procedentes"]) == (10, 5)


def test_ouvidoria_por_10_mil_consumidores_e_posicao():
    nacional = [{"ano": "2024", "agente": "ETO", "reclamacoes": "1300"},
                {"ano": "2024", "agente": "XYZ", "reclamacoes": "1000"},
                {"ano": "2024", "agente": "PEQ", "reclamacoes": "500"}]  # pequena: fica fora da posição
    consumidores = [{"ano": "2024", "agente": "ETO", "consumidores": "650000"},
                    {"ano": "2024", "agente": "XYZ", "consumidores": "1000000"},
                    {"ano": "2024", "agente": "PEQ", "consumidores": "50000"}]
    assert percepcao._ouvidoria_por_consumidor(nacional, consumidores) == {2024: {
        "ouvidoria_eto_por_10mil": 20.0, "ouvidoria_brasil_por_10mil": 16.47, "posicao_ouvidoria": 2,
        "distribuidoras_comparadas": 2, "consumidores_eto": 650000}}


def test_datas_do_consumidor_em_tres_formatos():
    assert [percepcao.data_iso(v, "2024-03-01") for v in ("2024-03-05", "05/03/2024", "45413", "", None)] == [
        "2024-03-05", "2024-03-05", "2024-05-01", "2024-03-01", "2024-03-01"]


def test_trends_e_reclame_aqui_a_mao(tmp_path):
    manual = tmp_path / "manual"
    modelo = percepcao.preparar_manuais(manual)
    assert modelo.read_text(encoding="utf-8").startswith("ano,periodo,nota_reclame_aqui")
    assert percepcao.ler_reclame_aqui(manual) == []  # o modelo vazio não conta
    (manual / "trends.csv").write_text(TRENDS, encoding="utf-8")
    trends = percepcao.ler_trends(manual)
    assert trends[:2] == [{"data": "2024-03-03", "termo": "Energisa", "valor": 40.0},
                          {"data": "2024-03-03", "termo": "falta de energia", "valor": 0.5}]


def test_indicadores_por_trimestre_ano_e_municipio(con, municipios, tmp_path, monkeypatch):
    db.upsert_conta(con, {"username": "portal.com.br", "nome": "Portal TO", "origem": "google_noticias"}, rede="web")
    linhas = [("m1", "2024-03-02T10:00:00Z", "negativo", "falta_energia"),
              ("m2", "2024-03-05T10:00:00Z", "positivo", "obras_investimento"),
              ("m3", "2024-05-01T10:00:00Z", "negativo", "falta_energia")]
    for post_id, data, sentimento, tema in linhas:
        con.execute("INSERT INTO posts (rede, post_id, username, url, tipo, publicado_em, legenda, medido_em) VALUES "
                    "('web', ?, 'portal.com.br', 'https://x', 'Materia', ?, 'Energisa', 'x')", (post_id, data))
        con.execute("INSERT INTO mencoes (rede, post_id, sobre_energia, cita_energisa, sentimento, tema, resumo, "
                    "analisada_em) VALUES ('web', ?, 1, 1, ?, ?, ?, 'x')", (post_id, sentimento, tema, f"Fato {post_id}"))
    con.execute("INSERT INTO cena (rede, post_id, sentimento, abordagem, classificado_em, icena) VALUES "
                "('web', 'm1', 'negativo', 'protagonista', 'x', 2.0), ('web', 'm2', 'positivo', 'protagonista', 'x', 9.0)")
    con.execute("INSERT INTO mencao_municipio (rede, post_id, ibge_id) VALUES ('web', 'm1', 1721000)")
    con.commit()
    percepcao.gravar_csv([{"data": "2024-03-05", "cidade": "Palmas", "avaliacao": "Resolvida", "nota": "4"},
                          {"data": "2024-03-20", "cidade": "Gurupi", "avaliacao": "Não Resolvida", "nota": "1"}],
                         percepcao.PASTA / "consumidor_energisa_to.csv")
    percepcao.gravar_csv([{"mes": "2024-02", "orgao": "1ª Vara Cível de Palmas", "acoes": 3, "comarca": "Palmas"}],
                         percepcao.PASTA / "justica_tjto.csv")
    percepcao.gravar_csv([{"ano": 2024, "iasc": 63.0, "posicao": 25}], percepcao.PASTA / "iasc.csv")
    percepcao.gravar_csv([{"mes": "2024-01", "dec": 3.5, "fec": 1.75, "consumidores": 400},
                          {"mes": "2024-02", "dec": 1.5, "fec": 0.25, "consumidores": 400}],
                         percepcao.PASTA / "dec_fec.csv")
    (percepcao.PASTA / "manual").mkdir(parents=True)
    (percepcao.PASTA / "manual" / "trends.csv").write_text(TRENDS, encoding="utf-8")
    # A amostra do Instagram: quatro posts lidos no 1º tri de 2024, um sobre energia.
    monkeypatch.setattr(percepcao, "PERFIS_INSTAGRAM", ["portalig"])
    for i in range(4):
        con.execute("INSERT INTO posts (rede, post_id, username, tipo, publicado_em, legenda, curtidas, comentarios, "
                    "medido_em) VALUES ('instagram', ?, 'portalig', 'Image', '2024-02-10T10:00:00Z', 'x', 30, 10, 'x')",
                    (f"ig{i}",))
    con.execute("INSERT INTO mencoes (rede, post_id, sobre_energia, cita_energisa, sentimento, tema, analisada_em) "
                "VALUES ('instagram', 'ig0', 1, 1, 'negativo', 'falta_energia', 'x')")
    con.execute("INSERT INTO historico (rede, username, desde, n_posts, coletado_em) "
                "VALUES ('instagram', 'portalig', '2023-10-01', 4, 'x')")
    r = percepcao.indicadores(con, principal=tmp_path / "nao_existe.db")
    t1 = next(t for t in r["serie"] if t["trimestre"] == "2024T1")
    assert (t1["materias"], t1["pct_negativas"], t1["icena"], t1["reclamacoes_consumidor_gov"]) == (2, 50.0, 5.5, 2)
    assert (t1["pct_resolvidas_consumidor_gov"], t1["nota_consumidor_gov"], t1["acoes_justica"]) == (50.0, 2.5, 3)
    assert (t1["dec_horas"], t1["trends_Energisa"]) == (5.0, 70.0)
    assert (t1["posts_instagram"], t1["mencoes_instagram"], t1["mencoes_por_mil_instagram"],
            t1["pct_negativas_instagram"], t1["interacoes_por_mencao_instagram"]) == (4, 1, 250.0, 100.0, 40)
    assert r["instagram"]["perfis"] == [{"perfil": "portalig", "posts": 4, "mais_antigo": "2024-02-10",
                                         "completo": True}]
    assert r["serie"][0]["trimestre"] == "2023T4" and r["serie"][-1]["trimestre"] == "2026T4"
    assert r["anos"] == [{"ano": 2024, "iasc": 63.0, "posicao": 25.0, "dec_ano": 5.0, "fec_ano": 2.0}]
    palmas = next(m for m in r["municipios"] if m["municipio"] == "Palmas")
    assert (palmas["consumidor_gov"], palmas["acoes_justica"], palmas["materias_negativas"]) == (1, 3, 1)
    assert any(e["tipo"] == "pico de busca" and e["data"] == "2024-03-10" for e in r["eventos"])
    assert (percepcao.PASTA / "percepcao_3anos.xlsx").exists() and (percepcao.PASTA / "percepcao_3anos.json").exists()


def test_analise_para_acima_do_teto_e_roda_a_regua_do_radar(con, municipios):
    db.upsert_conta(con, {"username": "portal.com.br", "nome": "Portal TO", "origem": "google_noticias"}, rede="web")
    for i in range(3):
        con.execute("INSERT INTO posts (rede, post_id, username, url, tipo, publicado_em, legenda, medido_em) VALUES "
                    "('web', ?, 'portal.com.br', ?, 'Materia', '2024-03-02T10:00:00Z', ?, 'x')",
                    (f"m{i}", f"https://x/{i}", f"Energisa deixa bairro {i} sem energia em Palmas"))
    con.commit()
    with pytest.raises(percepcao.Caro):
        percepcao.analisar(con, None, teto_usd=0.001, aviso=lambda _: None)

    def responder(params):
        texto = params["messages"][1]["content"]
        if "metodologia CENA" in params["messages"][0]["content"]:
            return resposta_deepseek({"sentimento": "negativo", "abordagem": "protagonista", "mensagens": []})
        return resposta_deepseek(analise(municipios=["Palmas"], resumo=texto[-60:]))

    # Um perfil da amostra do Instagram, monitorado no InstaVisão: o post com energia entra; o outro, não.
    conta(con, municipios, "portalgurupi", [post(900, legenda="Falta de energia no Setor Sul", codigo="ig1"),
                                            post(901, legenda="Festa na praça", codigo="ig2")])
    cliente, chamadas = deepseek_falso(responder)
    resumo = percepcao.analisar(con, cliente, aviso=lambda _: None)
    assert (resumo["materias"], resumo["posts_instagram"]) == (3, 1)
    assert con.execute("SELECT COUNT(*) FROM mencoes WHERE sobre_energia = 1").fetchone()[0] == 4
    assert con.execute("SELECT COUNT(*) FROM cena WHERE icena IS NOT NULL").fetchone()[0] >= 3
    assert mencoes.FORMATO_MATERIA in chamadas[0]["messages"][1]["content"]
