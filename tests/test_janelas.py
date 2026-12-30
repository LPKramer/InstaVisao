"""As janelas do Edge da coleta: fora da tela, visíveis ou ocultas, sem tomar o teclado de quem usa o PC."""
import pytest

from instavisao import config, janelas, navegador as nav, redes


@pytest.mark.parametrize("ambiente, esperado", [
    ({}, "fora"),
    ({"RADAR_NAV_JANELA": "visivel"}, "visivel"),
    ({"RADAR_NAV_JANELA": " Oculta "}, "oculta"),
    ({"RADAR_NAV_VISIVEL": "0"}, "oculta"),  # a opção antiga continua valendo
    ({"RADAR_NAV_VISIVEL": "1"}, "visivel"),
    ({"RADAR_NAV_VISIVEL": "0", "RADAR_NAV_JANELA": "fora"}, "fora"),
])
def test_modo_escolhido_no_env(ambiente, esperado):
    assert config.modo_da_janela(ambiente) == esperado


def test_modo_desconhecido_avisa_as_opcoes():
    with pytest.raises(ValueError, match="fora, visivel ou oculta"):
        config.modo_da_janela({"RADAR_NAV_JANELA": "minimizada"})


def test_opcoes_de_abertura():
    fora, visivel, oculta = (janelas.opcoes(m) for m in ("fora", "visivel", "oculta"))
    assert (fora["headless"], visivel["headless"], oculta["headless"]) == (False, False, True)
    assert fora["args"] == ["--window-position=-10000,-10000"]
    # O Edge lembra a última posição do perfil: sem dizer a posição, a visível abriria fora da tela.
    assert visivel["args"] == ["--window-position=80,60"]
    assert oculta["args"] == []


class Contexto:
    pages = []

    def new_page(self):
        return self

    def on(self, *_):
        pass

    def goto(self, *_, **__):
        pass

    def close(self):
        pass


class Playwright:
    def __init__(self, pedidos):
        self.pedidos, self.chromium = pedidos, self

    def start(self):
        return self

    def stop(self):
        pass

    def launch_persistent_context(self, pasta, **opcoes):
        self.pedidos.append(opcoes)
        return Contexto()


def test_instagram_e_outras_redes_abrem_do_mesmo_jeito(tmp_path, monkeypatch):
    from playwright import sync_api

    pedidos = []
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: Playwright(pedidos))
    monkeypatch.setattr(janelas, "Windows", lambda: None)  # nenhum teste mexe no foco de verdade
    with nav.PaginaInstagram("fora", tmp_path / "a"):
        pass
    with redes.PaginaRede(redes.REDES["x"], tmp_path / "b", "fora"):
        pass
    assert pedidos[0] == pedidos[1]
    assert pedidos[0]["args"] == ["--window-position=-10000,-10000"] and not pedidos[0]["headless"]
    assert pedidos[0]["viewport"] == {"width": 1280, "height": 900} and pedidos[0]["channel"] == "msedge"


def test_login_abre_sempre_na_tela(tmp_path, monkeypatch):
    comandos = []

    class Processo:
        def __init__(self, comando):
            comandos.append(comando)

        def poll(self):
            return 0

    monkeypatch.setattr(nav.subprocess, "Popen", Processo)
    monkeypatch.setattr(nav, "_edge", lambda: "msedge.exe")
    assert nav._edge_comum(tmp_path, "https://exemplo", 10, print)
    assert "--window-position=80,60" in comandos[0] and comandos[0][-1] == "https://exemplo"


class Tela:
    """O Windows de mentira: a janela da frente e quais são do Edge fora da tela."""

    def __init__(self, frente, escondidas=()):
        self.frente, self.escondidas, self.trocas = frente, set(escondidas), []

    def na_frente(self):
        return self.frente

    def escondida(self, janela):
        return janela in self.escondidas

    def trazer(self, janela, no_lugar_de):
        self.trocas.append((janela, no_lugar_de))
        self.frente = janela


def test_devolve_o_foco_so_quando_a_janela_escondida_o_toma():
    tela = Tela("word", escondidas={"edge da coleta"})
    anterior = janelas.passo(tela, None)
    assert anterior == "word" and tela.trocas == []
    tela.frente = "teams"  # a pessoa trocou de janela: nada a fazer, e o Teams passa a ser a de volta
    anterior = janelas.passo(tela, anterior)
    assert anterior == "teams" and tela.trocas == []
    tela.frente = "edge da coleta"
    assert janelas.passo(tela, anterior) == "teams"
    assert tela.trocas == [("teams", "edge da coleta")] and tela.frente == "teams"


def test_sem_janela_anterior_nao_inventa_uma():
    tela = Tela("edge da coleta", escondidas={"edge da coleta"})
    assert janelas.passo(tela, None) is None and tela.trocas == []
    tela.frente = None  # tela bloqueada
    assert janelas.passo(tela, "word") == "word" and tela.trocas == []
