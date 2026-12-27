"""Testes em uma pasta falsa. Não tocam nos seus arquivos nem na Lixeira. Uso: python scripts/testes.py"""
import json, os, subprocess, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import app as modulo
import branches, buscador, docker_app, exclusao, processos, windows as win

VELHO = time.time() - 90 * 86400


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__)))
        self.addCleanup(self.t.cleanup)
        self.casa = os.path.join(self.t.name, "casa")
        for k, v in dict(MB=1024, MIN_GRANDE=100 * 1024, MIN_DUPLICADO=20 * 1024, MIN_PASTA=20 * 1024).items():
            p = mock.patch.object(buscador, k, v); p.start(); self.addCleanup(p.stop)

    def criar(self, rel, kb=1, letra=b"a", quando=VELHO):
        p = os.path.join(self.casa, rel)
        os.makedirs(win.longo(os.path.dirname(p)), exist_ok=True)
        with open(win.longo(p), "wb") as f:
            f.write(letra * int(kb * 1024))
        os.utime(win.longo(p), (quando, quando))
        return p

    def buscar(self):
        return buscador.Busca(self.casa).executar()

    def um(self, cat):
        r = [i for i in self.buscar() if i["cat"] == cat]
        self.assertEqual(len(r), 1, r)
        return r[0]

    def excluir(self, i):
        return exclusao.excluir(i, self.casa)


class Regras(Base):
    def test_log_gigante_mas_nao_banco(self):
        p = self.criar(r"AppData\Local\Temp\claude\x\a.output", 200, quando=time.time())
        self.criar(r"AppData\Roaming\X\leveldb\000003.log", 200)
        self.assertEqual(self.um("logs")["paths"], [p])

    def test_temp_recente_e_sessoes_ficam(self):
        v = self.criar(r"AppData\Local\Temp\velho.txt")
        self.criar(r"AppData\Local\Temp\novo.txt", quando=time.time())
        self.criar(r"AppData\Local\Temp\misto\velho.txt")
        self.criar(r"AppData\Local\Temp\misto\novo.txt", quando=time.time())
        self.criar(r"AppData\Local\Temp\claude\sessao.txt")
        self.assertEqual(self.um("temp")["paths"], [v])

    def test_node_modules_precisa_de_package_json(self):
        self.criar(r"Dev\a\node_modules\m\i.js", 50); self.criar(r"Dev\a\package.json")
        self.criar(r"Dev\b\node_modules\m\i.js", 50)
        self.assertEqual(self.um("projetos")["paths"], [os.path.join(self.casa, r"Dev\a\node_modules")])

    def test_duplicado_guarda_uma_copia_e_ela_nao_e_sugerida(self):
        a = self.criar(r"Videos\a.mp4", 200); b = self.criar(r"Downloads\sub\a.mp4", 200, quando=time.time())
        self.criar(r"Videos\outro.mp4", 200, b"z")
        itens = self.buscar()
        d = [i for i in itens if i["cat"] == "duplicados"]
        self.assertEqual([(d[0]["paths"], d[0]["manter"])], [([b], a)])
        self.assertNotIn([a], [i["paths"] for i in itens])

    def test_sem_sobreposicao_e_disco_virtual_fora(self):
        self.criar(r"Documents\vm.vhdx", 500); self.criar(r"Documents\OBS\libcef.dll", 500, b"d")
        self.criar(r"Downloads\pasta\g.bin", 500); self.criar(r"Videos\g.mp4", 300, b"q")
        self.criar(r"AppData\Local\pip\cache\x.body", 200)
        ps = [p for i in self.buscar() for p in i["paths"]]
        self.assertEqual(len(ps), 3)
        self.assertFalse(any("vhdx" in p for p in ps))
        for a in ps:
            for b in ps:
                self.assertFalse(a != b and buscador.dentro(a, b))


