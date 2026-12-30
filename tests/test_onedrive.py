"""A exportação para o OneDrive da empresa e a troca de computador (onedrive.py)."""
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from instavisao import __main__ as cli, config, db, onedrive

AGORA = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _base(caminho, medido="2026-12-30T10:00:00+00:00"):
    con = db.conectar(caminho)
    for dono in ("portalto", "fofoca"):
        db.upsert_conta(con, {"username": dono, "nome": dono.title(), "bio": "telefone 63 99999-0000",
                              "seguidores": 900, "origem": "busca"})
    for post, dono in (("p1", "portalto"), ("p2", "fofoca"), ("p3", "fofoca")):
        con.execute("INSERT INTO posts (rede, post_id, username, tipo, publicado_em, legenda, url, medido_em) VALUES "
                    "('instagram', ?, ?, 'Image', '2026-12-29T10:00:00+00:00', 'Falta de energia', 'https://x', ?)",
                    (post, dono, medido))
    for post, energia in (("p1", 1), ("p2", 0)):  # o p3 nem foi analisado
        con.execute("INSERT INTO mencoes (rede, post_id, sobre_energia, cita_energisa, tema, sentimento, alcance, resumo, "
                    "analisada_em) VALUES ('instagram', ?, ?, 1, 'falta_energia', 'negativo', 'local', 'Faltou luz', 'x')",
                    (post, energia))
        con.execute("INSERT INTO mencao_municipio (rede, post_id, ibge_id) VALUES ('instagram', ?, 1721000)", (post,))
        con.execute("INSERT INTO cena (rede, post_id, escena, icena) VALUES ('instagram', ?, -40, 30.5)", (post,))
    con.commit()
    return con


@pytest.fixture
def base(tmp_path):
    con = _base(tmp_path / "radar.db")
    yield con
    con.close()


