"""As tarefas agendadas não podem ter janela: com o Terminal do Windows como padrão, o `-WindowStyle Hidden` do PowerShell
só minimiza, e fechar a janela na barra de tarefas mata a coleta (aconteceu em 01/01/2027)."""
import ctypes
import subprocess
import sys
import time
from pathlib import Path

import pytest

from instavisao import sem_janela

RAIZ = Path(__file__).resolve().parent.parent
so_windows = pytest.mark.skipif(sys.platform != "win32", reason="janelas do Windows")


def _janelas_com(titulo: str) -> list[int]:
    achadas = []
    u = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def ver(janela, _):
        texto = ctypes.create_unicode_buffer(300)
        u.GetWindowTextW(ctypes.c_void_p(janela), texto, 300)
        if titulo in texto.value and u.IsWindowVisible(ctypes.c_void_p(janela)):
            achadas.append(janela)
        return True

    u.EnumWindows(ver, 0)
    return achadas


@so_windows
def test_roda_o_script_sem_janela_com_os_argumentos_e_o_codigo_dele(tmp_path):
    saida = tmp_path / "saida.txt"
    titulo = f"SEM-JANELA-{tmp_path.name}"
    script = tmp_path / "teste com espaço.ps1"
    script.write_text(
        "param([string]$Ate, [switch]$Volta)\n"
        f"$host.UI.RawUI.WindowTitle = '{titulo}'\n"
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n"
        "cmd /c exit 0\n"
        f"Set-Content '{saida}' \"$Ate $Volta $PWD\"\n"
        "Start-Sleep 2\nexit 7\n", encoding="utf-8-sig")
    pythonw = Path(sys.executable).with_name("pythonw.exe")  # como na tarefa agendada: sem console para herdar
    processo = subprocess.Popen([pythonw, "-m", "instavisao.sem_janela", str(script), "-Ate", "05:40", "-Volta"], cwd=RAIZ)
    vistas = []
    while processo.poll() is None:
        vistas += _janelas_com(titulo)
        time.sleep(0.05)
    assert processo.returncode == 7
    assert saida.read_text(encoding="utf-8-sig").strip().split(maxsplit=2) == ["05:40", "True", str(RAIZ)]
    assert vistas == []


def test_script_sem_caminho_e_o_da_pasta_do_projeto():
    assert sem_janela.comando(["vigiar.ps1", "-Volta"])[-2:] == [str(RAIZ / "vigiar.ps1"), "-Volta"]


def test_as_duas_tarefas_agendadas_abrem_sem_janela():
    agenda = (RAIZ / "agendar.ps1").read_text(encoding="utf-8-sig")
    acoes = [linha for linha in agenda.splitlines() if "New-ScheduledTaskAction" in linha]
    assert len(acoes) == 2 and all("$pythonw" in linha for linha in acoes)
    assert "-WindowStyle" not in agenda
    assert agenda.count("-m instavisao.sem_janela ") == 2
