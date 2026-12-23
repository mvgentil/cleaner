"""Módulo Docker: lista o que pode sair e apaga só o aprovado.

Nunca usa --force: se algo voltou a ser usado, o próprio Docker recusa.
"""
import collections
import json
import os
import re
import shutil
import subprocess

from buscador import novo_item

CATEGORIAS = {
    "docker_cache": "Cache de compilação",
    "docker_imagem": "Imagens sem uso",
    "docker_conteiner": "Contêineres parados",
    "docker_volume": "Volumes soltos",
}
UNIDADES = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


class Falha(Exception):
    pass


def rodar(*args, limite=120):
    exe = shutil.which("docker") or r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
    try:
        r = subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=limite, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    except FileNotFoundError:
        raise Falha("O Docker não está instalado.")
    except subprocess.TimeoutExpired:
        raise Falha("O Docker demorou demais para responder.")
    if r.returncode:
        msg = (r.stderr or r.stdout).strip()
        if re.search(r"cannot connect|pipe/|daemon is not running|failed to connect", msg, re.I):
            raise Falha("O Docker está fechado. Abra o Docker Desktop e atualize.")
        raise Falha(msg.splitlines()[-1][:300] if msg else "O Docker recusou o pedido.")
    return r.stdout


def em_bytes(texto):
    m = re.match(r"\s*([\d.]+)\s*([kKMGT]?B)", texto or "")
    return int(float(m[1]) * UNIDADES[m[2].upper()]) if m else 0


def projeto(rotulos):
    m = re.search(r"(?:^|,)com\.docker\.compose\.project=([^,]+)", rotulos or "")
    return m[1] if m else ""


def _item(cat, titulo, alvo, tamanho, motivo, efeito, arquivos=1, detalhes=()):
    i = novo_item(cat, titulo, [], tamanho, motivo, "definitivo", arquivos=arquivos, efeito=efeito,
                  chave=json.dumps(alvo, sort_keys=True))
    i.update(alvo=alvo, detalhes=list(detalhes))
    return i


def montar(d, info_volumes, nomes=None):
    """Transforma a saída de 'docker system df -v' em sugestões. Devolve (itens, volumes presos)."""
    itens, presos = [], []
    conteineres = [{**c, "Image": re.sub(r"^docker\.io/(library/)?", "", c["Image"])} for c in d.get("Containers") or []]

    cache = [c for c in d.get("BuildCache") or [] if c["InUse"] != "true"]
    tam = sum(em_bytes(c["Size"]) for c in cache)
    if tam:
        itens.append(_item("docker_cache", "Cache de compilação do Docker", {"tipo": "cache"}, tam,
                           "Etapas guardadas de quando você montou imagens.",
                           "A próxima montagem de cada imagem será mais lenta. Imagens e dados ficam.",
                           arquivos=len(cache)))

    por_projeto = collections.defaultdict(list)
    for c in conteineres:
        por_projeto[projeto(c["Labels"]) or c["Names"]].append(c)
    usos = collections.Counter(c["Image"] for c in conteineres)
    for nome, cs in por_projeto.items():
        if any(c["State"] not in ("exited", "created", "dead") for c in cs):
            continue  # o projeto está em uso
        deles = collections.Counter(c["Image"] for c in cs)
        soltas = sum(em_bytes(i["UniqueSize"]) for i in d.get("Images") or []
                     if any(r in deles and deles[r] == usos[r] and str(deles[r]) == i["Containers"]
                            for r in (f"{i['Repository']}:{i['Tag']}",
                                      i["Repository"] if i["Tag"] == "latest" else None)))
        efeito = "Os volumes ficam, mas o que foi salvo só dentro do contêiner se perde."
        if soltas:
            gb = f"{soltas / 2 ** 30:.1f}".replace(".", ",")
            efeito += f" Depois disso, cerca de {gb} GB em imagens podem aparecer em Imagens sem uso."
        itens.append(_item("docker_conteiner", f"Contêineres de {nome}",
                           {"tipo": "conteiner", "ids": sorted(c["ID"] for c in cs)},
                           sum(em_bytes(c["Size"]) for c in cs), f"{len(cs)} parado{'s' * (len(cs) > 1)}, nenhum ligado.",
                           efeito, arquivos=len(cs), detalhes=[f"{c['Names']} ({c['Image']})" for c in cs]))

    for i in d.get("Images") or []:
        if i["Containers"] != "0":
            continue
        ref = None if "<none>" in (i["Repository"], i["Tag"]) else f"{i['Repository']}:{i['Tag']}"
        titulo = ref or (nomes or {}).get(i["ID"]) or f"Imagem sem nome {i['ID'].split(':')[-1][:12]}"
        efeito = "É baixada de novo se você precisar." if "/" in titulo else \
            "Se foi montada por você, precisa ser montada de novo a partir do projeto."
        if "supabase/" in titulo:
            efeito = "O Supabase local baixa de novo quando você iniciar um projeto."
        itens.append(_item("docker_imagem", titulo, {"tipo": "imagem", "id": i["ID"], "ref": ref},
                           em_bytes(i["UniqueSize"]), "Nenhum contêiner usa esta imagem.", efeito))

    for v in d.get("Volumes") or []:
        tam, proj = em_bytes(v["Size"]), projeto(v["Labels"])
        if v["Links"] != "0":
            presos.append({"nome": v["Name"], "tamanho": tam, "projeto": proj})
            continue
        criado = info_volumes.get(v["Name"])
        if not criado:
            continue
        anonimo = re.fullmatch(r"[0-9a-f]{64}", v["Name"])
        itens.append(_item("docker_volume", f"Volume sem nome {v['Name'][:12]}" if anonimo else v["Name"],
                           {"tipo": "volume", "nome": v["Name"], "criado": criado}, tam,
                           "Nenhum contêiner usa este volume." + (f" Era do projeto {proj}." if proj else ""),
                           "Pode ter um banco de dados ou arquivos seus. Não dá para recuperar."))
    itens.sort(key=lambda i: -i["tamanho"])
    presos.sort(key=lambda v: -v["tamanho"])
    return itens, presos


