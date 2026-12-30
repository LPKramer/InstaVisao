"""Rádios ao vivo (aovivo.py): a gravação em blocos na janela dos jornais e o caminho até a menção, o recorte e o
painel. O ffmpeg é falso."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from instavisao import aovivo, config, mencoes, painel, transcricao as tr, vigia

from conftest import analise, deepseek_falso, resposta_deepseek

SEIS = datetime(2026, 11, 12, 6, 0, tzinfo=aovivo.FUSO).astimezone(timezone.utc)


def emissora(slug="radiox", stream="https://s/x"):
    return {"slug": slug, "nome": "Rádio X", "cidade": "Palmas", "site": "", "stream": stream, "inicio": "06:00",
            "fim": "09:00", "ativo": "sim"}


class Processo:
    """O ffmpeg falso: o teste diz quando terminou (returncode) e escreve o arquivo gravado."""
    todos = []

    def __init__(self, cmd, **_):
        self.cmd, self.returncode, self.destino = cmd, None, Path(cmd[-1])
        Processo.todos.append(self)

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def wait(self, tempo=None):
        return self.returncode

    def segundos(self):
        return int(self.cmd[self.cmd.index("-t") + 1])


def test_grava_em_blocos_na_janela_e_poe_na_fila(con, tmp_path):
    Processo.todos = []
    g = aovivo.Gravador(con, aviso=lambda _: None, abrir=Processo, pasta=tmp_path,
                        lista=[emissora(), emissora("mudo", "https://s/mudo")])
    assert g.passo(SEIS - timedelta(minutes=5))["gravando"] == 0  # antes das 6h
    assert g.passo(SEIS)["gravando"] == 2
    x, mudo = Processo.todos
    assert x.segundos() == 1800 and "libopus" in x.cmd
    x.destino.write_bytes(b"0" * 20_000)
    x.returncode, mudo.returncode = 0, 1  # a X gravou o bloco; a outra caiu na hora, sem arquivo
    resumo = g.passo(SEIS + timedelta(minutes=30))
    assert (resumo["blocos"], resumo["sem_sinal"], resumo["gravando"]) == (1, 1, 1)  # a X segue; a muda espera
    estado, url, legenda = con.execute(
        "SELECT t.estado, t.midia_url, p.legenda FROM transcricoes t JOIN posts p ON p.rede = t.rede "
        "AND p.post_id = t.post_id WHERE t.rede = 'radio'").fetchone()
    assert estado == "pendente" and url.startswith("file:") and "das 06:00 às 06:30" in legenda
    assert g.passo(SEIS + timedelta(minutes=36))["gravando"] == 1  # 5 min depois, a muda tenta de novo
    # O último bloco termina com a janela, às 9h; depois, nada.
    g2 = aovivo.Gravador(con, aviso=lambda _: None, abrir=Processo, pasta=tmp_path, lista=[emissora("tarde")])
    g2.passo(SEIS + timedelta(hours=2, minutes=45))
    assert Processo.todos[-1].segundos() == 900
    assert aovivo.fim_da_janela(emissora(), SEIS + timedelta(hours=3)) is None


def test_bloco_com_energia_vira_mencao_recortes_e_alerta(con, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MIDIA_DIR", tmp_path / "midia")
    arquivo = aovivo.arquivo_do_bloco("radiox_20261112_0600")
    arquivo.parent.mkdir(parents=True)
    arquivo.write_bytes(b"0" * 20_000)
    post_id = aovivo.registrar(con, emissora(), arquivo, SEIS, SEIS + timedelta(minutes=30))
    assert post_id == "radiox_20261112_0600"
    convertidos, pedidos, recortes = [], [], []

    def converter(caminho, max_segundos=None):
        convertidos.append(max_segundos)
        return range(tr.TAXA * 600)  # 10 minutos (só o tamanho conta)

    def transcritor(audio):
        return [tr.Trecho(0, 9, "Bom dia, Palmas."), tr.Trecho(20, 29, "Agora as notícias."),
                tr.Trecho(100, 109, "Ouvinte avisa que a quadra 405 Sul está sem energia desde as cinco da manhã."),
                tr.Trecho(110, 119, "Liga pra gente no 63 99999-1234."), tr.Trecho(200, 209, "Promoção de colchões."),
                tr.Trecho(300, 309, "Voltamos."), tr.Trecho(400, 409, "A Energisa diz que a conta de luz sobe."),
                tr.Trecho(500, 509, "Agora, música.")]

    def recortar(origem, inicio, fim, destino):
        recortes.append((origem, inicio, fim))
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(b"m4a")

    def responder(params):
        pedidos.append(params["messages"][1]["content"])
        return resposta_deepseek(analise(resumo="Quadra 405 Sul, em Palmas, sem energia desde a madrugada."))

    cliente, _ = deepseek_falso(responder)
    resumo = tr.rodar(con, cliente, transcritor, aviso=lambda _: None,
                      baixar=lambda *_: pytest.fail("o bloco ao vivo já está no disco"), converter=converter,
                      recortar=recortar)
    assert (resumo["feita"], resumo["mencoes"]) == (1, 1) and convertidos == [tr.MAX_SEGUNDOS_AO_VIVO]
    assert arquivo.exists()  # o bloco fica no disco (aovivo.limpar o apaga depois de BLOCOS_DIAS)
    # Um recorte por fala sobre energia, com 30 s de cada lado (e o vizinho de cada lado no texto).
    assert recortes == [(arquivo, 0.0, 149.0), (arquivo, 270.0, 539.0)]
    clipes = con.execute("SELECT n, texto, arquivo FROM clipes WHERE post_id = ? ORDER BY n", (post_id,)).fetchall()
    assert [c["n"] for c in clipes] == [0, 1] and "[telefone]" in clipes[0]["texto"] and "[06:40] A Energisa" in clipes[1]["texto"]
    assert mencoes.FORMATO_AO_VIVO in pedidos[0] and "Rádio: Rádio X" in pedidos[0] and "405 Sul" in pedidos[0]
    alerta = vigia.ARQUIVO_ALERTAS.read_text(encoding="utf-8")
    assert "rádio ao vivo radiox" in alerta and f"recorte: {clipes[0]['arquivo']}" in alerta
    assert f"painel: http://127.0.0.1:8787/#/ver/radios?p={post_id}" in alerta
    # O painel mostra o bloco com os recortes e o bloco inteiro; o site público, só os recortes.
    ficha = painel.post(con, post_id)
    assert [c["url"] for c in ficha["clipes"]] == [f"clipe/{post_id}/0", f"clipe/{post_id}/1"]
    assert ficha["bloco"] == f"bloco/{post_id}" and ficha["formato"] == "AoVivo" and ficha["link"] is None
    assert [p["id"] for p in painel.linha(con, "radios")["itens"]] == [post_id]
    assert post_id in [p["id"] for p in painel.linha(con, "mencoes")["itens"]]
    with painel.so_o_site():
        ficha_site = painel.post(con, post_id)
        assert ficha_site["bloco"] is None and ficha_site["clipes"] == ficha["clipes"]
        assert [p["id"] for p in painel.linha(con, "radios")["itens"]] == [post_id]
        assert painel.status(con)["mencoes"] == 1
    assert painel.status(con)["mencoes"] == 1
    # Depois de BLOCOS_DIAS, o bloco sai do disco e a ficha fica só com os recortes.
    assert aovivo.limpar(tr.BLOCOS_DIAS, arquivo.stat().st_mtime + (tr.BLOCOS_DIAS + 1) * 86400) == 1
    assert painel.post(con, post_id)["bloco"] is None and len(painel.post(con, post_id)["clipes"]) == 2


def test_recorte_que_falha_nao_perde_a_fala(con, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MIDIA_DIR", tmp_path / "midia")
    arquivo = tmp_path / "bloco.ogg"
    arquivo.write_bytes(b"0" * 20_000)
    post_id = aovivo.registrar(con, emissora(), arquivo, SEIS, SEIS + timedelta(minutes=30))

    def recortar(*_):
        raise OSError("disco cheio")

    tr.rodar(con, None, lambda _: [tr.Trecho(0, 9, "A Energisa religou o bairro.")], aviso=lambda _: None,
             converter=lambda *_: range(tr.TAXA * 60), recortar=recortar)
    linha = con.execute("SELECT estado, energia, erro FROM transcricoes WHERE post_id = ?", (post_id,)).fetchone()
    assert (linha["estado"], linha["energia"]) == ("feita", 1) and "disco cheio" in linha["erro"]


def test_recortes_que_se_tocam_viram_um():
    falas = ["Bom dia.", "Bairro sem energia desde ontem.", "Previsão do tempo.", "Música.", "Promoção.",
             "A conta de luz subiu.", "Fim."]
    trechos = [tr.Trecho(20 * i, 20 * i + 9, f) for i, f in enumerate(falas)]
    [janela] = tr.janelas_dos_clipes(trechos, 140)
    assert (janela["inicio"], janela["fim"]) == (0.0, 140)  # o fim do áudio limita o último
    assert janela["texto"] == ("[00:00] Bom dia. [00:20] Bairro sem energia desde ontem. [00:40] Previsão do tempo. "
                               "(…) [01:20] Promoção. [01:40] A conta de luz subiu. [02:00] Fim.")
    assert tr.janelas_dos_clipes(trechos[:1], 140) == []


def test_tira_a_copia_do_prompt_e_acerta_a_marca():
    assert tr.limpar("Palmas, Araguaína, Gurupi, Porto Nacional. Formar sua") == "Formar sua"
    assert tr.limpar("Palmas, Araguaína, Gurupi, Porto Nacional, Paraíso do Tocantins.") == ""
    assert tr.limpar("Chuva forte em  Paraíso do Tocantins hoje.") == "Chuva forte em Paraíso do Tocantins hoje."
    assert tr.limpar("A Energiza informou que a enerjisa vai religar.") == "A Energisa informou que a Energisa vai religar."
    assert tr.limpar("Disse que a energiza desligou. Isso energiza a gente.") == (
        "Disse que a Energisa desligou. Isso energiza a gente.")
    assert "energisa" not in mencoes.normalizar(tr.PROMPT)  # a cópia do prompt não pode virar menção


def test_limpa_so_os_blocos_velhos(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MIDIA_DIR", tmp_path)
    assert aovivo.limpar(7) == 0  # sem a pasta
    velho, novo = aovivo.arquivo_do_bloco("x_20261101_0600"), aovivo.arquivo_do_bloco("x_20261112_0600")
    velho.parent.mkdir()
    for arquivo in (velho, novo):
        arquivo.write_bytes(b"x")
    agora = novo.stat().st_mtime + 86400
    os.utime(velho, (agora - 8 * 86400, agora - 8 * 86400))
    assert aovivo.limpar(7, agora) == 1 and novo.exists() and not velho.exists()