class Exclusao(Base):
    def test_apaga_so_o_item(self):
        self.criar(r"AppData\Local\pip\cache\x\y.body", 50); fica = self.criar(r"AppData\Local\pip\config.ini")
        i = self.um("cache")
        self.assertEqual(self.excluir(i)[0], "excluido")
        self.assertFalse(os.path.exists(i["paths"][0])); self.assertTrue(os.path.exists(fica))

    def test_juncao_nao_apaga_destino(self):
        fora = self.criar(r"Documents\importante.txt")
        self.criar(r"Dev\a\package.json"); self.criar(r"Dev\a\node_modules\m\i.js", 50)
        subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(self.casa, r"Dev\a\node_modules\link"),
                        os.path.dirname(fora)], check=True, capture_output=True)
        self.assertEqual(self.excluir(self.um("projetos"))[0], "excluido")
        self.assertTrue(os.path.exists(fora))

    def test_recusa_se_mudou(self):
        p = self.criar(r"Videos\g.mp4", 300); i = self.um("grandes")
        self.criar(r"Videos\g.mp4", 301)
        self.assertEqual(self.excluir(i)[0], "recusado"); self.assertTrue(os.path.exists(p))

    def test_recusa_arquivo_aberto(self):
        p = self.criar(r"AppData\Local\x\a.log", 300); i = self.um("logs")
        with open(p, "rb"):
            self.assertEqual(self.excluir(i), ("recusado", "está aberto em outro programa"))
        self.assertEqual(self.excluir(i)[0], "excluido")

    def test_arquivo_em_uso_no_cache_fica_parcial(self):
        p = self.criar(r"AppData\Local\pip\cache\preso", 50); self.criar(r"AppData\Local\pip\cache\solto", 50)
        i = self.um("cache")
        with open(p, "rb"):
            self.assertEqual(self.excluir(i)[0], "parcial")
        self.assertEqual(os.listdir(i["paths"][0]), ["preso"])

    def test_grupo_pula_so_o_aberto(self):
        a = self.criar(r"AppData\Local\Temp\a.txt"); b = self.criar(r"AppData\Local\Temp\b.txt")
        i = self.um("temp")
        with open(a, "rb"):
            self.assertEqual(self.excluir(i)[0], "parcial")
        self.assertTrue(os.path.exists(a)); self.assertFalse(os.path.exists(b))

    def test_recusa_duplicado_sem_a_outra_copia(self):
        a = self.criar(r"Videos\a.mp4", 50); b = self.criar(r"Videos\b\a.mp4", 50)
        i = self.um("duplicados"); os.remove(i["manter"])
        self.assertEqual(self.excluir(i)[0], "recusado"); self.assertTrue(os.path.exists(i["paths"][0]))

    def test_locais_protegidos(self):
        for r in ("", "Documents", r".ssh\id", r"OneDrive\a", r"Documents\..\..\x"):
            with self.assertRaises(exclusao.Recusado, msg=r):
                exclusao.conferir_caminho(os.path.join(self.casa, r) if r else self.casa, self.casa)
        with self.assertRaises(exclusao.Recusado):
            exclusao.conferir_caminho(r"C:\Windows\System32\x", self.casa)

    def test_somente_leitura_e_caminho_longo(self):
        p = self.criar("AppData\\Local\\pip\\cache\\" + "\\".join(["d" * 60] * 5) + "\\f", 50)
        os.chmod(win.longo(p), 0o444)
        i = self.um("cache")
        self.assertEqual(self.excluir(i), ("excluido", ""))

    def test_pessoal_vai_para_lixeira(self):
        p = self.criar(r"Videos\g.mp4", 300)
        with mock.patch.object(win, "para_lixeira") as m:
            self.assertEqual(self.excluir(self.um("grandes"))[0], "lixeira")
        m.assert_called_once_with(p)


def _c(id_, nome, imagem, projeto="", estado="exited"):
    return {"ID": id_, "Names": nome, "Image": imagem, "State": estado, "Size": "1MB",
            "Labels": f"a=b,com.docker.compose.project={projeto},c=d" if projeto else ""}


def _i(id_, repo, tag, usos, tam="100MB"):
    return {"ID": id_, "Repository": repo, "Tag": tag, "Containers": usos, "UniqueSize": tam}


DADOS = {
    "Containers": [_c("c1", "a-db", "docker.io/library/postgres:17", "a"), _c("c2", "a-api", "api", "a"),
                   _c("c3", "b-1", "redis:8", "b", "running"), _c("c4", "b-2", "redis:8", "b")],
    "Images": [_i("sha256:1", "postgres", "17", "1"), _i("sha256:2", "api", "latest", "1"),
               _i("sha256:3", "redis", "8", "2"), _i("sha256:4", "x/solta", "1", "0"),
               _i("sha256:5", "<none>", "<none>", "0")],
    "Volumes": [{"Name": "a_pg", "Size": "2.5GB", "Links": "1", "Labels": ""},
                {"Name": "solto", "Size": "10MB", "Links": "0", "Labels": ""}],
    "BuildCache": [{"InUse": "false", "Size": "3GB"}, {"InUse": "true", "Size": "9GB"}],
}


