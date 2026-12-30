"""A base no OneDrive da empresa: o que o Radar Reputação lê, a planilha para consulta e a cópia para trocar de PC.

Na pasta InstaVisao do OneDrive corporativo (ou na de RADAR_ONEDRIVE_DIR, no .env) ficam:

- instavisao.db: SQLite leve, só com as menções sobre energia e o que o Radar Reputação usa delas. A tabela `meta` diz
  quando foi gerado (`gerado_em`), até quando vai a coleta (`coletado_em`) e em que computador (`pc`);
- mencoes_energisa.xlsx: a planilha das menções (relatorio.py);
- backup/radar.db: a base inteira, uma vez por dia. Num computador novo, `recuperar-base` parte dela. Vai sem
  compactar porque o OneDrive da empresa não envia .gz nem .zip.

Cada arquivo é feito fora do OneDrive e troca o anterior de uma vez, para ninguém ler um pela metade. Só um computador
coleta por vez: dois dividiriam a base e usariam as mesmas contas do Instagram (`outro_coletor`)."""
import gzip
import os
import platform
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, db, relatorio

NOME_PASTA = "InstaVisao"
ARQUIVO_LEVE = "instavisao.db"
ARQUIVO_PLANILHA = "mencoes_energisa.xlsx"
ARQUIVO_BACKUP = Path("backup") / "radar.db"
HORAS_BACKUP = 20
HORAS_COLETOR = 24
TENTATIVAS, ESPERA = 4, 3  # segundos entre as tentativas de trocar um arquivo em uso

# O que vai para a base leve: os nomes são os da base, porque o Radar Reputação lê as duas do mesmo jeito.
COLUNAS = {
    "posts": ("rede", "post_id", "username", "tipo", "publicado_em", "legenda", "url", "curtidas", "comentarios",
              "visualizacoes", "interacoes_estimadas", "medido_em"),
    "mencoes": ("rede", "post_id", "sobre_energia", "cita_energisa", "tema", "setor", "sentimento", "alcance", "resumo",
                "analisada_em"),
    "cena": ("rede", "post_id", "escena", "icena"),
    "mencao_municipio": ("rede", "post_id", "ibge_id"),
    "contas": ("rede", "username", "nome", "seguidores"),
}
DE_ENERGIA = "SELECT rede, post_id FROM mencoes WHERE sobre_energia = 1"
FILTRO = {"contas": f"(rede, username) IN (SELECT rede, username FROM posts WHERE (rede, post_id) IN ({DE_ENERGIA}))"}


class SemOneDrive(RuntimeError):
    pass


class BaseMaisNova(RuntimeError):
    """O OneDrive tem a coleta de outro computador, mais nova que a daqui."""


def este_pc() -> str:
    return platform.node() or "sem nome"


# --- A pasta ---------------------------------------------------------------------------------

def _do_registro() -> str | None:
    """A pasta da conta corporativa, como o OneDrive a registrou no Windows."""
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts\Business1") as chave:
            return winreg.QueryValueEx(chave, "UserFolder")[0] or None
    except OSError:
        return None


def pasta(ambiente=os.environ) -> Path:
    """RADAR_ONEDRIVE_DIR ou a pasta InstaVisao da conta da empresa. O OneDrive pessoal nunca entra sozinho."""
    if escolhida := (ambiente.get("RADAR_ONEDRIVE_DIR") or "").strip():
        return Path(escolhida)
    for raiz in (ambiente.get("OneDriveCommercial"), _do_registro()):
        if raiz and Path(raiz).is_dir():
            return Path(raiz) / NOME_PASTA
    raise SemOneDrive("Não achei o OneDrive da empresa neste computador. Entre com a conta da empresa no OneDrive ou "
                      "ponha a pasta em RADAR_ONEDRIVE_DIR, no .env.")


# --- Os arquivos -----------------------------------------------------------------------------

def base_leve(con, destino: Path, pc: str | None = None, agora: datetime | None = None) -> int:
    """Grava a base leve em `destino` (que não pode existir) e devolve o número de menções."""
    agora = agora or datetime.now(timezone.utc)
    alvo = sqlite3.connect(destino)
    try:
        alvo.execute("PRAGMA journal_mode = DELETE")  # o WAL não abre em pasta de rede nem só de leitura
        for tabela, colunas in COLUNAS.items():
            tipos = {l[1]: l[2] for l in con.execute(f"PRAGMA table_info({tabela})")}
            chave = "rede, username" if tabela == "contas" else (
                "rede, post_id, ibge_id" if tabela == "mencao_municipio" else "rede, post_id")
            alvo.execute(f"CREATE TABLE {tabela} ({', '.join(f'{c} {tipos[c]}' for c in colunas)}, "
                         f"PRIMARY KEY ({chave}))")
            linhas = con.execute(f"SELECT {', '.join(colunas)} FROM {tabela} WHERE "
                                 + FILTRO.get(tabela, f"(rede, post_id) IN ({DE_ENERGIA})"))
            alvo.executemany(f"INSERT INTO {tabela} VALUES ({', '.join('?' * len(colunas))})", (tuple(l) for l in linhas))
        alvo.execute("CREATE TABLE meta (chave TEXT PRIMARY KEY, valor TEXT)")
        alvo.executemany("INSERT INTO meta VALUES (?, ?)", [
            ("gerado_em", agora.isoformat(timespec="seconds")), ("coletado_em", _coletado_em(con)),
            ("pc", pc or este_pc())])
        alvo.commit()
        return alvo.execute("SELECT COUNT(*) FROM mencoes").fetchone()[0]
    finally:
        alvo.close()


