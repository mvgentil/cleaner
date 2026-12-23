"""Busca arquivos e pastas que podem ser excluídos. Este módulo só lê o disco."""
import collections
import fnmatch
import hashlib
import os
import re
import threading
import time

import windows as win

MB = 1024 ** 2
DIA = 86400

MIN_GRANDE = 100 * MB
MIN_DUPLICADO = 20 * MB
MIN_PASTA = 20 * MB

CATEGORIAS = {
    "logs": "Logs e despejos de erro",
    "temp": "Temporários antigos",
    "cache": "Caches de programas",
    "projetos": "Dependências de projetos",
    "downloads": "Downloads parados",
    "duplicados": "Arquivos duplicados",
    "grandes": "Arquivos grandes",
    "lixeira": "Lixeira",
}

# (caminho relativo à pasta do usuário, nome, o que acontece se apagar)
CACHES = [
    (r"AppData\Local\npm-cache\_cacache", "Cache do npm", "O npm baixa de novo quando precisar."),
    (r"AppData\Local\npm-cache\_npx", "Ferramentas baixadas pelo npx",
     "São baixadas de novo no próximo uso. Feche antes os programas que rodam via npx."),
    (r"AppData\Local\pip\cache", "Cache do pip", "O pip baixa de novo quando precisar."),
    (r"AppData\Local\uv\cache", "Cache do uv",
     "O uv baixa de novo. Pode liberar menos que o indicado, porque divide arquivos com seus ambientes Python."),
    (r"AppData\Local\Yarn\Cache", "Cache do Yarn", "O Yarn baixa de novo quando precisar."),
    (r"AppData\Local\go-build", "Cache de compilação do Go", "É recriado na próxima compilação."),
    (r"AppData\Local\NuGet\v3-cache", "Cache do NuGet", "É baixado de novo quando precisar."),
    (r"AppData\Local\ms-playwright", "Navegadores do Playwright",
     "Os testes param até você rodar 'playwright install' de novo."),
    (r"AppData\Local\D3DSCache", "Cache de vídeo do DirectX", "É recriado ao abrir jogos e programas."),
    (r"AppData\Local\NVIDIA\DXCache", "Cache de vídeo da NVIDIA", "É recriado ao abrir jogos e programas."),
    (r".gradle\caches", "Cache do Gradle", "É baixado de novo na próxima compilação."),
    (r"AppData\Local\Google\Chrome\User Data\*\Cache", "Cache do Chrome",
     "Senhas e histórico ficam. Feche o Chrome antes."),
    (r"AppData\Local\Google\Chrome\User Data\*\Code Cache", "Cache de código do Chrome",
     "Senhas e histórico ficam. Feche o Chrome antes."),
    (r"AppData\Local\Microsoft\Edge\User Data\*\Cache", "Cache do Edge",
     "Senhas e histórico ficam. Feche o Edge antes."),
    (r"AppData\Local\Microsoft\Edge\User Data\*\Code Cache", "Cache de código do Edge",
     "Senhas e histórico ficam. Feche o Edge antes."),
    (r"AppData\Roaming\*\Cache", "Cache do programa", "É recriado pelo programa. Feche-o antes."),
    (r"AppData\Roaming\*\Code Cache", "Cache de código do programa", "É recriado pelo programa. Feche-o antes."),
    (r"AppData\Roaming\*\CachedData", "Cache do programa", "É recriado pelo programa. Feche-o antes."),
    (r"AppData\Roaming\*\CachedExtensionVSIXs", "Instaladores de extensões", "As extensões continuam instaladas."),
    (r".cache\*", "Cache de ferramenta",
     "É baixado de novo no próximo uso. Pode incluir modelos de IA, que demoram a baixar."),
]
PASTAS_DE_LOG = [
    (r"AppData\Local\CrashDumps", "Despejos de programas que travaram", "Só servem para investigar a falha."),
    (r".gemini\antigravity-cli\log", "Logs do Antigravity CLI", "Só servem para investigar problemas."),
]
EXT_LOG = {".log", ".output", ".dmp", ".mdmp", ".tmp", ".etl", ".trace"}
EXT_INSTALADOR = {".exe", ".msi", ".msix", ".iso", ".zip", ".rar", ".7z", ".gz", ".img"}
EXT_PROGRAMA = {".dll", ".exe", ".sys", ".pak", ".pyd", ".so", ".node", ".lib"}  # peças de programas
EXT_NUNCA = {".vhdx", ".vhd", ".vmdk", ".vdi", ".pst", ".ost", ".kdbx"}