def _uso_interno():
    """Bytes ocupados de verdade dentro do disco virtual do Docker."""
    try:
        r = subprocess.run(["wsl.exe", "-d", "docker-desktop", "-e", "df", "-k", "/mnt/docker-desktop-disk"],
                           capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        campos = r.stdout.decode("utf-8", "replace").split("\n")[1].split()
        return int(campos[2]) * 1024 if not r.returncode else 0
    except (OSError, subprocess.TimeoutExpired, IndexError, ValueError):
        return 0


def ler(casa):
    disco = os.path.join(casa, r"AppData\Local\Docker\wsl\disk\docker_data.vhdx")
    saida = {"lido": True, "erro": "", "itens": [], "presos": [], "usado": 0, "disco": disco,
             "arquivo": os.path.getsize(disco) if os.path.exists(disco) else 0}
    try:
        d = json.loads(rodar("system", "df", "-v", "--format", "{{json .}}"))
        soltos = [v["Name"] for v in d.get("Volumes") or [] if v["Links"] == "0"]
        info = json.loads(rodar("volume", "inspect", *soltos)) if soltos else []
        vagas = [i["ID"] for i in d.get("Images") or [] if "<none>" in (i["Repository"], i["Tag"])]
        nomes = {i["Id"]: i["RepoDigests"][0].split("@")[0] + " (versão antiga)"
                 for i in (json.loads(rodar("image", "inspect", *vagas)) if vagas else []) if i.get("RepoDigests")}
        saida["itens"], saida["presos"] = montar(d, {v["Name"]: v["CreatedAt"] for v in info}, nomes)
        saida["usado"] = _uso_interno()
    except Falha as e:
        saida["erro"] = str(e)
    except (ValueError, KeyError) as e:
        saida["erro"] = f"Não entendi a resposta do Docker ({e})."
    return saida


def _inspecionar(tipo, ref):
    return json.loads(rodar(tipo, "inspect", ref))[0]


def excluir(item):
    """Devolve (situação, detalhe, bytes liberados dentro do Docker)."""
    a = item["alvo"]
    try:
        if a["tipo"] == "cache":
            m = re.search(r"Total:\s*(\S+)", rodar("builder", "prune", "--all", "--force", limite=900))
            return "excluido", "", em_bytes(m[1]) if m else 0
        if a["tipo"] == "conteiner":
            if any(_inspecionar("container", c)["State"]["Running"] for c in a["ids"]):
                return "recusado", "um dos contêineres foi ligado depois da leitura", 0
            rodar("container", "rm", *a["ids"])
        elif a["tipo"] == "imagem":
            img = _inspecionar("image", a["ref"] or a["id"])
            if img["Id"] != a["id"]:
                return "recusado", "a imagem mudou desde a leitura", 0
            # sem nome, a imagem pode ter mais de uma referência, e todas precisam sair
            rodar("image", "rm", *([a["ref"]] if a["ref"] else img.get("RepoDigests") or [a["id"]]), limite=300)
        elif a["tipo"] == "volume":
            if _inspecionar("volume", a["nome"])["CreatedAt"] != a["criado"]:
                return "recusado", "o volume mudou desde a leitura", 0
            rodar("volume", "rm", a["nome"])
        else:
            return "recusado", "tipo desconhecido", 0
        return "excluido", "", item["tamanho"]
    except Falha as e:
        return "erro", str(e).rstrip("."), 0