class Docker(unittest.TestCase):
    def itens(self):
        itens, self.presos = docker_app.montar(DADOS, {"solto": "2026"})
        return {i["titulo"].split(" 5")[0]: i for i in itens}

    def excluir(self, item, inspecao=None):
        chamadas = []
        def rodar(*a, **k):
            chamadas.append(a)
            return json.dumps([inspecao]) if "inspect" in a else "ID\nTotal:\t2.5GB\n"
        with mock.patch.object(docker_app, "rodar", rodar):
            r = docker_app.excluir(item)
        return r, [c for c in chamadas if "inspect" not in c]

    def test_sugere_so_o_que_esta_solto(self):
        i = self.itens()
        self.assertEqual(set(i), {"Cache de compilação do Docker", "Contêineres de a", "x/solta:1",
                                  "Imagem sem nome", "solto"})  # projeto b está ligado
        self.assertEqual(i["Cache de compilação do Docker"]["tamanho"], 3e9)
        self.assertIn("0,2 GB em imagens", i["Contêineres de a"]["efeito"])
        self.assertEqual([v["nome"] for v in self.presos], ["a_pg"])

    def test_apaga_so_o_alvo_e_sem_forcar(self):
        i = self.itens()
        self.assertEqual(self.excluir(i["x/solta:1"], {"Id": "sha256:4"})[1], [("image", "rm", "x/solta:1")])
        self.assertEqual(self.excluir(i["Imagem sem nome"], {"Id": "sha256:5", "RepoDigests": ["a@1", "b@1"]})[1],
                         [("image", "rm", "a@1", "b@1")])
        self.assertEqual(self.excluir(i["solto"], {"CreatedAt": "2026"})[1], [("volume", "rm", "solto")])
        self.assertEqual(self.excluir(i["Contêineres de a"], {"State": {"Running": False}})[1],
                         [("container", "rm", "c1", "c2")])
        self.assertEqual(self.excluir(i["Cache de compilação do Docker"]),
                         (("excluido", "", 2500000000), [("builder", "prune", "--all", "--force")]))

    def test_recusa_o_que_mudou(self):
        i = self.itens()
        for nome, agora in (("x/solta:1", {"Id": "outra"}), ("solto", {"CreatedAt": "2027"}),
                            ("Contêineres de a", {"State": {"Running": True}})):
            r, apagou = self.excluir(i[nome], agora)
            self.assertEqual((r[0], apagou), ("recusado", []))

    def test_docker_recusou(self):
        with mock.patch.object(docker_app, "rodar", side_effect=docker_app.Falha("em uso.")):
            self.assertEqual(docker_app.excluir(self.itens()["solto"]), ("erro", "em uso", 0))


def _p(ppid, idade_h, cpu_h=0, escrito=0, nome="python.exe", exe=r"C:\py\python.exe"):
    return {"ppid": ppid, "nome": nome, "criado": int((1e9 - idade_h * 3600 + 11644473600) * 1e7),
            "cpu": cpu_h * 3600, "escrito": escrito, "exe": exe}


