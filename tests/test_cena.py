"""CENA (cena.py): a nota iCena, a avaliação pela DeepSeek (falsa), o tier e o tamanho sem IA, o painel e o site."""
import json

import pytest

from instavisao import cena, estatico, painel

from conftest import conta, deepseek_falso, resposta_deepseek

LEGENDA_LONGA = "A Energisa anunciou investimento em Palmas. " * 20  # ~880 caracteres


def test_nota_e_faixa():
    assert cena.escena(10, 10, 10, 2, True, True) == 280 and cena.icena(280) == 10.0
    assert cena.escena(8, 10, 10, 2, True, True) == 272 and cena.icena(272) == 9.8
    assert cena.escena(8, 10, 2, 1, False, False) == 110 and cena.icena(110) == 6.9
    assert cena.escena(6, 10, 10, -2, False, False) == -224 and cena.icena(-224) == 1.0
    assert [cena.faixa(n) for n in (10.0, 8.0, 7.9, 6.0, 5.9, 3.0, 2.9, 0.0)] == [
        "ótimo", "ótimo", "bom", "bom", "atenção", "atenção", "ruim", "ruim"]


def test_tamanho_e_tier_sem_ia():
    assert cena.tamanho("web", "Materia", 3000, None) == "grande"
    assert cena.tamanho("web", "Materia", None, None) == "medio"  # só o título
    assert cena.tamanho("instagram", "Story", 5000, None) == "pequeno"
    assert cena.tamanho("instagram", "Image", 150, None) == "pequeno"
    assert cena.tamanho("instagram", "Video", 150, None) == "medio"  # o vídeo nunca abaixo de médio
    assert cena.tamanho("radio", "AoVivo", None, 150) == "grande" and cena.tamanho("radio", "AoVivo", None, 20) == "pequeno"
    assert cena.tier_automatico("instagram", "portal_noticias", "estadual", 90_000) == "1"
    assert cena.tier_automatico("instagram", "portal_noticias", "regional", 190_000) == "2"  # o maior de uma região
    assert cena.tier_automatico("instagram", "perfil_fofoca", "regional", 40_000) == "3"  # não é imprensa: desce um
    assert cena.tier_automatico("instagram", "portal_noticias", "municipal", 2_000) == "5"
    assert cena.tier_automatico("web", None, None, None) == "4" and cena.tier_automatico("radio", None, None, None) == "3"


def test_validar_aceita_acento_e_descarta_o_resto():
    dados = cena.validar({"sentimento": "Favorável", "abordagem": "citação", "porta_voz": "sim",
                          "mensagens": ["sustentabilidade", "inventada"], "nota": False})
    assert (dados["sentimento"], dados["abordagem"], dados["porta_voz"], dados["mensagens"]) == (
        "favoravel", "citacao", True, ["sustentabilidade"])
    with pytest.raises(cena.ClassificacaoFalhou):
        cena.validar({"sentimento": "neutro", "abordagem": "protagonista"})


def test_texto_da_materia_pela_api_do_wordpress():
    pedidos = []

    def baixar(url):
        pedidos.append(url)
        return json.dumps([{"title": {"rendered": "Outra coisa"}, "content": {"rendered": "<p>não</p>"}},
                           {"title": {"rendered": "Energisa anuncia obra em Palmas &#8211; Portal"},
                            "content": {"rendered": "<p>A obra <b>começa</b> segunda.</p>"}}]).encode()

    assert cena.texto_da_materia("portal.com.br", "Energisa anuncia obra em Palmas", baixar) == "A obra começa segunda."
    assert pedidos[0].startswith("https://portal.com.br/wp-json/wp/v2/posts?search=Energisa+anuncia")
    assert cena.texto_da_materia("x.com.br", "Título", lambda _: (_ for _ in ()).throw(OSError("fora"))) is None


