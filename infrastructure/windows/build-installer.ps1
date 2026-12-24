# Pandora Astra - build reproduzivel do instalador Windows.
#
# O que gera (em dist\windows\):
#   1. App desktop onedir via PyInstaller (PandoraAstra.exe + dependencias)
#   2. Se o Inno Setup (ISCC.exe) existir: PandoraAstra-Setup-<versao>.exe
#      Senao: PandoraAstra-<versao>-windows.zip instalavel (install.ps1)
#   3. release-manifest.json + <arquivo>.sha256 (tamanho e SHA-256 reais)
#
# Uso na VM Windows (repo em F:\PandoraAstra\repo):
#   .\infrastructure\windows\build-installer.ps1
#   .\infrastructure\windows\build-installer.ps1 -PublishTo F:\PandoraAstra\data\downloads
# -PublishTo copia o pacote final para a pasta que o endpoint
# /api/v1/downloads/windows serve (hash/tamanho calculados na hora).
#
# Reprodutibilidade: venv de build propria, dependencias de
# requirements.txt + PyInstaller fixado. Nenhum segredo entra no pacote
# (.env/data/.git nunca sao copiados). Sem assinatura de codigo: o
# Windows SmartScreen pode avisar na primeira abertura (documentado).
param(
    [string]$Version = "",
    [string]$Python = "C:\Python312\python.exe",
    [string]$PublishTo = "",
    [switch]$SkipInno
)
$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT") { throw "Este build roda no Windows (PyInstaller nao faz cross-compile). Use a VM." }
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
if (-not (Test-Path $Python)) { $Python = "python" }
if (-not $Version) {
    # Sem python -c: o quoting do PowerShell 5.1 quebra as aspas do regex.
    $mainPy = Get-Content (Join-Path $Root "app\main.py") -Raw -Encoding utf8
    if ($mainPy -match 'VERSION\s*=\s*"([\d.]+)"') { $Version = $Matches[1] }
    else { throw "VERSION nao encontrada em app\main.py" }
}
$Dist = Join-Path $Root "dist\windows"
$BuildVenv = Join-Path $Root ".venv-build"
$PyInstallerVersion = "6.22.3"  # mesmo provado na toolchain da VM

Write-Host "== Pandora Astra $Version - build do instalador =="
if (-not (Test-Path (Join-Path $BuildVenv "Scripts\python.exe"))) {
    & $Python -m venv $BuildVenv
}
$BuildPython = Join-Path $BuildVenv "Scripts\python.exe"
& $BuildPython -m pip install --upgrade pip | Out-Null
& $BuildPython -m pip install -r (Join-Path $Root "requirements.txt") "pyinstaller==$PyInstallerVersion"
if ($LASTEXITCODE -ne 0) { throw "pip install falhou ($LASTEXITCODE)" }

# Icone gerado do proprio codigo do app (deterministico, sem Pillow).
Push-Location $Root
try {
    & $BuildPython -c "from app.services.executable import generated_icon_png, png_to_ico; open(r'infrastructure\windows\pandora-astra.ico','wb').write(png_to_ico(generated_icon_png('Pandora Astra',256)))"
    if ($LASTEXITCODE -ne 0) { throw "geracao do icone falhou" }
    & $BuildPython -m PyInstaller --noconfirm --clean `
        --distpath (Join-Path $Dist "app") --workpath (Join-Path $Dist "work") `
        (Join-Path $PSScriptRoot "pandora-astra.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller falhou ($LASTEXITCODE)" }
} finally { Pop-Location }
$AppDir = Join-Path $Dist "app\PandoraAstra"
if (-not (Test-Path (Join-Path $AppDir "PandoraAstra.exe"))) { throw "PandoraAstra.exe nao gerado" }

# Prova minima: o app empacotado sobe e responde /health/live.
$port = 8199
$proc = Start-Process (Join-Path $AppDir "PandoraAstra.exe") `
    -ArgumentList "--port", $port, "--no-browser", "--data-dir", (Join-Path $Dist "smoke-data") `
    -PassThru -WindowStyle Hidden
try {
    $ok = $false
    foreach ($i in 1..60) {
        Start-Sleep -Milliseconds 500
        try {
            $r = Invoke-RestMethod "http://127.0.0.1:$port/health/live" -TimeoutSec 2
            if ($r.status -eq "ok") { $ok = $true; break }
        } catch { }
    }
    if (-not $ok) { throw "Smoke test falhou: /health/live nao respondeu" }
    Write-Host "Smoke test OK: PandoraAstra.exe respondeu /health/live"
} finally {
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force }
}

# Instalador: Inno Setup se disponivel; senao ZIP instalavel honesto.
$artifact = $null; $kind = $null
$iscc = $null
if (-not $SkipInno) {
    $iscc = (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source
    if (-not $iscc) {
        foreach ($p in @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe")) {
            if (Test-Path $p) { $iscc = $p; break }
        }
    }
}
if ($iscc) {
    & $iscc "/DAppVersion=$Version" "/DSourceDir=$AppDir" "/DOutputDir=$Dist" `
        (Join-Path $PSScriptRoot "pandora-astra.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup falhou ($LASTEXITCODE)" }
    $artifact = Join-Path $Dist "PandoraAstra-Setup-$Version.exe"; $kind = "inno-setup-exe"
} else {
    Write-Warning "Inno Setup nao encontrado: gerando ZIP instalavel (install.ps1). Instale o Inno Setup 6 para o .exe de instalacao."
    $stage = Join-Path $Dist "zip-stage"
    if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $stage | Out-Null
    Copy-Item $AppDir (Join-Path $stage "PandoraAstra") -Recurse
    Copy-Item (Join-Path $PSScriptRoot "install.ps1") $stage
    Copy-Item (Join-Path $PSScriptRoot "uninstall.ps1") $stage
    Copy-Item (Join-Path $PSScriptRoot "LEIA-ME-INSTALADOR.md") $stage
    $artifact = Join-Path $Dist "PandoraAstra-$Version-windows.zip"; $kind = "zip-install-ps1"
    if (Test-Path $artifact) { Remove-Item $artifact -Force }
    Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $artifact
}
if (-not (Test-Path $artifact)) { throw "Artefato final nao gerado: $artifact" }

$hash = (Get-FileHash $artifact -Algorithm SHA256).Hash.ToLower()
$size = (Get-Item $artifact).Length
"$hash  $(Split-Path $artifact -Leaf)" | Set-Content "$artifact.sha256" -Encoding ascii
$manifest = [ordered]@{
    product = "Pandora Astra"; version = $Version; platform = "windows-x64"
    kind = $kind; file = Split-Path $artifact -Leaf
    size_bytes = $size; sha256 = $hash
    signed = $false
    built_at_utc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    python = (& $BuildPython --version); pyinstaller = $PyInstallerVersion
}
$manifest | ConvertTo-Json | Set-Content (Join-Path $Dist "release-manifest.json") -Encoding utf8
Write-Host "Artefato: $artifact"
Write-Host "Tamanho: $size bytes  SHA-256: $hash"

if ($PublishTo) {
    New-Item -ItemType Directory -Force -Path $PublishTo | Out-Null
    Copy-Item $artifact $PublishTo -Force
    Copy-Item "$artifact.sha256" $PublishTo -Force
    Copy-Item (Join-Path $Dist "release-manifest.json") $PublishTo -Force
    Write-Host "Publicado para download em $PublishTo (endpoint /api/v1/downloads/windows)"
}