class Processos(unittest.TestCase):
    GB = 1024 ** 3

    def avaliar(self, depois, cpu=4, escreve=0):
        antes = {k: {**v, "cpu": v["cpu"] - cpu, "escrito": v["escrito"] - escreve * 4} for k, v in depois.items()}
        return processos.avaliar(antes, depois, 4, 1e9)

    def test_acusa_loops(self):
        # gravação lenta e constante, sem pai; e processador ocupado por dias
        r = self.avaliar({1: _p(99, 5, 0, 28 * self.GB)}, cpu=0, escreve=1.6 * 1024 ** 2)
        self.assertEqual((r[0]["sinais"], r[0]["orfao"]), (["escrita"], True))
        self.assertEqual(self.avaliar({1: _p(99, 88, 82)})[0]["sinais"], ["cpu"])

    def test_nao_acusa_uso_normal(self):
        self.assertEqual(self.avaliar({1: _p(99, 0.5, 0.5)}), [])                       # começou há pouco
        self.assertEqual(self.avaliar({1: _p(99, 50, 2)}), [])                          # pico agora, média baixa
        self.assertEqual(self.avaliar({1: _p(99, 50, 48)}, cpu=0), [])                  # já parou
        self.assertEqual(self.avaliar({1: _p(99, 1, 0, 10 ** 8)}, 0, 5 * 1024 ** 2), [])  # cópia curta

    def test_programa_aberto_nao_e_acusado_por_escrita(self):
        ps = {1: _p(9, 50, 1, 600 * self.GB, "chrome.exe"), 2: _p(1, 50, 1, 600 * self.GB, "chrome.exe"),
              3: _p(9, 50, 1, 600 * self.GB), 4: _p(9, 50, 1, 600 * self.GB, "agente.exe")}
        antes = {k: {**v, "escrito": v["escrito"] - 40 * 1024 ** 2} for k, v in ps.items()}
        r = processos.avaliar(antes, ps, 4, 1e9, com_janela={1, 3})
        self.assertEqual({i["pid"] for i in r}, {3, 4})  # Python com janela continua suspeito

    def test_pai_e_numero_reaproveitado(self):
        ps = {1: _p(2, 50, 48), 2: _p(0, 60, nome="bash.exe"), 3: _p(4, 50, 48), 4: _p(0, 1, nome="outro.exe")}
        r = {i["pid"]: i for i in self.avaliar(ps, cpu=4)}
        self.assertEqual((r[1]["orfao"], r[1]["aberto_por"], r[3]["orfao"]), (False, "bash.exe", True))

    def test_windows_fica_fora_menos_terminais(self):
        self.assertFalse(processos.pode_encerrar("svchost.exe", r"C:\Windows\System32\svchost.exe"))
        self.assertFalse(processos.pode_encerrar("explorer.exe", r"C:\WINDOWS\explorer.exe"))
        self.assertFalse(processos.pode_encerrar("x.exe", ""))
        self.assertTrue(processos.pode_encerrar("cmd.exe", r"C:\Windows\System32\cmd.exe"))

    def test_protege_o_cleaner_e_a_familia(self):
        ps = {1: _p(0, 9), 2: _p(1, 8), 3: _p(2, 7), 4: _p(3, 6), 5: _p(1, 5)}
        self.assertEqual(processos.protegidos(ps, 2), {1, 2, 3, 4})
        eu = processos.foto()[os.getpid()]
        with self.assertRaises(processos.Recusado):
            processos.encerrar(os.getpid(), eu["criado"])

    def test_mede_e_encerra_um_loop_de_verdade(self):
        with tempfile.TemporaryDirectory() as t, \
                mock.patch.multiple(processos, AMOSTRA=1, CPU_IDADE=0, CPU_MINIMA=.2, protegidos=lambda ps: {os.getpid()}):
            f = subprocess.Popen([sys.executable, "-c", "while True: pass"], cwd=t)
            try:
                i = next(x for x in processos.medir()[0] if x["pid"] == f.pid)
                self.assertIn("while True: pass", i["comando"])
                self.assertEqual(os.path.realpath(i["pasta"]), os.path.realpath(t))
                self.assertFalse(i["orfao"])
                with self.assertRaises(processos.Recusado):
                    processos.encerrar(f.pid, int(i["criado"]) + 1)  # mesmo número, outro processo
                self.assertIsNone(f.poll())
                processos.encerrar(f.pid, i["criado"])
                self.assertIsNotNone(f.wait(5))
            finally:
                f.kill()
                f.wait()


