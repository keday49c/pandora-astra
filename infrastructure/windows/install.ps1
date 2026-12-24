# Pandora Astra - instalador do pacote ZIP (fallback sem Inno Setup).
# Honesto: copia o app para %LOCALAPPDATA%\Programs\PandoraAstra, cria
# atalhos e um desinstalador. Sem administrador, sem segredos, dados em
# %LOCALAPPDATA%\PandoraAstra\data (preservados ao desinstalar).
# Uso (na pasta extraida do ZIP):  .\install.ps1 [-Launch]
param([switch]$Launch, [string]$InstallDir = "")
$ErrorActionPreference = "Stop"
$Source = Join-Path $PSScriptRoot "PandoraAstra"
if (-not (Test-Path (Join-Path $Source "PandoraAstra.exe"))) {
    throw "PandoraAstra.exe nao encontrado em $Source. Extraia o ZIP inteiro antes de instalar."
}
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\PandoraAstra" }
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item -Path (Join-Path $Source "*") -Destination $InstallDir -Recurse -Force
Copy-Item -Path (Join-Path $PSScriptRoot "uninstall.ps1") -Destination $InstallDir -Force -ErrorAction SilentlyContinue

$shell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
    $link = $shell.CreateShortcut((Join-Path $dir "Pandora Astra.lnk"))
    $link.TargetPath = Join-Path $InstallDir "PandoraAstra.exe"
    $link.WorkingDirectory = $InstallDir
    $link.Save()
}
Write-Host "Pandora Astra instalado em $InstallDir"
Write-Host "Dados do usuario: $env:LOCALAPPDATA\PandoraAstra\data (nao sao apagados ao desinstalar)"
if ($Launch) { Start-Process (Join-Path $InstallDir "PandoraAstra.exe") }