def _ler(caminho, sql):
    con = sqlite3.connect(f"{caminho.as_uri()}?mode=ro", uri=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_pasta_do_env_e_da_conta_da_empresa(tmp_path, monkeypatch):
    empresa = tmp_path / "OneDrive - Empresa"
    empresa.mkdir()
    assert onedrive.pasta({"RADAR_ONEDRIVE_DIR": str(tmp_path / "outra")}) == tmp_path / "outra"
    assert onedrive.pasta({"OneDriveCommercial": str(empresa)}) == empresa / "InstaVisao"
    monkeypatch.setattr(onedrive, "_do_registro", lambda: str(empresa))  # a variável pode faltar no processo
    assert onedrive.pasta({}) == empresa / "InstaVisao"


def test_nunca_usa_o_onedrive_pessoal_sozinho(tmp_path, monkeypatch):
    monkeypatch.setattr(onedrive, "_do_registro", lambda: None)
    with pytest.raises(onedrive.SemOneDrive, match="RADAR_ONEDRIVE_DIR"):
        onedrive.pasta({"OneDrive": str(tmp_path), "OneDriveConsumer": str(tmp_path)})


def test_base_leve_so_tem_as_mencoes_de_energia(base, tmp_path):
    destino = tmp_path / "instavisao.db"
    assert onedrive.base_leve(base, destino, "PC-1", AGORA) == 1
    assert _ler(destino, "SELECT post_id FROM posts") == [("p1",)]
    assert _ler(destino, "SELECT post_id, sobre_energia FROM mencoes") == [("p1", 1)]
    assert _ler(destino, "SELECT post_id, ibge_id FROM mencao_municipio") == [("p1", 1721000)]
    assert _ler(destino, "SELECT escena, icena FROM cena") == [(-40, 30.5)]
    assert _ler(destino, "SELECT username FROM contas") == [("portalto",)]  # só quem publicou
    assert "bio" not in {l[1] for l in _ler(destino, "PRAGMA table_info(contas)")}
    assert dict(_ler(destino, "SELECT chave, valor FROM meta")) == {
        "gerado_em": "2026-12-30T12:00:00+00:00", "coletado_em": "2026-12-30T10:00:00+00:00", "pc": "PC-1"}


def test_base_leve_abre_em_pasta_so_de_leitura(base, tmp_path):
    """Sem o modo WAL, que pede para gravar ao lado do arquivo e falha numa pasta de rede."""
    destino = tmp_path / "instavisao.db"
    onedrive.base_leve(base, destino, "PC-1", AGORA)
    assert destino.read_bytes()[18:20] == b"\x01\x01"  # 2 seria WAL
    assert _ler(destino, "PRAGMA integrity_check") == [("ok",)]


def test_exporta_os_tres_arquivos_e_o_backup_uma_vez_por_dia(base, tmp_path):
    pasta = tmp_path / "InstaVisao"
    feito = onedrive.exportar(base, pasta, "PC-1", AGORA)
    assert feito["mencoes"] == 1 and feito["falhas"] == []
    assert {p.relative_to(pasta).as_posix() for p in pasta.rglob("*") if p.is_file()} == {
        "instavisao.db", "mencoes_energisa.xlsx", "backup/radar.db"}  # .gz e .zip o OneDrive da empresa não envia
    copia = pasta / "backup" / "radar.db"
    assert _ler(copia, "SELECT COUNT(*) FROM posts") == [(base.execute("SELECT COUNT(*) FROM posts").fetchone()[0],)]
    assert copia.read_bytes()[18:20] == b"\x01\x01"  # sem WAL, como a base leve
    recente = (AGORA - timedelta(hours=5)).timestamp()
    os.utime(copia, (recente, recente))
    assert not onedrive.exportar(base, pasta, "PC-1", AGORA)["backup"]
    velha = (AGORA - timedelta(hours=21)).timestamp()
    os.utime(copia, (velha, velha))
    assert onedrive.exportar(base, pasta, "PC-1", AGORA)["backup"]


def test_planilha_aberta_no_excel_nao_para_o_resto(base, tmp_path, monkeypatch):
    pasta = tmp_path / "InstaVisao"
    trocar = os.replace

    def replace(origem, destino):
        if str(destino).endswith(".xlsx"):
            raise PermissionError(13, "em uso")
        trocar(origem, destino)

    monkeypatch.setattr(onedrive.os, "replace", replace)
    avisos = []
    feito = onedrive.exportar(base, pasta, "PC-1", AGORA, aviso=avisos.append, dormir=lambda _: None)
    assert feito["falhas"] == ["mencoes_energisa.xlsx"] and (pasta / "instavisao.db").exists()
    assert any("mencoes_energisa.xlsx" in a and "aberto" in a for a in avisos)
    assert not list(pasta.rglob("*.tmp"))


def test_outro_pc_coletando(base, tmp_path):
    pasta = tmp_path / "InstaVisao"
    assert onedrive.outro_coletor(pasta, "PC-2", AGORA) is None  # nada exportado ainda
    onedrive.exportar(base, pasta, "PC-1", AGORA)
    assert onedrive.outro_coletor(pasta, "PC-1", AGORA) is None
    assert onedrive.outro_coletor(pasta, "PC-2", AGORA + timedelta(hours=3)) == ("PC-1", AGORA)
    assert onedrive.outro_coletor(pasta, "PC-2", AGORA + timedelta(hours=25)) is None


def test_nao_troca_a_base_de_outro_pc_por_uma_mais_velha(base, tmp_path):
    pasta = tmp_path / "InstaVisao"
    onedrive.exportar(base, pasta, "PC-1", AGORA)
    velha = _base(tmp_path / "velha.db", medido="2026-12-16T10:00:00+00:00")
    with pytest.raises(onedrive.BaseMaisNova, match="PC-1"):
        onedrive.exportar(velha, pasta, "PC-2", AGORA)
    assert dict(_ler(pasta / "instavisao.db", "SELECT chave, valor FROM meta"))["pc"] == "PC-1"
    onedrive.exportar(velha, pasta, "PC-2", AGORA, assumir=True)
    velha.close()
    assert dict(_ler(pasta / "instavisao.db", "SELECT chave, valor FROM meta"))["pc"] == "PC-2"


def test_recupera_a_copia_com_a_coleta_mais_nova(tmp_path):
    copias = []
    for nome, medido in (("repositorio", "2026-12-16T10:00:00+00:00"), ("onedrive", "2026-12-29T10:00:00+00:00")):
        _base(tmp_path / f"{nome}.db", medido).close()
        copias.append(tmp_path / f"{nome}.db.gz" if nome == "repositorio" else tmp_path / "backup" / "radar.db")
        copias[-1].parent.mkdir(exist_ok=True)
        (db.compactar if nome == "repositorio" else db.copiar)(copias[-1], tmp_path / f"{nome}.db")
    quebrada = tmp_path / "quebrada.db"
    quebrada.write_bytes(copias[1].read_bytes()[:5000])  # o OneDrive ainda baixando
    destino = tmp_path / "novo" / "radar.db"
    assert onedrive.recuperar([copias[0], quebrada, tmp_path / "nao_existe.gz", copias[1]], destino) == copias[1]
    assert [p.name for p in destino.parent.iterdir()] == ["radar.db"]
    assert _ler(destino, "SELECT MAX(medido_em) FROM posts") == [("2026-12-29T10:00:00+00:00",)]
    with pytest.raises(FileExistsError):
        onedrive.recuperar(copias, destino)


def test_a_volta_nao_comeca_com_outro_pc_coletando(monkeypatch):
    from instavisao import vigia

    monkeypatch.setattr(onedrive, "outro_coletor", lambda *a, **k: ("PC-1", AGORA))
    monkeypatch.setattr(onedrive, "pasta", lambda *a: config.DATA_DIR)
    monkeypatch.setattr(vigia, "executar", lambda *a, **k: pytest.fail("não podia coletar"))
    monkeypatch.setattr(cli, "_contas_do_navegador", lambda _: ["principal"])
    monkeypatch.setattr(cli.db, "conectar", lambda *a: pytest.fail("não podia abrir a base"))
    r = CliRunner().invoke(cli.app, ["vigiar", "--volta"])
    assert r.exit_code == 3 and "PC-1" in r.output and "--assumir" in r.output