def _mencoes(con, municipios):
    """Um portal estadual grande, uma página de fofoca pequena e uma matéria de site, todas citando a Energisa."""
    conta(con, municipios, "portalgrande", [], seguidores=90_000, abrangencia="estadual")
    conta(con, municipios, "fofoquinha", [], seguidores=4_000, tipo="perfil_fofoca")
    linhas = [("instagram", "p1", "portalgrande", "Image", LEGENDA_LONGA),
              ("instagram", "p2", "fofoquinha", "Story", "Energisa cortou a luz da rua toda"),
              ("web", "w1", "portal.com.br", "Materia", "Energisa anuncia obra em Palmas")]
    for rede, post_id, username, tipo, legenda in linhas:
        con.execute("INSERT INTO posts (rede, post_id, username, url, tipo, publicado_em, legenda, medido_em) "
                    "VALUES (?, ?, ?, ?, ?, '2026-11-18T12:00:00Z', ?, 'x')",
                    (rede, post_id, username, f"https://exemplo/{post_id}", tipo, legenda))
        con.execute("INSERT INTO mencoes (rede, post_id, sobre_energia, cita_energisa, tema, sentimento, resumo, "
                    "analisada_em) VALUES (?, ?, 1, 1, 'obras_investimento', 'positivo', ?, 'x')",
                    (rede, post_id, legenda[:60]))
    # A conta da própria Energisa fica fora do escopo.
    con.execute("INSERT INTO posts (rede, post_id, username, tipo, publicado_em, legenda, medido_em) VALUES "
                "('instagram', 'e1', 'energisatocantins', 'Image', '2026-11-18T12:00:00Z', 'Energisa', 'x')")
    con.execute("INSERT INTO mencoes (rede, post_id, sobre_energia, cita_energisa, sentimento, analisada_em) "
                "VALUES ('instagram', 'e1', 1, 1, 'positivo', 'x')")
    con.commit()


RESPOSTAS = {
    "p1": {"sentimento": "positivo", "abordagem": "protagonista", "porta_voz": True,
           "porta_voz_nome": "Fulano, diretor", "nota": False, "mensagens": ["expertise_solidez"]},
    "p2": {"sentimento": "negativo", "abordagem": "protagonista", "porta_voz": False, "nota": False, "mensagens": []},
    "w1": {"sentimento": "favoravel", "abordagem": "coadjuvante", "porta_voz": False, "nota": True, "mensagens": []},
}


def test_avalia_calcula_e_mostra_so_no_painel(con, municipios, tmp_path):
    _mencoes(con, municipios)
    assert [i["post_id"] for i in cena.escopo(con)] and "e1" not in {i["post_id"] for i in cena.escopo(con)}
    pedidos = {}

    def responder(params):
        texto = params["messages"][1]["content"]
        post_id = next(p for p, palavra in (("p1", "investimento"), ("p2", "cortou"), ("w1", "obra em Palmas"))
                       if palavra in texto)
        pedidos[post_id] = texto
        return resposta_deepseek(RESPOSTAS[post_id])

    cliente, _ = deepseek_falso(responder)
    materia = json.dumps([{"title": {"rendered": "Energisa anuncia obra em Palmas"},
                           "content": {"rendered": "<p>" + "texto " * 600 + "</p>"}}]).encode()
    assert cena.classificar(con, cliente, cena.escopo(con), aviso=lambda _: None, baixar=lambda _: materia) == (3, 0)
    assert "Texto da matéria: texto texto" in pedidos["w1"] and cena.escopo(con) == []  # nada pendente
    # O tier do site vem da tabela; o resto, da regra.
    tabela = {"portal.com.br": {"veiculo": "portal.com.br", "tier": "2"}}
    assert cena.calcular(con, tabela) == 3
    notas = {l["post_id"]: dict(l) for l in con.execute("SELECT * FROM cena")}
    assert (notas["p1"]["tier"], notas["p1"]["tamanho"], notas["p1"]["escena"]) == ("1", "grande", 272)
    assert (notas["p2"]["tier"], notas["p2"]["tamanho"], notas["p2"]["escena"], notas["p2"]["icena"]) == (
        "5", "pequeno", -104, 3.1)
    assert (notas["w1"]["tier"], notas["w1"]["tier_origem"], notas["w1"]["tamanho"], notas["w1"]["escena"]) == (
        "2", "tabela", "grande", 106)
    resumo = cena.resumo(con)
    assert resumo["n"] == 3 and resumo["faixas"] == {"ótimo": 1, "atenção": 1, "bom": 1}
    assert cena.planilha(con, tmp_path / "cena.xlsx").exists()
    # A ficha do painel mostra o CENA; o site público, não.
    ficha = painel.post(con, "p1")["cena"]
    assert (ficha["icena"], ficha["faixa"], ficha["portaVozNome"], ficha["mensagens"]) == (
        9.8, "ótimo", "Fulano, diretor", ["Expertise e Solidez"])
    with painel.so_o_site():
        assert "cena" not in painel.post(con, "p1")
    estatico.exportar(con, tmp_path / "site")
    assert "iCena" not in (tmp_path / "site" / "api" / "post" / "p1.json").read_text(encoding="utf-8")
    assert '"cena"' not in (tmp_path / "site" / "api" / "post" / "p1.json").read_text(encoding="utf-8")
