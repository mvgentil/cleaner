"""Cleaner: sugere o que excluir do disco. Nada é apagado sem aprovação.

O programa normal é o Cleaner.exe (gerado por instalar.bat).
Para desenvolver: python src/app.py --sem-janela, e abra o endereço no navegador.
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import branches
import docker_app
import exclusao
import processos
import windows as win
from buscador import CATEGORIAS, Busca, avisos, item_lixeira

AQUI = os.path.dirname(os.path.abspath(__file__))
PRONTO = getattr(sys, "frozen", False)
# pasta do programa: a do Cleaner.exe, ou a do projeto em desenvolvimento
PROGRAMA = os.path.dirname(sys.executable) if PRONTO else os.path.dirname(AQUI)
ICONE = os.path.join(AQUI if PRONTO else os.path.join(PROGRAMA, "assets"), "icone.ico")
PORTA = 8791


class App:
    def __init__(self, casa=None, dados=None):
        self.casa = os.path.abspath(casa or os.path.expanduser("~"))
        self.unidade = os.path.splitdrive(self.casa)[0] + "\\"
        self.dados = dados or os.path.join(self.casa, ".cleaner")
        self.protegidos = [AQUI, PROGRAMA, self.dados]
        self.trava = threading.Lock()
        self.token = secrets.token_urlsafe(24)
        self.ocupado = None      # None, "buscando", "docker", "git" ou "excluindo"
        self.busca = None
        self.erro = ""
        self.resultado = None    # último lote excluído
        self.progresso = [0, 0]
        self.encerrando = False
        self.fechar_janela = None
        self.processos = {"medindo": False, "quando": 0, "vistos": 0, "erro": "", "itens": []}
        self.docker = {"lido": False, "erro": "", "itens": [], "presos": [], "usado": 0, "arquivo": 0, "disco": ""}
        self.git = {"lido": False, "erro": "", "repos": []}
        self.git_busca = [0, 0]  # pastas olhadas e repositórios achados
        self.historico = self._ler_historico()
        ultima = self._ler("ultima_busca.json", {})
        self.itens = ultima.get("itens", [])
        self.busca_id = ultima.get("id", "")
        self.quando = ultima.get("quando", 0)
        self.mantidos = set(self._ler("mantidos.json", []))
        self.tema = self._ler("preferencias.json", {}).get("tema", "auto")
        self.avisos = avisos(self.casa)
        if self.busca_id:
            self._atualizar_lixeira()

    def _ler(self, nome, padrao):
        try:
            with open(os.path.join(self.dados, nome), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return padrao

    def _ler_historico(self):
        saida = []
        try:
            with open(os.path.join(self.dados, "historico.jsonl"), encoding="utf-8") as f:
                for linha in f:
                    try:
                        saida.append(json.loads(linha))
                    except ValueError:
                        pass  # linha cortada, por exemplo por disco cheio
        except OSError:
            pass
        return saida

    def ver_historico(self):
        """Do mais novo para o mais antigo. A Lixeira só conta quando é esvaziada."""
        itens = [{"quando": h["quando"], "titulo": h["titulo"], "situacao": h["situacao"], "detalhe": h["detalhe"],
                  "tamanho": h["tamanho"], "liberado": liberado(h), "docker": h.get("onde") == "docker", "processo": h.get("onde") == "processo",
                  "git": h.get("onde") == "git", "restaurar": h.get("restaurar", ""),
                  "local": (h["paths"] or [""])[0],
                  "locais": len(h["paths"])} for h in reversed(self.historico)]
        return {"total": sum(i["liberado"] for i in itens if not i["docker"]),
                "total_docker": sum(i["liberado"] for i in itens if i["docker"]), "itens": itens}

    def medir_processos(self):
        """Independe da varredura: só observa por alguns segundos."""
        with self.trava:
            if self.processos["medindo"]:
                return
            self.processos = {**self.processos, "medindo": True, "erro": ""}
        threading.Thread(target=self._medir_processos, daemon=True).start()

    def _medir_processos(self):
        novo = {**self.processos, "medindo": False}
        try:
            itens, vistos = processos.medir()
            novo.update(itens=itens, vistos=vistos, quando=time.time())
        except Exception as e:
            novo["erro"] = f"Não consegui medir os processos: {e}"
        self.processos = novo

    def encerrar_processo(self, pid, criado):
        item = next((i for i in self.processos["itens"] if i["pid"] == pid and i["criado"] == criado), None)
        if not item:
            raise ValueError("Esse processo não está na lista. Meça de novo.")
        try:
            processos.encerrar(pid, criado)
        except processos.Recusado as e:
            raise ValueError(str(e))
        self.processos = {**self.processos, "itens": [i for i in self.processos["itens"] if i is not item]}
        # o comando fica fora do histórico, porque pode ter senhas
        self._registrar({"quando": time.strftime("%Y-%m-%d %H:%M:%S"), "situacao": "encerrado", "detalhe": "",
                         "titulo": f"{item['nome']} (processo {pid})", "tamanho": 0, "liberado": 0,
                         "paths": [item["exe"]], "onde": "processo"})

    def mudar_tema(self, tema):
        if tema not in ("auto", "claro", "escuro"):
            raise ValueError("Tema inválido.")
        self.tema = tema
        self._gravar("preferencias.json", {"tema": tema})

    def encerrar(self):
        with self.trava:
            if self.ocupado == "excluindo":
                raise ValueError("Espere a exclusão terminar para encerrar.")
            self.encerrando = True

    def _gravar(self, nome, valor):
        try:
            os.makedirs(self.dados, exist_ok=True)
            alvo = os.path.join(self.dados, nome)
            with open(alvo + ".novo", "w", encoding="utf-8") as f:
                json.dump(valor, f, ensure_ascii=False)
            os.replace(alvo + ".novo", alvo)
        except OSError as e:  # disco cheio não pode impedir a limpeza
            print("Não consegui gravar", nome, e)

    def _registrar(self, linha):
        self.historico.append(linha)
        try:
            os.makedirs(self.dados, exist_ok=True)
            with open(os.path.join(self.dados, "historico.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(linha, ensure_ascii=False) + "\n")
        except OSError as e:
            print("Não consegui gravar o histórico", e)

    def _salvar_busca(self):
        self._gravar("ultima_busca.json", {"id": self.busca_id, "quando": self.quando, "itens": self.itens})

    def _atualizar_lixeira(self):
        novo = item_lixeira(self.unidade)
        self.itens = [i for i in self.itens if i["cat"] != "lixeira"] + ([novo] if novo else [])
        self.itens.sort(key=lambda i: -i["tamanho"])

    def _ocupar(self, com):
        with self.trava:
            if self.encerrando:
                raise ValueError("O Cleaner está encerrando.")
            if self.ocupado:
                raise ValueError("Já existe uma tarefa em andamento.")
            self.ocupado, self.erro = com, ""

    def buscar(self):
        self._ocupar("buscando")
        self.resultado = None
        self.busca = Busca(self.casa, ignorar=[*self.protegidos, os.path.join(self.casa, "OneDrive")])
        threading.Thread(target=self._buscar, daemon=True).start()

    def ler_docker(self):
        self._ocupar("docker")
        threading.Thread(target=self._ler_docker, daemon=True).start()

    def _ler_docker(self):
        try:
            self.docker = docker_app.ler(self.casa)
        except Exception as e:
            self.erro = f"A leitura do Docker parou: {e}"
        finally:
            self.ocupado = None

    def ler_git(self):
        self._ocupar("git")
        self.git_busca, self.resultado = [0, 0], None
        threading.Thread(target=self._ler_git, daemon=True).start()

    def _ler_git(self):
        def avisar(pastas, repos):
            self.git_busca = [pastas, repos]
        try:
            self.git = branches.ler(self.casa, [os.path.join(self.casa, "OneDrive")], avisar)
        except Exception as e:
            self.erro = f"A busca de repositórios parou: {e}"
        finally:
            self.ocupado = None

    def excluir_branches(self, ids):
        """Só aceita ids da última leitura. O id inclui o commit, então muda se a branch andar."""
        self._ocupar("excluindo")
        try:
            if not isinstance(ids, list) or not ids:
                raise ValueError("Nenhuma branch aprovada.")
            lote = [(r["path"], [b for b in r["branches"] if b["id"] in ids and not b["presa"]])
                    for r in self.git["repos"]]
            lote = [(r, bs) for r, bs in lote if bs]
            if sum(len(bs) for _, bs in lote) != len(ids):
                raise ValueError("Uma branch aprovada mudou. Revise as aprovações.")
        except Exception:
            self.ocupado = None
            raise
        self.progresso, self.resultado = [0, len(ids)], None
        threading.Thread(target=self._excluir_branches, args=(lote,), daemon=True).start()

    def _excluir_branches(self, lote):
        saida = []
        try:
            for repo, bs in lote:
                for b, sit, det in branches.excluir(repo, bs):
                    titulo = f"{b['nome']} em {os.path.basename(repo)}"
                    saida.append({"titulo": titulo, "situacao": sit, "detalhe": det})
                    self._registrar({"quando": time.strftime("%Y-%m-%d %H:%M:%S"), "situacao": sit, "detalhe": det,
                                     "titulo": titulo, "tamanho": 0, "liberado": 0, "paths": [repo], "onde": "git",
                                     "restaurar": branches.restaurar(repo, b) if sit == "excluido" else ""})
                    self.progresso[0] += 1
                novo = branches.ler_repo(repo)
                self.git = {**self.git, "repos": [novo if r["path"] == repo else r for r in self.git["repos"]]}
        except Exception as e:
            self.erro = f"A exclusão parou: {e}"
        finally:
            self.resultado = {"git": True, "itens": saida}
            self.ocupado = None

    def _buscar(self):
        try:
            self.itens = self.busca.executar()
            self._atualizar_lixeira()
            self.avisos = avisos(self.casa)
            self.busca_id, self.quando = secrets.token_hex(8), time.time()
            self._salvar_busca()
        except Exception as e:
            self.erro = f"A varredura parou: {e}"
        finally:
            self.busca = None
            self.ocupado = None

    def manter(self, id_, valor):
        with self.trava:
            (self.mantidos.add if valor else self.mantidos.discard)(id_)
            self._gravar("mantidos.json", sorted(self.mantidos))

    def excluir(self, busca_id, aprovados, definitivo):
        """aprovados: {id: tamanho mostrado}. Caminhos nunca vêm da tela, só ids da busca."""
        self._ocupar("excluindo")
        try:
            if busca_id != self.busca_id:
                raise ValueError("A lista mudou. Revise as aprovações.")
            por_id = {i["id"]: i for i in self.itens + self.docker["itens"]}
            if not aprovados or any(k not in por_id or por_id[k]["tamanho"] != t or k in self.mantidos
                                    for k, t in aprovados.items()):
                raise ValueError("Um item aprovado mudou. Revise as aprovações.")
            lote = [dict(por_id[k]) for k in aprovados]
        except Exception:
            self.ocupado = None
            raise
        if definitivo:
            for i in lote:
                i["modo"] = "definitivo"
        # a Lixeira vai primeiro, para não levar junto o que este lote enviar para ela
        # no Docker, contêineres saem antes de imagens, volumes e cache
        ordem = ["lixeira", "docker_conteiner", "docker_imagem", "docker_volume", "docker_cache"]
        lote.sort(key=lambda i: ordem.index(i["cat"]) if i["cat"] in ordem else 1)
        self.progresso, self.resultado = [0, len(lote)], None
        threading.Thread(target=self._excluir, args=(lote,), daemon=True).start()

    def _excluir(self, lote):
        saida, antes = [], shutil.disk_usage(self.unidade).free
        try:
            for i in lote:
                if i["cat"] in docker_app.CATEGORIAS:
                    sit, det, livre = docker_app.excluir(i)
                    saida.append({"titulo": i["titulo"], "situacao": sit, "detalhe": det, "docker": livre})
                    self._registrar({"quando": time.strftime("%Y-%m-%d %H:%M:%S"), "situacao": sit, "detalhe": det,
                                     "titulo": i["titulo"], "tamanho": i["tamanho"], "paths": i["detalhes"],
                                     "liberado": livre, "onde": "docker", "alvo": i["alvo"]})
                    self.progresso[0] += 1
                    continue
                sit, det = exclusao.excluir(i, self.casa, self.protegidos, self.unidade)
                resta = 0
                if sit in ("excluido", "lixeira"):
                    self.itens = [x for x in self.itens if x["id"] != i["id"]]
                elif sit == "parcial":
                    resta = self._remedir(i["id"])
                saida.append({"titulo": i["titulo"], "tamanho": i["tamanho"], "situacao": sit, "detalhe": det})
                self._registrar({"quando": time.strftime("%Y-%m-%d %H:%M:%S"), "situacao": sit, "detalhe": det,
                                 "titulo": i["titulo"], "tamanho": i["tamanho"], "paths": i["paths"],
                                 "liberado": max(0, i["tamanho"] - resta) if sit in ("excluido", "parcial") else 0})
                self.progresso[0] += 1
        except Exception as e:
            self.erro = f"A exclusão parou: {e}"
        finally:
            if any(i["cat"] in docker_app.CATEGORIAS for i in lote):
                self.docker = docker_app.ler(self.casa)
            self._atualizar_lixeira()
            self.busca_id = secrets.token_hex(8)
            self._salvar_busca()
            self.resultado = {"liberado": max(0, shutil.disk_usage(self.unidade).free - antes),
                              "docker": sum(i.get("docker", 0) for i in saida), "itens": saida}
            self.ocupado = None

    def _remedir(self, id_):
        """Atualiza um item apagado em parte e devolve quanto dele ainda ocupa o disco."""
        resta = 0
        for i in self.itens:
            if i["id"] == id_:
                i["paths"] = [p for p in i["paths"] if os.path.lexists(p)]
                ms = [exclusao.medir(p) for p in i["paths"]]
                i["tamanho"], i["arquivos"] = sum(m[0] for m in ms), sum(m[2] for m in ms)
                i["ultimo"] = max((m[1] for m in ms), default=0)
                resta = i["tamanho"]
        self.itens = [i for i in self.itens if i["paths"] or i["cat"] == "lixeira"]
        return resta

    def abrir_local(self, id_):
        item = next((i for i in self.itens if i["id"] == id_), None)
        if not item:
            raise ValueError("Item não encontrado.")
        if item["cat"] == "lixeira":
            subprocess.Popen(["explorer.exe", "shell:RecycleBinFolder"])
        else:
            subprocess.Popen(f'explorer.exe /select,"{item["paths"][0]}"')

    def estado(self):
        d, b = shutil.disk_usage(self.unidade), self.busca
        return {
            "tema": self.tema, "processos": self.processos, "discos": win.discos(), "disco": {"total": d.total, "livre": d.free, "unidade": self.unidade}, "ocupado": self.ocupado,
            "erro": self.erro, "quando": self.quando, "busca_id": self.busca_id, "categorias": CATEGORIAS,
            "docker": {**self.docker, "categorias": docker_app.CATEGORIAS, "itens": [] if self.ocupado else [
                {**i, "mantido": i["id"] in self.mantidos} for i in self.docker["itens"]]},
            "git": {**self.git, "busca": self.git_busca, "repos": [] if self.ocupado else self.git["repos"]},
            "busca": b and {"etapa": b.etapa, "lidos": b.lidos, "bytes": b.bytes},
            "progresso": self.progresso, "resultado": self.resultado, "avisos": self.avisos,
            "itens": [] if self.ocupado else [
                {**i, "paths": i["paths"][:300], "total_paths": len(i["paths"]), "mantido": i["id"] in self.mantidos}
                for i in self.itens],
        }


def liberado(h):
    """Bytes que uma linha do histórico liberou. Linhas antigas não têm o campo 'liberado'."""
    return h.get("liberado", h["tamanho"] if h["situacao"] == "excluido" else 0)


def servidor(app, porta):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def responder(self, codigo, corpo, tipo="application/json"):
            corpo = corpo if isinstance(corpo, bytes) else json.dumps(corpo, ensure_ascii=False).encode()
            self.send_response(codigo)
            self.send_header("Content-Type", tipo + "; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(corpo)

        def permitido(self, com_token=True):
            p = self.server.server_address[1]
            ok = self.headers.get("Host") in (f"127.0.0.1:{p}", f"localhost:{p}")
            if ok and com_token:
                ok = secrets.compare_digest(self.headers.get("X-Token", ""), app.token)
            if not ok:
                self.responder(403, {"erro": "Acesso negado. Feche e abra o Cleaner de novo."})
            return ok

        def do_GET(self):
            if self.path == "/":
                if self.permitido(False):
                    with open(os.path.join(AQUI, "tela.html"), encoding="utf-8") as f:
                        self.responder(200, f.read().replace("__TOKEN__", app.token).replace("__TEMA__", app.tema).encode(), "text/html")
            elif self.path == "/icone.ico":
                with open(ICONE, "rb") as f:
                    self.responder(200, f.read(), "image/x-icon")
            elif self.path == "/api/estado":
                if self.permitido():
                    self.responder(200, app.estado())
            elif self.path == "/api/historico":
                if self.permitido():
                    self.responder(200, app.ver_historico())
            else:
                self.responder(404, {"erro": "Não encontrado."})

        def do_POST(self):
            if not self.permitido():
                return
            try:
                c = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path == "/api/buscar":
                    app.buscar()
                elif self.path == "/api/docker":
                    app.ler_docker()
                elif self.path == "/api/git":
                    app.ler_git()
                elif self.path == "/api/excluir-branches":
                    app.excluir_branches(c["ids"])
                elif self.path == "/api/processos":
                    app.medir_processos()
                elif self.path == "/api/encerrar-processo":
                    app.encerrar_processo(int(c["pid"]), str(c["criado"]))
                elif self.path == "/api/tema":
                    app.mudar_tema(c["tema"])
                elif self.path == "/api/manter":
                    app.manter(str(c["id"]), bool(c["valor"]))
                elif self.path == "/api/abrir":
                    app.abrir_local(c["id"])
                elif self.path == "/api/excluir":
                    app.excluir(c["busca_id"], c["aprovados"], c["definitivo"] is True)
                elif self.path == "/api/encerrar":
                    app.encerrar()
                    self.responder(200, {"ok": True})
                    threading.Thread(target=app.fechar_janela or self.server.shutdown, daemon=True).start()
                    return
                else:
                    return self.responder(404, {"erro": "Não encontrado."})
                self.responder(200, {"ok": True})
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                self.responder(400, {"erro": str(e) or "Pedido inválido."})

    class Servidor(ThreadingHTTPServer):
        allow_reuse_address = False  # no Windows, reutilizar deixaria dois apps na mesma porta
        daemon_threads = True

    return Servidor(("127.0.0.1", porta), H)


def janela():
    """Janela própria do Windows. Fechar a janela encerra o programa inteiro."""
    if not win.unica_instancia("CleanerAppUnico"):
        win.trazer_para_frente("Cleaner")
        return
    import webview

    app = App()
    s = servidor(app, 0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    escuro = app.tema == "escuro" or app.tema == "auto" and win.tema_escuro()
    w = webview.create_window("Cleaner", f"http://127.0.0.1:{s.server_address[1]}/", width=1240, height=860,
                              min_size=(480, 560), background_color="#0c0c0d" if escuro else "#ebebed")

    def ao_fechar():
        try:
            app.encerrar()
        except ValueError as e:
            win.avisar("Cleaner", str(e))
            return False  # não fecha no meio de uma exclusão

    w.events.closing += ao_fechar
    app.fechar_janela = w.destroy
    webview.start()


def principal():
    if "--sem-janela" in sys.argv:
        s = servidor(App(), PORTA)
        print(f"Cleaner aberto em http://127.0.0.1:{PORTA}/", flush=True)
        try:
            s.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    try:
        janela()
    except Exception as e:
        win.avisar("Cleaner", f"O Cleaner não conseguiu abrir.\n\n{e}")
        raise


if __name__ == "__main__":
    principal()