class Item(dict):
    """Um candidato. 'paths' define exatamente o que será apagado."""


def novo_item(cat, titulo, paths, tamanho, motivo, modo, ultimo=0, arquivos=1, efeito="",
              estrito=True, manter=None, chave=None):
    base = chave or "|".join(sorted(p.lower() for p in paths))
    return Item(id=hashlib.sha256(f"{cat}|{base}".encode()).hexdigest()[:16], cat=cat, titulo=titulo,
                paths=paths, tamanho=tamanho, motivo=motivo, efeito=efeito, modo=modo, ultimo=ultimo,
                arquivos=arquivos, estrito=estrito, manter=manter)


def dentro(path, pasta):
    p, d = path.lower(), pasta.lower().rstrip("\\")
    return p == d or p.startswith(d + "\\")


class Busca:
    def __init__(self, casa, ignorar=(), agora=None):
        self.casa = os.path.abspath(casa)
        self.ignorar = [os.path.abspath(p) for p in ignorar]
        self.agora = agora or time.time()
        self.etapa = "Lendo as pastas"
        self.lidos = 0
        self.bytes = 0
        self.dirs = {}       # caminho -> [tamanho, mais recente, quantidade]
        self.filhos = collections.defaultdict(list)
        self.grandes = []    # (caminho, tamanho, modificado)
        self.topo = []       # arquivos soltos em Temp e Downloads
        self.itens = []
        self.usados = []

    # ---------- leitura ----------
    def _ler_pasta(self, d, soltos):
        tam = novo = n = 0
        subs, grandes, topo = [], [], []
        try:
            with os.scandir(win.longo(d)) as it:
                for e in it:
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    a = s.st_file_attributes
                    p = os.path.join(d, e.name)
                    if a & win.REPARSE:
                        continue  # links, junções e arquivos do OneDrive nunca são seguidos
                    if a & 0x10:
                        if not any(p.lower() == i.lower() for i in self.ignorar):
                            subs.append(p)
                        continue
                    if a & win.NUVEM:
                        continue
                    n += 1
                    tam += s.st_size
                    novo = max(novo, s.st_mtime)
                    if s.st_size >= MIN_DUPLICADO:
                        grandes.append((p, s.st_size, s.st_mtime))
                    if soltos:
                        topo.append((p, s.st_size, s.st_mtime))
        except OSError:
            pass
        return [tam, novo, n], subs, grandes, topo

    def ler(self, trabalhadores=8):
        pilha = [self.casa]
        cond = threading.Condition()
        ativos = 0
        especiais = {self.temp.lower(), self.downloads.lower()}

        def rodar():
            nonlocal ativos
            while True:
                with cond:
                    while not pilha and ativos:
                        cond.wait()
                    if not pilha:
                        cond.notify_all()
                        return
                    lote = [pilha.pop() for _ in range(min(32, len(pilha)))]
                    ativos += 1
                saida = [(d, *self._ler_pasta(d, d.lower() in especiais)) for d in lote]
                with cond:
                    for d, info, subs, grandes, topo in saida:
                        self.dirs[d] = info
                        if subs:
                            self.filhos[d] = subs
                            pilha.extend(subs)
                        self.grandes += grandes
                        self.topo += topo
                        self.lidos += info[2]
                        self.bytes += info[0]
                    ativos -= 1
                    cond.notify_all()

        ts = [threading.Thread(target=rodar, daemon=True) for _ in range(trabalhadores)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        # soma das folhas para a raiz
        for d in sorted(self.dirs, key=len, reverse=True):
            if d == self.casa:
                continue
            pai, eu = self.dirs.get(os.path.dirname(d)), self.dirs[d]
            if pai:
                pai[0] += eu[0]
                pai[1] = max(pai[1], eu[1])
                pai[2] += eu[2]

    # ---------- utilidades ----------
    @property
    def temp(self):
        return os.path.join(self.casa, r"AppData\Local\Temp")

    @property
    def downloads(self):
        return os.path.join(self.casa, "Downloads")

    def rel(self, p):
        return os.path.relpath(p, self.casa)

    def dias(self, t):
        return int((self.agora - t) / DIA)

    def livre(self, p):
        return not any(dentro(p, u) or dentro(u, p) for u in self.usados)

    def pessoal(self, p):
        """Fora de AppData e de pastas ocultas de programas."""
        partes = self.rel(p).split("\\")
        return partes[0].lower() != "appdata" and not any(x.startswith(".") for x in partes[:-1]) \
            and not {"node_modules", "site-packages"} & set(partes[:-1])

    def add(self, item):
        self.itens.append(item)
        self.usados += item["paths"]

    def add_pasta(self, cat, titulo, d, motivo, modo, **kw):
        tam, novo, n = self.dirs[d]
        self.add(novo_item(cat, titulo, [d], tam, motivo, modo, ultimo=novo, arquivos=n, **kw))

    def expandir(self, padrao):
        atuais = [self.casa]
        for parte in padrao.split("\\"):
            atuais = [f for d in atuais for f in self.filhos.get(d, ())
                      if fnmatch.fnmatch(os.path.basename(f).lower(), parte.lower())]
        return atuais

    # ---------- regras ----------
    def regra_logs(self):
        for padrao, nome, efeito in PASTAS_DE_LOG:
            for d in self.expandir(padrao):
                if self.dirs[d][0] >= MIN_PASTA:
                    self.add_pasta("logs", nome, d, "Registros antigos de erros e execução.", "definitivo",
                                   efeito=efeito, estrito=False)
        for p, tam, mod in self.grandes:
            nome = os.path.basename(p)
            # 000123.log é banco LevelDB, não é log
            if tam < MIN_GRANDE or os.path.splitext(nome)[1].lower() not in EXT_LOG \
                    or re.fullmatch(r"\d+\.log", nome) or self.pessoal(p) or not self.livre(p):
                continue
            self.add(novo_item("logs", nome, [p], tam, "Arquivo de registro muito grande.", "definitivo",
                               ultimo=mod, efeito="Normalmente só serve para investigar uma falha."))

    def regra_temp(self):
        corte = self.agora - 3 * DIA
        entradas = [(p, t, m, 1) for p, t, m in self.topo if os.path.dirname(p).lower() == self.temp.lower()]
        # a pasta 'claude' guarda sessões abertas: só logs gigantes dela são sugeridos
        entradas += [(d, *self.dirs[d]) for d in self.filhos.get(self.temp, ())
                     if os.path.basename(d).lower() != "claude"]
        velhos = [e for e in entradas if 0 < e[2] < corte and self.livre(e[0])]
        pequenos = []
        for p, tam, mod, n in velhos:
            if tam >= 50 * MB:
                self.add(novo_item("temp", os.path.basename(p), [p], tam, "Sobra temporária sem uso recente.",
                                   "definitivo", ultimo=mod, arquivos=n))
            else:
                pequenos.append((p, tam, mod, n))
        if pequenos:
            self.add(novo_item("temp", f"{len(pequenos)} sobras temporárias pequenas", [e[0] for e in pequenos],
                               sum(e[1] for e in pequenos), "Nenhuma foi alterada nos últimos 3 dias.",
                               "definitivo", ultimo=max(e[2] for e in pequenos),
                               arquivos=sum(e[3] for e in pequenos)))

    def regra_caches(self):
        for padrao, nome, efeito in CACHES:
            for d in self.expandir(padrao):
                if self.dirs[d][0] < MIN_PASTA or not self.livre(d):
                    continue
                titulo = nome
                if padrao.startswith(r"AppData\Roaming\*"):
                    titulo = f"{nome} {os.path.basename(os.path.dirname(d))}".replace("do programa ", "do ")
                elif padrao == r".cache\*":
                    titulo = f"Cache de {os.path.basename(d)}"
                self.add_pasta("cache", titulo, d, "Cópias que o programa sabe recriar.", "definitivo",
                               efeito=efeito, estrito=False)

    def regra_projetos(self):
        for d in list(self.dirs):
            nome, pai = os.path.basename(d).lower(), os.path.dirname(d)
            if nome not in ("node_modules", ".venv", "venv", ".next", "target") \
                    or self.dirs[d][0] < MIN_PASTA or not self.pessoal(d):
                continue
            tem = lambda *a: any(os.path.exists(win.longo(os.path.join(pai, x))) for x in a)
            if nome in ("node_modules", ".next") and tem("package.json"):
                efeito = "Para usar o projeto de novo, rode a instalação ou a compilação dele."
            elif nome in (".venv", "venv") and os.path.exists(win.longo(os.path.join(d, "pyvenv.cfg"))):
                efeito = "Para usar o projeto de novo, recrie o ambiente." \
                    if tem("requirements.txt", "pyproject.toml", "Pipfile", "environment.yml") else \
                    "Atenção: não achei a lista de pacotes deste projeto, então recriar pode dar trabalho."
            elif nome == "target" and tem("Cargo.toml"):
                efeito = "É recriada na próxima compilação."
            else:
                continue
            if self.livre(d):
                self.add_pasta("projetos", f"{os.path.basename(d)} de {os.path.basename(pai)}", d,
                               "Pacotes e compilações do projeto. Seu código não está aqui.", "definitivo",
                               efeito=efeito, estrito=False)

    def regra_downloads(self):
        for p, tam, mod in self.topo:
            if os.path.dirname(p).lower() != self.downloads.lower() or not self.livre(p):
                continue
            ext, dias = os.path.splitext(p)[1].lower(), self.dias(mod)
            if ext not in EXT_NUNCA and dias > 30 and (
                    tam >= MIN_DUPLICADO or (ext in EXT_INSTALADOR and tam >= 5 * MB)):
                tipo = "Instalador ou pacote" if ext in EXT_INSTALADOR else "Arquivo"
                self.add(novo_item("downloads", os.path.basename(p), [p], tam,
                                   f"{tipo} parado em Downloads há {dias} dias.", "lixeira", ultimo=mod))
        for d in self.filhos.get(self.downloads, ()):
            tam, novo, _ = self.dirs[d]
            if tam >= 50 * MB and self.dias(novo) > 30 and self.livre(d):
                self.add_pasta("downloads", os.path.basename(d), d,
                               f"Pasta parada em Downloads há {self.dias(novo)} dias.", "lixeira")

    def _candidatos_pessoais(self):
        return [(p, t, m) for p, t, m in self.grandes
                if self.pessoal(p) and self.livre(p) and os.path.splitext(p)[1].lower() not in EXT_NUNCA
                and (dentro(p, self.downloads) or os.path.splitext(p)[1].lower() not in EXT_PROGRAMA)]

    def regra_duplicados(self):
        grupos = collections.defaultdict(list)
        for p, tam, mod in self._candidatos_pessoais():
            grupos[tam].append((p, mod))
        for tam, lista in grupos.items():
            if len(lista) < 2:
                continue
            for completo in (False, True):  # amostra primeiro, conteúdo inteiro só se a amostra bater
                novos = collections.defaultdict(list)
                for p, mod in lista:
                    h = resumo(p, tam, completo)
                    if h:
                        novos[h].append((p, mod))
                lista = [x for g in novos.values() if len(g) > 1 for x in g]
                if not lista:
                    break
            else:
                for iguais in novos.values():
                    unicos = {}
                    for p, mod in iguais:
                        s = os.stat(win.longo(p))
                        unicos.setdefault((s.st_dev, s.st_ino), (p, mod))  # hardlinks não ocupam duas vezes
                    if len(unicos) < 2:
                        continue
                    ordem = sorted(unicos.values(), key=lambda x: (dentro(x[0], self.downloads), x[1], len(x[0])))
                    fica = ordem[0][0]
                    self.usados.append(fica)  # a cópia que fica nunca aparece como sugestão
                    for p, mod in ordem[1:]:
                        self.add(novo_item("duplicados", os.path.basename(p), [p], tam,
                                           "Conteúdo idêntico a outro arquivo.", "lixeira", ultimo=mod, manter=fica))

    def regra_grandes(self):
        for p, tam, mod in self._candidatos_pessoais():
            if tam >= MIN_GRANDE:
                self.add(novo_item("grandes", os.path.basename(p), [p], tam,
                                   "Arquivo seu que ocupa muito espaço. Abra o local e confira antes de decidir.",
                                   "lixeira", ultimo=mod, efeito="Pode ser a única cópia."))

    def executar(self):
        self.ler()
        self.etapa = "Escolhendo o que sugerir"
        for regra in (self.regra_logs, self.regra_temp, self.regra_caches, self.regra_projetos,
                      self.regra_downloads):
            regra()
        self.etapa = "Comparando arquivos duplicados"
        self.regra_duplicados()
        self.regra_grandes()
        self.itens.sort(key=lambda i: -i["tamanho"])
        return self.itens


def resumo(p, tam, completo):
    h = hashlib.sha256()
    try:
        with open(win.longo(p), "rb") as f:
            if completo:
                while b := f.read(4 * MB):
                    h.update(b)
            else:
                h.update(f.read(65536))
                f.seek(max(0, tam - 65536))
                h.update(f.read(65536))
    except OSError:
        return None
    return h.hexdigest()


def item_lixeira(unidade):
    tam, n = win.info_lixeira(unidade)
    if not n:
        return None
    return novo_item("lixeira", "Esvaziar a Lixeira do Windows", [], tam,
                     "Itens que você já jogou fora e ainda ocupam o disco.", "definitivo", arquivos=n,
                     efeito="Depois disso não dá mais para restaurar.", chave="lixeira")


def avisos(casa):
    """Ocupam muito espaço, mas o app não apaga: exigem o programa dono deles."""
    raiz = os.path.splitdrive(casa)[0] + "\\"
    fixos = [
        (os.path.join(casa, r"AppData\Local\Docker\wsl\disk\docker_data.vhdx"), "Disco do Docker",
         "Guarda imagens, contêineres e volumes, que podem ter bancos de dados. Veja a aba Docker "
         "para limpar por dentro e depois compactar."),
        (raiz + "hiberfil.sys", "Arquivo de hibernação",
         "Para remover, desligue a hibernação com 'powercfg /h off' como administrador. "
         "Você perde a hibernação e a inicialização rápida."),
        (raiz + "pagefile.sys", "Memória virtual do Windows", "O Windows precisa dele. Deixe como está."),
    ]
    pacotes = os.path.join(casa, r"AppData\Local\Packages")
    try:
        for n in os.listdir(pacotes):
            p = os.path.join(pacotes, n, "LocalState", "ext4.vhdx")
            if os.path.exists(p):
                fixos.append((p, f"Linux no Windows ({n.split('_')[0].split('.')[-1]})",
                              "Tem os arquivos do seu Linux. Limpe por dentro dele."))
    except OSError:
        pass
    saida = []
    for p, nome, texto in fixos:
        try:
            # scandir lê tamanho até de arquivos bloqueados pelo sistema
            with os.scandir(os.path.dirname(p)) as it:
                tam = next((e.stat(follow_symlinks=False).st_size for e in it
                            if e.name.lower() == os.path.basename(p).lower()), 0)
        except OSError:
            continue
        if tam >= 500 * MB:
            saida.append({"nome": nome, "path": p, "tamanho": tam, "texto": texto})
    return sorted(saida, key=lambda a: -a["tamanho"])
