"""Módulo Git: acha os repositórios da pasta do usuário, lista as branches locais e exclui só as aprovadas.

Só usa o que já está no disco: não acessa a internet e nunca mexe nas branches do servidor.
"""
import concurrent.futures
import hashlib
import os
import re
import shutil
import subprocess

import windows as win

# pastas com cópias de terceiros; as ocultas são conferidas, mas não abertas
PULAR = {"node_modules", "venv", "site-packages", "$recycle.bin"}
CAMPOS = ("refname:lstrip=2", "objectname", "committerdate:unix", "HEAD", "worktreepath",
          "upstream:lstrip=2", "upstream:track", "contents:subject")


class Falha(Exception):
    pass


def programa():
    exe = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
    if not os.path.exists(exe):
        raise Falha("O Git não está instalado.")
    return exe


def rodar(repo, *args, limite=60):
    # variáveis GIT_* herdadas apontariam para outro repositório
    amb = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    # o teto impede que uma pasta .git quebrada leve ao repositório da pasta de cima
    amb.update(GIT_CEILING_DIRECTORIES=os.path.dirname(repo), GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    try:
        r = subprocess.run([programa(), *args], cwd=repo, env=amb, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=limite, stdin=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise Falha("O Git demorou demais para responder.")
    except OSError as e:
        raise Falha(f"Não consegui abrir a pasta ({e.strerror}).")
    if r.returncode:
        msg = r.stderr.strip()
        if "dubious ownership" in msg:
            raise Falha("O Git não lê este repositório porque a pasta pertence a outro usuário do Windows.")
        raise Falha(re.sub(r"^(fatal|error): ", "", msg.splitlines()[0])[:300] if msg else "O Git recusou o pedido.")
    return r.stdout


def achar(casa, ignorar=(), avisar=lambda pastas, repos: None):
    """Pastas que têm .git. Links e junções nunca são seguidos."""
    fora = {os.path.join(casa, "AppData").lower(), *(p.lower() for p in ignorar)}
    pilha, achados, lidas = [casa], [], 0
    while pilha:
        d = pilha.pop()
        oculta = d != casa and os.path.basename(d).startswith(".")
        try:
            with os.scandir(win.longo(d)) as it:
                for e in it:
                    if e.name.lower() == ".git":
                        achados.append(d)
                        continue
                    if oculta or e.name.lower() in PULAR:
                        continue
                    try:
                        a = e.stat(follow_symlinks=False).st_file_attributes
                    except OSError:
                        continue
                    p = os.path.join(d, e.name)
                    if a & 0x10 and not a & win.REPARSE and p.lower() not in fora:
                        pilha.append(p)
        except OSError:
            continue
        lidas += 1
        if lidas % 200 == 0:
            avisar(lidas, len(achados))
    avisar(lidas, len(achados))
    return achados


def _principal(repo, locais):
    """(branch principal local, referências dela), ou ("", []) se não der para saber."""
    try:
        remota = rodar(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD").strip()
        rodar(repo, "rev-parse", "-q", "--verify", remota + "^{commit}")
    except Falha:
        remota = ""
    nome = remota.removeprefix("refs/remotes/origin/")
    if not nome:
        nome = next((x for x in ("main", "master") if x in locais), "")
    return nome, (["refs/heads/" + nome] if nome in locais else []) + ([remota] if remota else [])


def ler_repo(repo):
    saida = {"path": repo, "nome": os.path.basename(repo) or repo, "principal": "", "erro": "", "branches": []}
    try:
        texto = rodar(repo, "for-each-ref", "--sort=committerdate", "refs/heads",
                      "--format=" + "%00".join(f"%({c})" for c in CAMPOS))
        linhas = [x.split("\0") for x in texto.split("\n") if x]
        principal, refs = _principal(repo, {x[0] for x in linhas})
        saida["principal"] = principal
        incorporadas = set()
        for r in refs:
            incorporadas |= set(rodar(repo, "for-each-ref", "--merged=" + r, "--format=%(refname:lstrip=2)",
                                      "refs/heads").split("\n"))
        for nome, sha, quando, atual, arvore, remota, situacao, assunto in linhas:
            presa = "atual" if atual == "*" else "worktree" if arvore else "principal" if nome == principal else ""
            # commits que somem com ela: fora da principal, dos remotos e das tags. Outras branches locais não
            # contam, porque podem ser excluídas junto.
            so_aqui = 0 if presa or nome in incorporadas else int(rodar(
                repo, "rev-list", "--count", "refs/heads/" + nome, "--not", *refs, "--remotes", "--tags"))
            saida["branches"].append({
                "id": hashlib.sha256(f"{repo.lower()}|{nome}|{sha}".encode()).hexdigest()[:16],
                "nome": nome, "sha": sha, "quando": int(quando or 0), "assunto": assunto, "presa": presa,
                "worktree": os.path.normpath(arvore) if presa == "worktree" else "",
                "incorporada": nome in incorporadas, "so_aqui": so_aqui, "remota": remota,
                "remota_sumiu": situacao == "[gone]"})
    except Falha as e:
        saida.update(erro=str(e), branches=[])
    return saida


def _comum(repo):
    """Pasta .git verdadeira. Worktrees dividem a mesma e não podem aparecer como outro repositório."""
    g = os.path.join(repo, ".git")
    if os.path.isdir(g):
        return g.lower() if os.path.exists(os.path.join(g, "HEAD")) else ""  # sem HEAD não é repositório
    try:
        return os.path.normpath(rodar(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).lower()
    except Falha:
        return ""  # worktree abandonado: o repositório dele não existe mais


def ler(casa, ignorar=(), avisar=lambda pastas, repos: None):
    saida = {"lido": True, "erro": "", "repos": []}
    try:
        programa()
        achados = achar(casa, ignorar, avisar)
        with concurrent.futures.ThreadPoolExecutor(8) as ex:
            unicos = {}
            # a pasta principal vem antes dos worktrees dela
            achados.sort(key=lambda r: (not os.path.isdir(os.path.join(r, ".git")), r.lower()))
            for repo, comum in zip(achados, ex.map(_comum, achados)):
                if comum:
                    unicos.setdefault(comum, repo)
            saida["repos"] = sorted(ex.map(ler_repo, unicos.values()), key=lambda r: (r["nome"].lower(), r["path"]))
    except Falha as e:
        saida["erro"] = str(e)
    return saida


def restaurar(repo, b):
    """Comando do PowerShell que recria a branch. Nomes de branch aceitam ; e $, por isso as aspas simples."""
    aspas = lambda t: "'" + t.replace("'", "''") + "'"
    return f"git -C {aspas(repo)} branch {aspas(b['nome'])} {b['sha']}"


def excluir(repo, aprovadas):
    """Relê o repositório e exclui o que continua igual. Gera (branch, situação, detalhe)."""
    agora = ler_repo(repo)
    atuais = {b["id"]: b for b in agora["branches"]}
    for b in aprovadas:
        a = atuais.get(b["id"])
        if agora["erro"]:
            yield b, "erro", agora["erro"].rstrip(".")
        elif not a or a["so_aqui"] != b["so_aqui"]:
            yield b, "recusado", "a branch mudou desde a leitura. Confira de novo"
        elif a["presa"]:
            yield b, "recusado", "a branch está em uso"
        else:
            try:
                rodar(repo, "branch", "-D", "--", b["nome"])
                yield b, "excluido", ""
            except Falha as e:
                yield b, "erro", str(e).rstrip(".")
