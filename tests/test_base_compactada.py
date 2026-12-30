"""A base compactada para o GitHub (db.compactar e db.descompactar): a cópia inteira, igual na volta."""
import gzip
import sqlite3

import pytest

from instavisao import db


def _base(caminho):
    con = db.conectar(caminho)
    db.upsert_conta(con, {"username": "portalto", "nome": "Portal TO", "origem": "busca"})
    con.execute("INSERT INTO posts (rede, post_id, username, tipo, publicado_em, legenda, medido_em) VALUES "
                "('instagram', 'p1', 'portalto', 'Image', '2026-12-01T10:00:00+00:00', 'Falta de energia', 'x')")
    con.commit()
    return con


def test_compacta_com_a_base_aberta_e_volta_igual(tmp_path):
    original = tmp_path / "radar.db"
    con = _base(original)  # aberta, como com a vigilância gravando
    con.execute("INSERT INTO posts (rede, post_id, username, tipo, medido_em) VALUES "
                "('instagram', 'p2', 'portalto', 'Image', 'x')")
    con.commit()
    arquivo = tmp_path / "radar.db.gz"
    tamanho, compactada = db.compactar(arquivo, original)
    assert compactada == arquivo.stat().st_size and 0 < compactada < tamanho
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob("*.parcial"))
    primeira = arquivo.read_bytes()
    db.compactar(arquivo, original)
    assert arquivo.read_bytes() == primeira  # a mesma base dá o mesmo arquivo: o git não vê mudança
    refeita = tmp_path / "refeita" / "radar.db"
    refeita.parent.mkdir()
    assert db.descompactar(arquivo, refeita) == tamanho
    volta = sqlite3.connect(refeita)
    assert volta.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert [l[0] for l in volta.execute("SELECT post_id FROM posts ORDER BY post_id")] == ["p1", "p2"]
    volta.close()
    con.close()
    with gzip.open(arquivo) as f:
        assert f.read(16) == b"SQLite format 3\x00"


def test_descompactar_nao_apaga_a_base_que_existe(tmp_path):
    original = tmp_path / "radar.db"
    _base(original).close()
    arquivo = tmp_path / "radar.db.gz"
    db.compactar(arquivo, original)
    antes = original.read_bytes()
    with pytest.raises(FileExistsError):
        db.descompactar(arquivo, original)
    assert original.read_bytes() == antes
