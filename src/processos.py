"""Processos esquecidos: acha o que está preso em loop e encerra só o que for confirmado."""
import ctypes
import os
import time
from ctypes import wintypes

MB, GB, HORA = 1024 ** 2, 1024 ** 3, 3600
AMOSTRA = 4  # segundos entre as duas medições
# escrevendo agora E já escreveu muito: evita acusar uma cópia ou um download rápido
ESCRITA_AGORA, ESCRITA_TOTAL = 1 * MB, 2 * GB
# meio núcleo agora E na média da vida inteira, por mais de uma hora
CPU_MINIMA, CPU_IDADE = 0.5, HORA

NOMES = {"python.exe": "Python", "pythonw.exe": "Python", "node.exe": "Node.js", "powershell.exe": "PowerShell",
         "pwsh.exe": "PowerShell", "cmd.exe": "Prompt de Comando", "bash.exe": "Bash", "sh.exe": "Bash",
         "java.exe": "Java", "javaw.exe": "Java", "ffmpeg.exe": "FFmpeg", "bun.exe": "Bun", "deno.exe": "Deno",
         "git.exe": "Git", "ruby.exe": "Ruby", "php.exe": "PHP", "docker.exe": "Docker (comando)"}
# de dentro da pasta do Windows, só terminais e comandos podem ser encerrados
DO_WINDOWS_PERMITIDOS = {"cmd.exe", "powershell.exe", "wsl.exe", "ping.exe", "curl.exe", "tar.exe", "robocopy.exe"}

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")


class _Entrada(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("modulo", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("ppid", wintypes.DWORD), ("prioridade", ctypes.c_long), ("flags", wintypes.DWORD),
                ("nome", ctypes.c_wchar * 260)]


class _Io(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("lops", "eops", "oops", "lido", "escrito", "outro")]


class _Texto(ctypes.Structure):
    _fields_ = [("tamanho", ctypes.c_ushort), ("maximo", ctypes.c_ushort), ("ptr", ctypes.c_void_p)]


k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entrada)]
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_uint64)] * 4
k32.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Io)]
k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                           ctypes.POINTER(wintypes.DWORD)]
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                            ctypes.c_void_p]


class Recusado(Exception):
    pass


def _tempos(h):
    c, s, k, u = (ctypes.c_uint64() for _ in range(4))
    if not k32.GetProcessTimes(h, c, s, k, u):
        return 0, 0
    return c.value, (k.value + u.value) / 1e7


def _caminho(h):
    b, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    return b.value if k32.QueryFullProcessImageNameW(h, 0, b, n) else ""


def _sessao(pid):
    s = wintypes.DWORD()
    return s.value if k32.ProcessIdToSessionId(pid, ctypes.byref(s)) else -1


def foto():
    """pid -> dados. 'criado' vale 0 quando o Windows não deixa ver o processo."""
    saida, minha = {}, _sessao(os.getpid())
    snap = k32.CreateToolhelp32Snapshot(2, 0)
    e = _Entrada(dwSize=ctypes.sizeof(_Entrada))
    ok = k32.Process32FirstW(snap, e)
    while ok:
        p = {"ppid": e.ppid, "nome": e.nome, "criado": 0, "cpu": 0, "escrito": 0, "exe": ""}
        h = k32.OpenProcess(0x1000, False, e.pid) if e.pid and _sessao(e.pid) == minha else None
        if h:
            io = _Io()
            p["criado"], p["cpu"] = _tempos(h)
            p["exe"] = _caminho(h)
            if k32.GetProcessIoCounters(h, io):
                p["escrito"] = io.escrito
            k32.CloseHandle(h)
        saida[e.pid] = p
        ok = k32.Process32NextW(snap, e)
    k32.CloseHandle(snap)
    return saida


def protegidos(ps, eu=None):
    """O Cleaner, quem o abriu e tudo o que ele abriu."""
    eu = eu or os.getpid()
    fora, p = {eu}, eu
    while p in ps and ps[p]["ppid"] in ps and ps[p]["ppid"] not in fora:
        p = ps[p]["ppid"]
        fora.add(p)
    filhos, novos = {eu}, {eu}
    while novos:
        novos = {q for q, d in ps.items() if d["ppid"] in novos} - filhos
        filhos |= novos
    return fora | filhos


def janelas():
    """Processos com janela visível e com título."""
    u32, donos = ctypes.WinDLL("user32"), set()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def ver(h, _):
        if u32.IsWindowVisible(wintypes.HWND(h)) and u32.GetWindowTextLengthW(wintypes.HWND(h)):
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(wintypes.HWND(h), ctypes.byref(pid))
            donos.add(pid.value)
        return True

    u32.EnumWindows(ver, 0)
    return donos


def em_uso(pid, ps, com_janela):
    """Programa aberto na tela, ou uma parte dele (o Chrome, por exemplo, são vários processos).
    Terminais e linguagens não contam: um loop pode estar rodando em uma janela esquecida."""
    nome = ps[pid]["nome"].lower()
    if nome in NOMES:
        return False
    for _ in range(20):
        if pid in com_janela:
            return True
        pid = ps[pid]["ppid"]
        if pid not in ps or ps[pid]["nome"].lower() != nome:
            return False
    return False


