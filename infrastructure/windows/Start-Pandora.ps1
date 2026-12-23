# Pandora Astra — inicia o servidor (idempotente).
# Uso: .\Start-Pandora.ps1 [-Root F:\PandoraAstra] [-Port 8123]
param(
    [string]$Root = "F:\PandoraAstra",
    [int]$Port = 8123,
    [string]$BindHost = "127.0.0.1"
)
$ErrorActionPreference = "Stop"
$Repo = Join-Path $Root "repo"
$DataDir = Join-Path $Root "data"
$PidFile = Join-Path $Root "pandora.pid"
$LogFile = Join-Path $Root "pandora.log"

if (Test-Path $PidFile) {
    $existing = Get-Content $PidFile -ErrorAction SilentlyContinue
    if ($existing -and (Get-Process -Id $existing -ErrorAction SilentlyContinue)) {
        Write-Host "Pandora Astra já está rodando (PID $existing)."
        exit 0
    }
}

$Python = Join-Path $Repo ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$env:PANDORA_HOST = $BindHost
$env:PANDORA_PORT = "$Port"
$env:PANDORA_DATA_DIR = $DataDir
$env:PANDORA_STORAGE_DIR = Join-Path $DataDir "storage"
# Segredos (Azure/MP/Stripe) vêm do ambiente da máquina ou de um .env fora do repo:
# defina PANDORA_ENV_FILE apontando para ele, se existir.
if (-not $env:PANDORA_ENV_FILE) {
    $candidate = Join-Path $Root ".env"
    if (Test-Path $candidate) { $env:PANDORA_ENV_FILE = $candidate }
}

$proc = Start-Process -FilePath $Python -ArgumentList "-m", "uvicorn", "app.main:app",
    "--host", $BindHost, "--port", "$Port" `
    -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $LogFile -RedirectStandardError "$LogFile.err"
$proc.Id | Set-Content $PidFile
Write-Host "Pandora Astra iniciado (PID $($proc.Id)) em http://${BindHost}:${Port}"
