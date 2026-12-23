# Gera Cleaner\Cleaner.exe na raiz do projeto. As ferramentas ficam em uma pasta temporária, apagada no final.
# Quem só quer instalar usa o instalar.bat, que chama este script com -Atalho.
# -Pasta gera em outra pasta, sem precisar fechar o Cleaner.
param([string]$Pasta = "Cleaner", [switch]$Atalho)
$ErrorActionPreference = "Stop"
$raiz = Split-Path $PSScriptRoot
$tmp = Join-Path $env:TEMP ("cleaner-build-" + [guid]::NewGuid().ToString("N").Substring(0, 8))

function Find-Python {
    foreach ($c in @(@("py", "-3.13"), @("python"), @("python3.13"))) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $extra = @($c | Select-Object -Skip 1)
        try {
            $r = & $c[0] @extra -c "import sys; print(sys.version_info[:2] == (3, 13), sys.executable, sep='|')" 2>$null
            if ("$r" -like "True|*") { return "$r".Substring(5) }
        } catch {}  # o atalho da Microsoft Store responde com erro
    }
    throw "Não encontrei o Python 3.13. Instale em https://www.python.org/downloads/ e rode de novo."
}

try {
    if ($Pasta -eq "Cleaner" -and (Get-Process Cleaner -ErrorAction SilentlyContinue)) {
        throw "O Cleaner está aberto. Feche a janela dele e rode de novo."
    }
    $python = Find-Python
    New-Item -ItemType Directory $tmp | Out-Null
    Set-Location $raiz  # como administrador, o Windows começa em System32 e o PyInstaller recusa
    $env:PYTHONIOENCODING = "utf-8"
    $ErrorActionPreference = "Continue"  # avisos do pip e do PyInstaller não são erros; o que vale é o código de saída

    "1 de 3: preparando as ferramentas"
    & $python -m venv "$tmp\venv"
    if ($LASTEXITCODE) { throw "Falha ao preparar o Python." }
    $py = "$tmp\venv\Scripts\python.exe"
    & $py -m pip install -q --disable-pip-version-check --no-cache-dir pywebview==6.2.1 pyinstaller==6.22.3
    if ($LASTEXITCODE) { throw "Falha ao baixar as ferramentas. Confira a internet e rode de novo." }

    "2 de 3: criando o programa"
    & $py -m PyInstaller --noconfirm --clean --windowed --log-level ERROR `
        --name Cleaner --icon "$raiz\assets\icone.ico" `
        --add-data "$raiz\src\tela.html;." --add-data "$raiz\assets\icone.ico;." `
        --distpath "$tmp\dist" --workpath "$tmp\build" --specpath $tmp "$raiz\src\app.py"
    if ($LASTEXITCODE) { throw "Falha ao criar o programa." }

    "3 de 3: finalizando"
    $ErrorActionPreference = "Stop"
    $destino = "$raiz\$Pasta"
    if (Test-Path $destino) { Remove-Item -Recurse -Force $destino }
    Move-Item "$tmp\dist\Cleaner" $destino
    if ($Atalho) {
        $lnk = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Desktop'))\Cleaner.lnk")
        $lnk.TargetPath = "$destino\Cleaner.exe"
        $lnk.WorkingDirectory = $destino
        $lnk.Save()
    }
    "Pronto: $destino\Cleaner.exe"
    if ($Atalho) { "Abra o Cleaner pelo atalho na área de trabalho." }
} catch {
    Write-Host "`n$($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