def pode_encerrar(nome, exe):
    if not exe:
        return False
    windows = os.environ.get("SystemRoot", r"C:\Windows").lower() + "\\"
    return not exe.lower().startswith(windows) or nome.lower() in DO_WINDOWS_PERMITIDOS


def avaliar(a, b, segundos, agora, fora=(), com_janela=()):
    """Compara duas fotos e devolve só os suspeitos, os órfãos primeiro."""
    saida = []
    for pid, p in b.items():
        antes = a.get(pid)
        if not p["criado"] or not antes or antes["criado"] != p["criado"] or pid in fora \
                or not pode_encerrar(p["nome"], p["exe"]):
            continue
        desde = p["criado"] / 1e7 - 11644473600
        idade = max(1, agora - desde)
        cpu = (p["cpu"] - antes["cpu"]) / segundos
        escreve = (p["escrito"] - antes["escrito"]) / segundos
        sinais = []
        if escreve >= ESCRITA_AGORA and p["escrito"] >= ESCRITA_TOTAL \
                and not em_uso(pid, b, com_janela):  # a contagem inclui conversa interna entre processos
            sinais.append("escrita")
        if cpu >= CPU_MINIMA and p["cpu"] / idade >= CPU_MINIMA and idade >= CPU_IDADE:
            sinais.append("cpu")
        if not sinais:
            continue
        pai = b.get(p["ppid"])
        # o Windows reaproveita números: um "pai" mais novo que o filho não é o pai
        orfao = not pai or bool(pai["criado"] and pai["criado"] > p["criado"])
        saida.append({"pid": pid, "criado": str(p["criado"]), "arquivo": p["nome"],
                      "nome": NOMES.get(p["nome"].lower(), p["nome"].rsplit(".", 1)[0]), "exe": p["exe"],
                      "desde": desde, "sinais": sinais, "nucleos": round(cpu, 1), "horas_cpu": p["cpu"] / HORA,
                      "escreve": int(escreve), "escrito": p["escrito"], "orfao": orfao,
                      "aberto_por": "" if orfao else pai["nome"]})
    return sorted(saida, key=lambda i: (not i["orfao"], "escrita" not in i["sinais"], -i["nucleos"]))


def _comando_e_pasta(pid):
    comando = pasta = ""
    h = k32.OpenProcess(0x1000, False, pid)
    if h:
        b = ctypes.create_string_buffer(70000)
        if ntdll.NtQueryInformationProcess(h, 60, b, len(b), None) == 0:
            t = _Texto.from_buffer(b)
            comando = ctypes.wstring_at(t.ptr, t.tamanho // 2) if t.ptr else ""
        k32.CloseHandle(h)
    h = k32.OpenProcess(0x410, False, pid)
    if h:
        def ler(onde, tipo):
            v = tipo()
            if not onde or not k32.ReadProcessMemory(h, onde, ctypes.byref(v), ctypes.sizeof(v), None):
                raise OSError
            return v
        try:
            info = (ctypes.c_void_p * 6)()
            if ntdll.NtQueryInformationProcess(h, 0, info, ctypes.sizeof(info), None) == 0:
                parametros = ler(info[1] + 0x20, ctypes.c_void_p).value
                t = ler(parametros + 0x38, _Texto)
                pasta = ler(t.ptr, ctypes.c_wchar * (t.tamanho // 2)).value.rstrip("\\")
        except (OSError, TypeError, ValueError):
            pass  # nem todo processo deixa ler a pasta
        k32.CloseHandle(h)
    return comando.strip()[:600], pasta


def medir():
    a, t = foto(), time.monotonic()
    time.sleep(AMOSTRA)
    b = foto()
    itens = avaliar(a, b, time.monotonic() - t, time.time(), protegidos(b), janelas())
    for i in itens:
        i["comando"], i["pasta"] = _comando_e_pasta(i["pid"])
    return itens, sum(1 for p in b.values() if p["criado"])


def encerrar(pid, criado):
    """Encerra só este processo, se ainda for o mesmo que foi mostrado. Devolve o nome dele."""
    ps = foto()
    if pid not in ps:
        raise Recusado("Esse processo já tinha terminado.")
    if pid in protegidos(ps):
        raise Recusado("O Cleaner depende desse processo.")
    h = k32.OpenProcess(0x1000 | 0x1 | 0x100000, False, pid)
    if not h:
        raise Recusado("O Windows não deixou encerrar esse processo.")
    try:
        if str(_tempos(h)[0]) != str(criado):
            raise Recusado("Esse processo já tinha terminado.")
        if not pode_encerrar(ps[pid]["nome"], _caminho(h)):
            raise Recusado("Processos do Windows não podem ser encerrados aqui.")
        if not k32.TerminateProcess(h, 1) or k32.WaitForSingleObject(h, 5000) != 0:
            raise Recusado("O Windows não conseguiu encerrar esse processo.")
    finally:
        k32.CloseHandle(h)
    return ps[pid]["nome"]
