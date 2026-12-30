"""As janelas do Edge que a coleta abre, sem atrapalhar quem usa o PC (RADAR_NAV_JANELA no .env):

- fora (padrão): uma janela comum, aberta fora da área visível da tela;
- visivel: na tela, para acompanhar a coleta (o `--ver` dos comandos);
- oculta: sem janela nenhuma (o modo headless do Edge).

O Edge da coleta usa um perfil só dele: o Edge de uso pessoal, com as abas da pessoa, não é tocado. O login
(`navegador-login`, `navegador-abrir`) abre sempre na tela.

Mesmo fora da tela, uma janela nova às vezes toma o teclado: o que a pessoa digita iria para ela. Por isso, enquanto o
Edge abre, `sem_tomar_o_foco` olha a janela da frente e, se for a da coleta, devolve a vez à que estava antes."""
import sys
import threading
import time
from contextlib import contextmanager

LUGAR = {"fora": "-10000,-10000", "visivel": "80,60"}
INTERVALO = 0.02  # segundos entre uma olhada e outra
SOBRA = 2.0  # segundos a mais, depois de o Edge abrir


def lugar(modo: str) -> list[str]:
    """A posição vai sempre dita: o Edge lembra a última do perfil, e a janela visível abriria fora da tela."""
    return [f"--window-position={LUGAR[modo]}"] if modo in LUGAR else []


def opcoes(modo: str) -> dict:
    """Os argumentos do Playwright que dependem da janela."""
    return {"headless": modo == "oculta", "args": lugar(modo)}


def abrir_edge(playwright, pasta, modo: str):
    """O Edge instalado, com o perfil da pasta, do mesmo jeito para todas as redes."""
    return playwright.chromium.launch_persistent_context(
        str(pasta), channel="msedge", locale="pt-BR", viewport={"width": 1280, "height": 900}, **opcoes(modo))


class Windows:
    """As poucas funções do Windows usadas aqui."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self._ctypes, self._tipos = ctypes, wintypes
        self._u, self._k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
        self._u.GetForegroundWindow.restype = wintypes.HWND
        self._u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self._u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self._u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self._u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        self._u.SetForegroundWindow.argtypes = [wintypes.HWND]

    def na_frente(self):
        return self._u.GetForegroundWindow()

    def escondida(self, janela) -> bool:
        """Uma janela do Edge toda fora dos monitores."""
        nome = self._ctypes.create_unicode_buffer(64)
        self._u.GetClassNameW(janela, nome, 64)
        if not nome.value.startswith("Chrome_WidgetWin"):
            return False
        r = self._tipos.RECT()
        if not self._u.GetWindowRect(janela, self._ctypes.byref(r)):
            return False
        x, y, largura, altura = (self._u.GetSystemMetrics(i) for i in (76, 77, 78, 79))  # a soma dos monitores
        return r.right <= x or r.left >= x + largura or r.bottom <= y or r.top >= y + altura

    def trazer(self, janela, no_lugar_de) -> None:
        """O Windows só deixa trocar a janela da frente quem divide a entrada com ela: a ligação dura só a troca."""
        minha, dela = self._k.GetCurrentThreadId(), self._u.GetWindowThreadProcessId(no_lugar_de, None)
        self._u.AttachThreadInput(minha, dela, True)
        try:
            self._u.SetForegroundWindow(janela)
        finally:
            self._u.AttachThreadInput(minha, dela, False)


def passo(tela, anterior):
    """Uma olhada: devolve a vez à janela `anterior` se a da coleta a tomou. Devolve a que vale como anterior agora."""
    atual = tela.na_frente()
    if not atual or atual == anterior:
        return anterior
    if tela.escondida(atual):
        if anterior:
            tela.trazer(anterior, atual)
        return anterior
    return atual


@contextmanager
def sem_tomar_o_foco(modo: str):
    """Em volta da abertura do Edge. Só age no modo `fora`; uma falha aqui nunca para a coleta."""
    tela = Windows() if modo == "fora" and sys.platform == "win32" else None
    if tela is None:
        yield
        return
    aberto = threading.Event()

    def olhar():
        anterior, fim = None, None
        try:
            while fim is None or time.monotonic() < fim:
                anterior = passo(tela, anterior)
                if fim is None and aberto.is_set():
                    fim = time.monotonic() + SOBRA
                time.sleep(INTERVALO)
        except OSError:
            pass

    threading.Thread(target=olhar, daemon=True, name="foco").start()
    try:
        yield
    finally:
        aberto.set()
