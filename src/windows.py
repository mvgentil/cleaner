"""Chamadas ao Windows: Lixeira, arquivos em uso e caminhos longos."""
import ctypes
import os
import shutil
import winreg
from ctypes import wintypes

REPARSE = 0x400
NUVEM = 0x1000 | 0x40000 | 0x400000  # arquivos que só existem na nuvem

shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _Op(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", ctypes.c_void_p),
                ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_ushort), ("fAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]


class _Info(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]


kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_Op)]
shell32.SHQueryRecycleBinW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_Info)]
shell32.SHEmptyRecycleBinW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.DWORD]


def longo(p):
    p = os.path.abspath(p) if not p.startswith("\\\\?\\") else p
    return p if p.startswith("\\\\") else "\\\\?\\" + p


def em_uso(p):
    """Tenta abrir com exclusividade. Falha se qualquer programa estiver com o arquivo aberto."""
    h = kernel32.CreateFileW(longo(p), 0x80000000, 0, None, 3, 0, None)
    if h == ctypes.c_void_p(-1).value:
        return ctypes.get_last_error() in (32, 33)
    kernel32.CloseHandle(h)
    return False


def para_lixeira(p):
    if len(p) >= 260:
        raise OSError("o caminho é longo demais para a Lixeira")
    origem = ctypes.create_unicode_buffer(p + "\0")
    # desfazer | sem confirmação | silencioso | sem janela de erro | avisar se for apagar de vez
    op = _Op(None, 3, ctypes.addressof(origem), None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000, False, None, None)
    r = shell32.SHFileOperationW(ctypes.byref(op))
    if op.fAborted:
        raise OSError("operação cancelada")
    if r or os.path.lexists(p):
        raise OSError(f"o Windows recusou o envio para a Lixeira (código {r})")


def info_lixeira(unidade):
    i = _Info(ctypes.sizeof(_Info), 0, 0)
    if shell32.SHQueryRecycleBinW(unidade, ctypes.byref(i)):
        return 0, 0
    return i.i64Size, i.i64NumItems


def esvaziar_lixeira(unidade):
    r = shell32.SHEmptyRecycleBinW(None, unidade, 7)
    if r:
        raise OSError(f"o Windows não conseguiu esvaziar a Lixeira (código {r & 0xFFFFFFFF:#x})")


user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]


def unica_instancia(nome):
    """O Windows solta a marca sozinho quando o programa termina."""
    kernel32.CreateMutexW(None, False, nome)
    return ctypes.get_last_error() != 183


def trazer_para_frente(titulo):
    h = user32.FindWindowW(None, titulo)
    if h:
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)
        user32.SetForegroundWindow(h)


def avisar(titulo, texto):
    user32.MessageBoxW(None, texto, titulo, 0x30 | 0x40000)


def discos():
    """Discos locais e removíveis com mídia. Unidades de rede ficam de fora."""
    saida, mapa = [], kernel32.GetLogicalDrives()
    for i in range(26):
        raiz = f"{chr(65 + i)}:\\"
        if not mapa >> i & 1 or kernel32.GetDriveTypeW(raiz) not in (2, 3):
            continue
        try:
            d = shutil.disk_usage(raiz)
        except OSError:
            continue
        if not d.total:
            continue
        nome = ctypes.create_unicode_buffer(261)
        kernel32.GetVolumeInformationW(raiz, nome, 261, None, None, None, None, 0)
        saida.append({"letra": raiz[0], "nome": nome.value, "total": d.total, "livre": d.free,
                      "removivel": kernel32.GetDriveTypeW(raiz) == 2, "nuvem": "google drive" in nome.value.lower()})
    return saida


def tema_escuro():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False
