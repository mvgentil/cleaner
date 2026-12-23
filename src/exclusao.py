"""Exclusão dos itens aprovados. Confere tudo de novo antes de tocar em qualquer arquivo."""
import os
import stat

import windows as win
from buscador import dentro, resumo


class Recusado(Exception):
    """O item não passou na conferência e nada dele foi apagado."""


SENSIVEIS = (".ssh", ".aws", ".gnupg", ".kube", "OneDrive")


def conferir_caminho(p, casa, protegidos=()):
    """Só aceita algo dentro da pasta do usuário, nunca as pastas principais dela."""
    if not os.path.isabs(p) or os.path.normpath(p) != p:
        raise Recusado("caminho inválido")
    if not dentro(p, casa) or len(os.path.relpath(p, casa).split("\\")) < 2:
        raise Recusado("local protegido")
    for s in [os.path.join(casa, x) for x in SENSIVEIS] + list(protegidos):
        if dentro(p, s) or dentro(s, p):
            raise Recusado("local protegido")
    atual = p
    while len(atual) > len(casa):
        try:
            if os.lstat(win.longo(atual)).st_file_attributes & win.REPARSE:
                raise Recusado("o caminho passa por um atalho para outro lugar")
        except FileNotFoundError:
            raise Recusado("não existe mais")
        except OSError as e:
            raise Recusado(f"sem acesso ({e.strerror})")
        atual = os.path.dirname(atual)


def medir(p):
    s = os.lstat(win.longo(p))
    if not stat.S_ISDIR(s.st_mode):
        return s.st_size, s.st_mtime, 1
    tam = novo = n = 0
    pilha = [win.longo(p)]
    while pilha:
        try:
            it = list(os.scandir(pilha.pop()))
        except OSError:
            continue
        for e in it:
            try:
                s = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if s.st_file_attributes & win.REPARSE:
                continue
            if s.st_file_attributes & 0x10:
                pilha.append(e.path)
            elif not s.st_file_attributes & win.NUVEM:
                tam, novo, n = tam + s.st_size, max(novo, s.st_mtime), n + 1
    return tam, novo, n


def _aberto(p):
    return os.path.isfile(win.longo(p)) and win.em_uso(p)


def conferir(item, casa, protegidos=(), unidade="C:\\"):
    if item["cat"] == "lixeira":
        if win.info_lixeira(unidade) != (item["tamanho"], item["arquivos"]):
            raise Recusado("a Lixeira mudou desde a varredura. Confira de novo")
        return
    if not item["paths"]:
        raise Recusado("nada para apagar")
    for p in item["paths"]:
        conferir_caminho(p, casa, protegidos)
    if item["estrito"]:
        ms = [medir(p) for p in item["paths"]]
        if (sum(m[0] for m in ms), max(m[1] for m in ms), sum(m[2] for m in ms)) != \
                (item["tamanho"], item["ultimo"], item["arquivos"]):
            raise Recusado("mudou desde a varredura. Faça outra para conferir")
        if len(item["paths"]) == 1 and _aberto(item["paths"][0]):
            raise Recusado("está aberto em outro programa")
    if item.get("manter"):
        fica = item["manter"]
        h = resumo(fica, item["tamanho"], True) if os.path.isfile(win.longo(fica)) else None
        if not h or h != resumo(item["paths"][0], item["tamanho"], True):
            raise Recusado("a cópia que ficaria não existe mais ou mudou")


def _remover_arquivo(p):
    try:
        os.unlink(p)
    except PermissionError:
        os.chmod(p, stat.S_IWRITE)  # arquivos somente leitura
        os.unlink(p)


def apagar(p):
    """Apaga de vez. Links são removidos sem tocar no destino. Devolve quantos arquivos ficaram."""
    p = win.longo(p)
    s = os.lstat(p)
    if s.st_file_attributes & win.REPARSE:
        os.rmdir(p) if s.st_file_attributes & 0x10 else os.unlink(p)
        return 0
    if not stat.S_ISDIR(s.st_mode):
        _remover_arquivo(p)
        return 0
    falhas = 0
    try:
        nomes = os.listdir(p)
    except OSError:
        return 1
    for n in nomes:
        try:
            falhas += apagar(p + "\\" + n)
        except FileNotFoundError:
            pass
        except OSError:
            falhas += 1
    if not falhas:
        try:
            os.rmdir(p)
        except OSError:
            falhas = 1
    return falhas


def excluir(item, casa, protegidos=(), unidade="C:\\"):
    """Devolve (situação, detalhe): 'excluido', 'lixeira', 'parcial', 'recusado' ou 'erro'."""
    try:
        conferir(item, casa, protegidos, unidade)
        if item["cat"] == "lixeira":
            win.esvaziar_lixeira(unidade)
            return "excluido", ""
        falhas = 0
        for p in item["paths"]:
            if item["estrito"] and _aberto(p):
                falhas += 1  # em grupos, pula só o que está em uso
            elif item["modo"] == "lixeira":
                win.para_lixeira(p)
            else:
                try:
                    falhas += apagar(p)
                except OSError:
                    falhas += 1
        if falhas:
            return "parcial", f"{falhas} arquivo(s) em uso ou sem permissão ficaram no lugar"
        return ("lixeira" if item["modo"] == "lixeira" else "excluido"), ""
    except Recusado as e:
        return "recusado", str(e)
    except OSError as e:
        return "erro", e.strerror or str(e)
