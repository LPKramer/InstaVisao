"""Roda um script do PowerShell sem janela nenhuma: é como as tarefas do agendar.ps1 abrem o vigiar.ps1 e o transcrever.ps1.

O `-WindowStyle Hidden` do PowerShell não basta: com o Terminal do Windows como padrão, a janela só fica minimizada na
barra de tarefas, e fechá-la mata a volta no meio. Aqui o PowerShell nasce sem janela (CREATE_NO_WINDOW), e este programa
também não tem uma, porque a tarefa o abre pelo pythonw.exe. O andamento fica nos logs que os scripts gravam.

Uso: pythonw -m instavisao.sem_janela vigiar.ps1 -Volta -Horas 6
"""
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def comando(argumentos: list[str]) -> list[str]:
    """O script (sem caminho, o da pasta do projeto) e os argumentos dele, na linha do PowerShell."""
    script, *resto = argumentos
    return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(RAIZ / script), *resto]


def rodar(argumentos: list[str]) -> int:
    """Espera o script terminar e devolve o código de saída dele, que o Agendador de Tarefas mostra."""
    return subprocess.run(comando(argumentos), cwd=RAIZ, creationflags=subprocess.CREATE_NO_WINDOW).returncode


if __name__ == "__main__":
    sys.exit(rodar(sys.argv[1:]))