class RepoFalso:
    """Repositórios de verdade em pasta temporária, sem depender da configuração do usuário."""
    def git(self, repo, *a):
        amb = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, env=amb,
                              check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()

    def commit(self, repo, msg):
        self.git(repo, "commit", "-q", "--allow-empty", "-m", msg)

    def repo(self, rel):
        r = os.path.join(self.casa, rel)
        os.makedirs(r)
        self.git(r, "init", "-q", "-b", "main")
        self.commit(r, "início")
        return r

    def ramo(self, repo, nome, commits=0):
        self.git(repo, "switch", "-q", "-c", nome)
        for k in range(commits):
            self.commit(repo, f"{nome} {k}")
        self.git(repo, "switch", "-q", "main")

    def nomes(self, repo):
        return set(self.git(repo, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads").split())


class Branches(RepoFalso, Base):
    def ler(self, repo):
        r = branches.ler_repo(repo)
        self.assertEqual(r["erro"], "")
        return {b["nome"]: b for b in r["branches"]}

    def test_acha_repositorios_sem_repetir_worktree(self):
        a = self.repo(r"Dev\a"); dentro = self.repo(r"Dev\a\sub"); oculto = self.repo(".dotfiles")
        self.repo(r"AppData\Local\x"); self.repo(r".ferramenta\copia"); self.repo(r"Dev\a\node_modules\m")
        os.makedirs(os.path.join(a, "quebrado", ".git"))
        self.ramo(a, "outra"); self.git(a, "worktree", "add", "-q", os.path.join(self.casa, r"Dev\0"), "outra")
        r = branches.ler(self.casa)
        self.assertEqual({x["path"] for x in r["repos"]}, {a, dentro, oculto})
        b = next(x for x in r["repos"] if x["path"] == a)["branches"]
        self.assertEqual({x["nome"]: x["presa"] for x in b}, {"main": "atual", "outra": "worktree"})

    def test_diz_o_que_se_perde(self):
        a = self.repo("a")
        self.ramo(a, "incorporada"); self.ramo(a, "só/aqui", 2)
        self.ramo(a, "enviada", 1); self.git(a, "update-ref", "refs/remotes/origin/enviada", "enviada")
        self.git(a, "branch", "gemea", "só/aqui")  # a outra cópia local não conta, porque pode sair junto
        self.git(a, "switch", "-q", "incorporada")
        b = self.ler(a)
        self.assertEqual(b["main"]["presa"], "principal")
        self.assertEqual({k: (v["incorporada"], v["so_aqui"]) for k, v in b.items() if not v["presa"]},
                         {"só/aqui": (False, 2), "gemea": (False, 2), "enviada": (False, 0)})

    def test_remota_excluida(self):
        a = self.repo("a"); self.ramo(a, "x", 1)
        for k, v in (("remote.origin.url", "nada"), ("remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"),
                     ("branch.x.remote", "origin"), ("branch.x.merge", "refs/heads/x")):
            self.git(a, "config", k, v)
        x = self.ler(a)["x"]
        self.assertEqual((x["remota"], x["remota_sumiu"], x["so_aqui"]), ("origin/x", True, 1))

    def test_exclui_so_a_aprovada_e_da_para_recriar(self):
        a = self.repo("com 'aspas'"); self.ramo(a, "a;$b'c", 1); self.ramo(a, "fica")
        b = self.ler(a)["a;$b'c"]
        self.assertEqual([x[1:] for x in branches.excluir(a, [b])], [("excluido", "")])
        self.assertEqual(self.nomes(a), {"main", "fica"})
        subprocess.run(["powershell", "-NoProfile", "-Command", branches.restaurar(a, b)], check=True, capture_output=True)
        self.assertEqual(self.ler(a)["a;$b'c"]["sha"], b["sha"])

    def test_recusa_o_que_mudou_ou_esta_em_uso(self):
        a = self.repo("a"); self.ramo(a, "andou"); self.ramo(a, "aberta")
        b = self.ler(a)
        self.git(a, "switch", "-q", "andou"); self.commit(a, "novo"); self.git(a, "switch", "-q", "aberta")
        self.assertEqual([x[1] for x in branches.excluir(a, [b["andou"], b["aberta"], b["main"]])], ["recusado"] * 3)
        self.assertEqual(self.nomes(a), {"main", "andou", "aberta"})


class Api(RepoFalso, Base):
    def setUp(self):
        super().setUp()
        for alvo, valor in (("item_lixeira", lambda u: None), ("avisos", lambda c: [])):
            p = mock.patch.object(modulo, alvo, valor); p.start(); self.addCleanup(p.stop)
        # os testes ficam dentro da pasta do app, que o app normalmente protege
        for alvo in ("AQUI", "PROGRAMA"):
            p = mock.patch.object(modulo, alvo, os.path.join(self.t.name, "app")); p.start(); self.addCleanup(p.stop)
        self.criar(r"AppData\Local\pip\cache\x", 50); self.criar(r"AppData\Local\uv\cache\x", 60)
        self.app = modulo.App(self.casa, os.path.join(self.t.name, "dados"))
        self.s = modulo.servidor(self.app, 0)
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.addCleanup(self.s.server_close); self.addCleanup(self.s.shutdown)

    def pedir(self, rota, corpo=None, **cab):
        h = {"X-Token": self.app.token, **cab}
        r = urllib.request.Request(f"http://127.0.0.1:{self.s.server_address[1]}{rota}", headers=h,
                                   data=None if corpo is None else json.dumps(corpo).encode())
        try:
            with urllib.request.urlopen(r) as x:
                return x.status, json.load(x)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def esperar(self):
        while self.app.ocupado:
            time.sleep(.01)
        return self.pedir("/api/estado")[1]

    def test_fluxo_completo(self):
        self.pedir("/api/buscar", {}); e = self.esperar()
        pip, uv = (next(i for i in e["itens"] if n in i["paths"][0]) for n in ("pip", "uv"))
        self.assertTrue(os.path.exists(pip["paths"][0]) and os.path.exists(uv["paths"][0]))  # buscar não apaga
        pedido = {"busca_id": e["busca_id"], "definitivo": False}
        self.assertEqual(self.pedir("/api/excluir", {**pedido, "aprovados": {}})[0], 400)
        self.assertEqual(self.pedir("/api/excluir", {**pedido, "aprovados": {"C:\\x": 1}})[0], 400)
        self.assertEqual(self.pedir("/api/excluir", {**pedido, "aprovados": {pip["id"]: 1}})[0], 400)
        self.assertEqual(self.pedir("/api/excluir", {**pedido, "busca_id": "x", "aprovados": {pip["id"]: pip["tamanho"]}})[0], 400)
        self.pedir("/api/manter", {"id": uv["id"], "valor": True})
        self.assertEqual(self.pedir("/api/excluir", {**pedido, "aprovados": {uv["id"]: uv["tamanho"]}})[0], 400)
        self.assertEqual(self.pedir("/api/excluir", {**pedido, "aprovados": {pip["id"]: pip["tamanho"]}})[0], 200)
        e = self.esperar()
        self.assertEqual(e["resultado"]["itens"][0]["situacao"], "excluido")
        self.assertFalse(os.path.exists(pip["paths"][0])); self.assertTrue(os.path.exists(uv["paths"][0]))
        self.assertTrue(os.path.exists(os.path.join(self.app.dados, "historico.jsonl")))

    def test_historico_soma_so_o_que_saiu(self):
        preso = self.criar(r"AppData\Local\pip\cache\preso", 30); self.criar(r"Videos\g.mp4", 300)
        self.pedir("/api/buscar", {}); e = self.esperar()
        with open(preso, "rb"), mock.patch.object(win, "para_lixeira"):
            self.pedir("/api/excluir", {"busca_id": e["busca_id"], "definitivo": False,
                                        "aprovados": {i["id"]: i["tamanho"] for i in e["itens"]}})
            self.esperar()
        h = self.pedir("/api/historico")[1]
        self.assertEqual({i["situacao"]: i["liberado"] for i in h["itens"]},
                         {"parcial": 50 * 1024, "excluido": 60 * 1024, "lixeira": 0})
        self.assertEqual(h["total"], 110 * 1024)
        with open(os.path.join(self.app.dados, "historico.jsonl"), "a") as f:
            f.write('{"cortada')
        self.assertEqual(modulo.App(self.casa, self.app.dados).ver_historico(), h)  # sobrevive a reabrir

    def test_docker_pela_api(self):
        itens = docker_app.montar(DADOS, {"solto": "2026"})[0]
        lido = {"lido": True, "erro": "", "itens": itens, "presos": [], "usado": 0, "arquivo": 0, "disco": ""}
        with mock.patch.object(docker_app, "ler", return_value=lido), \
                mock.patch.object(docker_app, "excluir", return_value=("excluido", "", 7)) as ex:
            self.pedir("/api/docker", {}); e = self.esperar()
            ex.assert_not_called()  # ler não apaga
            vol, con = (next(i for i in e["docker"]["itens"] if i["cat"] == c) for c in ("docker_volume", "docker_conteiner"))
            r = self.pedir("/api/excluir", {"busca_id": e["busca_id"], "definitivo": False,
                                            "aprovados": {vol["id"]: vol["tamanho"], con["id"]: con["tamanho"]}})
            self.assertEqual(r[0], 200)
            e = self.esperar()
        self.assertEqual([c.args[0]["cat"] for c in ex.call_args_list], ["docker_conteiner", "docker_volume"])
        self.assertEqual(e["resultado"]["docker"], 14)
        h = self.pedir("/api/historico")[1]
        self.assertEqual((h["total"], h["total_docker"]), (0, 14))

    def test_branches_pela_api(self):
        a = self.repo(r"Dev\a"); self.ramo(a, "sai", 1); self.ramo(a, "fica")
        self.pedir("/api/git", {}); e = self.esperar()
        b = {x["nome"]: x["id"] for x in e["git"]["repos"][0]["branches"]}
        self.assertEqual(self.nomes(a), {"main", "sai", "fica"})  # ler não apaga
        for ids in ([], ["x"], [b["main"]], [b["sai"], "x"], "x"):
            self.assertEqual(self.pedir("/api/excluir-branches", {"ids": ids})[0], 400)
        self.assertEqual(self.pedir("/api/excluir-branches", {"ids": [b["sai"]]})[0], 200)
        e = self.esperar()
        self.assertEqual([i["situacao"] for i in e["resultado"]["itens"]], ["excluido"])
        self.assertEqual({x["nome"] for x in e["git"]["repos"][0]["branches"]}, {"main", "fica"})
        self.assertEqual(self.nomes(a), {"main", "fica"})
        h = self.pedir("/api/historico")[1]
        self.assertEqual((h["total"], h["itens"][0]["git"]), (0, True))
        self.assertIn("branch 'sai'", h["itens"][0]["restaurar"])

    def test_tema_fica_salvo(self):
        self.assertEqual(self.pedir("/api/tema", {"tema": '"><script>'})[0], 400)
        self.assertEqual(self.pedir("/api/tema", {"tema": "escuro"})[0], 200)
        self.assertEqual(self.pedir("/api/estado")[1]["tema"], "escuro")
        self.assertEqual(modulo.App(self.casa, self.app.dados).tema, "escuro")

    def test_discos(self):
        d = {x["letra"]: x for x in self.pedir("/api/estado")[1]["discos"]}
        self.assertTrue(d["C"]["total"] > d["C"]["livre"] > 0)

    def test_encerra_so_processo_da_lista(self):
        i = {"pid": 7, "criado": "123", "nome": "Python", "exe": "C:\\p.exe", "comando": "segredo"}
        with mock.patch.object(processos, "medir", return_value=([i], 50)), \
                mock.patch.object(processos, "encerrar") as m:
            self.pedir("/api/processos", {})
            while self.app.processos["medindo"]:
                time.sleep(.01)
            self.assertEqual(self.pedir("/api/encerrar-processo", {"pid": 8, "criado": "123"})[0], 400)
            m.assert_not_called()
            self.assertEqual(self.pedir("/api/encerrar-processo", {"pid": 7, "criado": "123"})[0], 200)
            m.assert_called_once_with(7, "123")
        self.assertEqual(self.pedir("/api/estado")[1]["processos"]["itens"], [])
        h = self.pedir("/api/historico")[1]
        self.assertEqual((h["total"], h["itens"][0]["situacao"]), (0, "encerrado"))
        self.assertNotIn("segredo", json.dumps(self.app.historico))

    def test_encerrar(self):
        self.app.ocupado = "excluindo"
        self.assertEqual(self.pedir("/api/encerrar", {})[0], 400)
        self.app.ocupado = None
        with mock.patch.object(self.s, "shutdown") as m:
            self.assertEqual(self.pedir("/api/encerrar", {})[0], 200)
            time.sleep(.1)
            m.assert_called_once()
        self.assertEqual(self.pedir("/api/buscar", {})[0], 400)

    def test_sem_token_ou_outro_host(self):
        self.assertEqual(self.pedir("/api/buscar", {}, **{"X-Token": "x"})[0], 403)
        self.assertEqual(self.pedir("/api/estado", None, Host="site.com")[0], 403)


if __name__ == "__main__":
    unittest.main()
