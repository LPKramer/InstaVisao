"""As janelas do Edge que a coleta abre, sem atrapalhar quem usa o PC (RADAR_NAV_JANELA no .env):

- fora (padrão): uma janela comum, aberta fora da área visível da tela;
- visivel: na tela, para acompanhar a coleta (o `--ver` dos comandos);
- oculta: sem janela nenhuma (o modo headless do Edge).

O Edge da coleta usa um perfil só dele: o Edge de uso pessoal, com as abas da pessoa, não é tocado. O login
(`navegador-login`, `navegador-abrir`) abre sempre na tela.

Mesmo fora da tela, a janela às vezes toma o teclado, ao abrir e também segundos depois: o que a pessoa digita iria para
ela. Por isso, enquanto o Edge da coleta está aberto, `GuardaDoFoco` olha a janela da frente e, se for a dele, devolve a
vez à que estava antes."""
import sys
import threading

LUGAR = {"fora": "-10000,-10000", "visivel": "80,60"}
LONGE = -5000  # com o zoom do Windows, -10000 pode ser lido como um número menor
INTERVALO = 0.02  # segundos entre uma olhada e outra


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
        for nome in ("IsWindowVisible", "IsIconic", "GetWindowTextLengthW"):
            getattr(self._u, nome).argtypes = [wintypes.HWND]
        self._u.GetWindow.argtypes, self._u.GetWindow.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
        self._u.GetShellWindow.restype = wintypes.HWND

    def na_frente(self):
        return self._u.GetForegroundWindow()

    def escondida(self, janela) -> bool:
        """A janela da coleta: do Edge e longe da tela, para cima e para a esquerda. Uma janela minimizada também fica
        longe (-32000), mas é da pessoa."""
        nome = self._ctypes.create_unicode_buffer(64)
        self._u.GetClassNameW(janela, nome, 64)
        if not nome.value.startswith("Chrome_WidgetWin") or self._u.IsIconic(janela):
            return False
        r = self._tipos.RECT()
        return bool(self._u.GetWindowRect(janela, self._ctypes.byref(r))) and max(r.left, r.top) < LONGE

    def serve(self, janela) -> bool:
        """Uma janela que a pessoa vê: aberta, não minimizada e com título."""
        return bool(self._u.IsWindowVisible(janela) and not self._u.IsIconic(janela)
                    and self._u.GetWindowTextLengthW(janela) and not self.escondida(janela))

    def proxima(self, janela):
        """A primeira que serve atrás desta; sem nenhuma, a área de trabalho."""
        while janela := self._u.GetWindow(janela, 2):  # GW_HWNDNEXT
            if self.serve(janela):
                return janela
        return self._u.GetShellWindow()

    def trazer(self, janela, no_lugar_de) -> None:
        """O Windows só deixa trocar a janela da frente quem divide a entrada com ela: a ligação dura só a troca."""
        minha, dela = self._k.GetCurrentThreadId(), self._u.GetWindowThreadProcessId(no_lugar_de, None)
        self._u.AttachThreadInput(minha, dela, True)
        try:
            self._u.SetForegroundWindow(janela)
        finally:
            self._u.AttachThreadInput(minha, dela, False)


def passo(tela, anterior):
    """Uma olhada: se a janela da coleta tomou a vez, devolve à `anterior` ou, se a pessoa a fechou ou minimizou, à
    próxima. Devolve a que vale como anterior agora."""
    atual = tela.na_frente()
    if not atual or atual == anterior:
        return anterior
    if not tela.escondida(atual):
        return atual
    if not anterior or not tela.serve(anterior):
        anterior = tela.proxima(atual)
    if anterior:
        tela.trazer(anterior, atual)
    return anterior


class GuardaDoFoco:
    """Do momento antes de o Edge abrir até ele fechar. Só age no modo `fora`; uma falha aqui nunca para a coleta."""

    def __init__(self, modo: str):
        self._fim = threading.Event()
        self._tela = Windows() if modo == "fora" and sys.platform == "win32" else None
        if self._tela is not None:
            threading.Thread(target=self._olhar, daemon=True, name="foco").start()

    def _olhar(self) -> None:
        anterior = None
        while not self._fim.wait(INTERVALO):
            try:
                anterior = passo(self._tela, anterior)
            except OSError:
                pass

    def parar(self) -> None:
        self._fim.set()
