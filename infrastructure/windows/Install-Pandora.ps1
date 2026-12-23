# Pandora Astra — instala dependências em venv local (idempotente).
# Pré-requisito: Python 3.12+ no PATH. Uso: .\Install-Pandora.ps1 [-Root F:\PandoraAstra]
param([string]$Root = "F:\PandoraAstra")
$ErrorActionPreference = "Stop"
$Repo = Join-Path $Root "repo"
if (-not (Test-Path (Join-Path $Repo ".venv\Scripts\python.exe"))) {
    python -m venv (Join-Path $Repo ".venv")
}
& (Join-Path $Repo ".venv\Scripts\python.exe") -m pip install --upgrade pip
& (Join-Path $Repo ".venv\Scripts\python.exe") -m pip install -r (Join-Path $Repo "requirements.txt")
Write-Host "Dependências instaladas. Inicie com .\Start-Pandora.ps1"