def _coletado_em(con) -> str | None:
    return con.execute("SELECT MAX(medido_em) FROM posts").fetchone()[0]


def _trocar(origem: Path, destino: Path, dormir) -> bool:
    """Copia para o lado do destino e troca de uma vez. O OneDrive não envia arquivos .tmp. False se o destino está
    aberto em outro programa."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_name(destino.name + ".tmp")
    shutil.copyfile(origem, parcial)
    for tentativa in range(TENTATIVAS):
        try:
            os.replace(parcial, destino)
            return True
        except PermissionError:
            if tentativa + 1 < TENTATIVAS:
                dormir(ESPERA)
    parcial.unlink(missing_ok=True)
    return False


def exportar(con, pasta_: Path, pc: str | None = None, agora: datetime | None = None, assumir: bool = False,
             aviso=print, dormir=time.sleep) -> dict:
    """Os três arquivos na pasta do OneDrive. Um arquivo em uso fica como estava e entra em `falhas`."""
    pc, agora = pc or este_pc(), agora or datetime.now(timezone.utc)
    la = ler_meta(pasta_)
    if la and la.get("pc") != pc and not assumir and (la.get("coletado_em") or "") > (_coletado_em(con) or ""):
        raise BaseMaisNova(f"O OneDrive tem a coleta do computador {la['pc']}, mais nova que a daqui "
                           f"({la['coletado_em'][:16]}). Nada foi trocado. Para usar a daqui: --assumir.")
    falhas, backup = [], pasta_ / ARQUIVO_BACKUP
    fazer_backup = not backup.exists() or agora.timestamp() - backup.stat().st_mtime > HORAS_BACKUP * 3600
    with tempfile.TemporaryDirectory(prefix="instavisao_") as provisoria:
        aqui = Path(provisoria)
        mencoes = base_leve(con, aqui / ARQUIVO_LEVE, pc, agora)
        relatorio.exportar(con, aqui / ARQUIVO_PLANILHA)
        prontos = [(aqui / ARQUIVO_LEVE, Path(ARQUIVO_LEVE)), (aqui / ARQUIVO_PLANILHA, Path(ARQUIVO_PLANILHA))]
        if fazer_backup:
            db.copiar(aqui / ARQUIVO_BACKUP.name, _caminho(con))
            prontos.append((aqui / ARQUIVO_BACKUP.name, ARQUIVO_BACKUP))
        for origem, nome in prontos:
            if not _trocar(origem, pasta_ / nome, dormir):
                falhas.append(nome.as_posix())
                aviso(f"{nome.as_posix()} está aberto em outro programa: ficou a versão anterior.")
    return {"mencoes": mencoes, "backup": fazer_backup and ARQUIVO_BACKUP.as_posix() not in falhas, "falhas": falhas}


def _caminho(con) -> Path:
    return Path(con.execute("PRAGMA database_list").fetchone()[2])


# --- Um computador por vez -------------------------------------------------------------------

def ler_meta(pasta_: Path) -> dict | None:
    """A tabela `meta` da base leve que está no OneDrive; None se não há base ou se ela não abre."""
    caminho = pasta_ / ARQUIVO_LEVE
    if not caminho.is_file():
        return None
    try:
        con = sqlite3.connect(f"{caminho.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        try:
            return dict(con.execute("SELECT chave, valor FROM meta").fetchall())
        finally:
            con.close()
    except sqlite3.Error:
        return None


def outro_coletor(pasta_: Path, pc: str | None = None, agora: datetime | None = None) -> tuple[str, datetime] | None:
    """O computador que exportou nas últimas HORAS_COLETOR horas e quando, se não é este."""
    meta = ler_meta(pasta_)
    if not meta or not meta.get("gerado_em") or meta.get("pc") == (pc or este_pc()):
        return None
    quando = datetime.fromisoformat(meta["gerado_em"])
    recente = (agora or datetime.now(timezone.utc)) - quando < timedelta(hours=HORAS_COLETOR)
    return (meta.get("pc") or "sem nome", quando) if recente else None


# --- Computador novo -------------------------------------------------------------------------

def recuperar(copias: list[Path], destino: Path | None = None, aviso=print) -> Path | None:
    """Refaz a base a partir da cópia com a coleta mais nova. Uma cópia que não abre (o OneDrive ainda baixando) é
    pulada. Não apaga uma base que já existe. Devolve a cópia usada, ou None se nenhuma serviu."""
    destino = Path(destino or config.DB_PATH)
    if destino.exists():
        raise FileExistsError(f"Já existe uma base em {destino}: apague ou renomeie antes.")
    destino.parent.mkdir(parents=True, exist_ok=True)
    melhor = None
    with tempfile.TemporaryDirectory(prefix="recuperar_", dir=destino.parent) as provisoria:
        for i, copia in enumerate(c for c in copias if Path(c).is_file()):
            aberta = Path(provisoria) / f"{i}.db"
            try:
                (db.descompactar if Path(copia).suffix == ".gz" else shutil.copyfile)(copia, aberta)
                con = sqlite3.connect(f"{aberta.as_uri()}?mode=ro", uri=True)
                try:
                    if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise sqlite3.DatabaseError("a base não passou na conferência")
                    ate = _coletado_em(con) or ""
                finally:
                    con.close()
            except (OSError, EOFError, gzip.BadGzipFile, sqlite3.Error) as erro:
                aviso(f"{copia} não serviu ({type(erro).__name__}: {erro})")
                continue
            aviso(f"{copia}: coleta até {ate[:16] or 'data desconhecida'}")
            if melhor is None or ate > melhor[0]:
                melhor = (ate, aberta, Path(copia))
        if melhor is None:
            return None
        os.replace(melhor[1], destino)
    return melhor[2]
