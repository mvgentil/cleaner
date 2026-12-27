# Cleaner

Gerenciador de armazenamento para Windows. Ele procura arquivos e pastas que podem ser excluídos, explica o que é cada um e **só apaga o que você aprovar**.

- **Início:** espaço livre, discos da máquina, quanto pode sair e quanto já foi limpo.
- **Varredura:** logs, temporários, caches, dependências de projetos, downloads parados, duplicados e arquivos grandes.
- **Docker:** cache de build, contêineres parados, imagens e volumes sem uso.
- **Branches do Git:** encontra seus repositórios, mostra as branches locais de cada um e exclui as que você escolher.
- **Processos esquecidos:** programas presos em loop, gravando no disco ou usando o processador sem parar.
- **Histórico:** tudo o que já foi excluído e o total em GB.

## Instalar

**Antes de começar**, você precisa de:

- Windows 11, ou Windows 10 com o [WebView2](https://developer.microsoft.com/microsoft-edge/webview2/)
- [Python 3.13](https://www.python.org/downloads/)
- [Git](https://git-scm.com/downloads/win)

**1. Clone o repositório.** Escolha uma pasta definitiva, porque o programa fica dentro dela.

```powershell
git clone https://github.com/mvgentil/cleaner.git
```

**2. Abra a pasta `cleaner` e dê dois cliques em `instalar.bat`.**

Ele baixa as ferramentas, cria o programa e coloca o atalho **Cleaner** na área de trabalho. Leva um ou dois minutos, precisa de internet e não pede administrador. Depois, é só abrir pelo atalho.

### Se algo der errado

| O que aparece | O que fazer |
| --- | --- |
| `Não encontrei o Python 3.13` | Instale a versão 3.13. Outras versões podem continuar instaladas. |
| `O Cleaner está aberto` | Feche a janela do Cleaner e rode o `instalar.bat` de novo. |
| `Falha ao baixar as ferramentas` | Confira a internet e rode de novo. |
| O Windows avisa que o editor é desconhecido | O programa não tem assinatura digital. Ele foi criado no seu computador, a partir deste código. |
| A janela não abre ou fica em branco | Instale o WebView2 pelo link acima. |

## Atualizar

Feche o Cleaner, rode `git pull` na pasta do projeto e abra o `instalar.bat` de novo. O histórico e as preferências são mantidos.

## Seus dados

Ficam em `%USERPROFILE%\.cleaner`, fora do projeto, e não saem do seu computador. Para levar o histórico para outra máquina, copie o arquivo `historico.jsonl` para essa mesma pasta, com o Cleaner fechado.

## Desinstalar

Feche o Cleaner e apague a pasta do projeto, o atalho e, se não quiser guardar o histórico, a pasta `%USERPROFILE%\.cleaner`.

## Como ele protege seus arquivos

- Nada é apagado sem você aprovar e confirmar. Cada item é conferido de novo na hora; se mudou desde a varredura, é recusado.
- Arquivos pessoais vão para a Lixeira por padrão. Caches e temporários são apagados de vez.
- Atalhos de pasta (links e junções) nunca são seguidos.
- No Docker, nada que esteja em uso é forçado a sair. Volumes podem guardar bancos de dados: confira antes.
- No Git, só branches locais são excluídas. A principal e as que estão abertas ficam bloqueadas, e o app avisa quando há commits que podem se perder. O histórico guarda o comando para recriar cada branch, que funciona até o Git limpar os commits dela.
- Processos do Windows não podem ser encerrados, exceto terminais e comandos.
- O programa funciona só na sua máquina e não envia dados.

Mesmo assim, confira cada item antes de aprovar: o que é apagado de vez não volta.

**Limites:** a varredura e a busca de repositórios olham apenas a sua pasta de usuário, sem o OneDrive. A de repositórios também pula `AppData` e o conteúdo de pastas ocultas. O espaço liberado dentro do Docker só volta ao Windows depois de compactar o disco dele; a aba Docker mostra como.

## Desenvolvimento

O código usa só a biblioteca padrão do Python. `pywebview` e `PyInstaller` entram apenas na geração do executável.

```powershell
python scripts/testes.py           # testes, em pastas falsas e sem tocar no Docker
python src/app.py --sem-janela     # abre em http://127.0.0.1:8791
```

No modo `--sem-janela` o app é o de verdade: ele lê o seu disco e exclui o que for aprovado.

| Caminho | O que faz |
| --- | --- |
| `instalar.bat` | Cria o programa e o atalho |
| `src/app.py` | Janela, servidor local e estado do programa |
| `src/tela.html` | Toda a interface |
| `src/buscador.py` | Regras da varredura |
| `src/exclusao.py` | Conferência e exclusão |
| `src/docker_app.py` | Leitura e limpeza do Docker |
| `src/branches.py` | Repositórios e branches do Git |
| `src/processos.py` | Processos esquecidos |
| `src/windows.py` | Lixeira, discos, tema e janela |
| `assets/icone.ico` | Ícone |
| `scripts/gerar_exe.ps1` | Geração do `Cleaner.exe` |
| `scripts/testes.py` | Testes automáticos |

## Licença

[MIT](LICENSE). Você pode usar, modificar e distribuir. O programa é oferecido sem garantia.
