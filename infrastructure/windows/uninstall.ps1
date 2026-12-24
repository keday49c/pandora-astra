# Pandora Astra - desinstalador do pacote ZIP.
# Remove programa e atalhos; PRESERVA os dados em
# %LOCALAPPDATA%\PandoraAstra\data (apague manualmente se quiser).
param([string]$InstallDir = "")
$ErrorActionPreference = "Stop"
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\PandoraAstra" }
foreach ($dir in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
    Remove-Item (Join-Path $dir "Pandora Astra.lnk") -Force -ErrorAction SilentlyContinue
}
if (Test-Path $InstallDir) { Remove-Item $InstallDir -Recurse -Force }
Write-Host "Pandora Astra desinstalado. Dados preservados em $env:LOCALAPPDATA\PandoraAstra\data"
