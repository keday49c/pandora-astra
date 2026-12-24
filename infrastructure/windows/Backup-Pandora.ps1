# Pandora Astra - backup criptografado na propria VM (F:) + restore testado.
#
# O que faz: chama `python -m app.services.backup create` (snapshot
# consistente do SQLite + storage, manifesto com hashes, criptografia
# autenticada, retencao) e, com -RestoreTest, restaura o backup mais
# novo em pasta temporaria conferindo integridade e contagens.
#
# Pre-requisitos (ambiente da VM, FORA do repo - nunca neste script):
#   PANDORA_BACKUP_KEY  chave base64 (python -m app.services.backup keygen)
#                       Guardar copia FORA da VM: sem ela nao restaura.
#   PANDORA_BACKUP_DIR  opcional; padrao F:\PandoraAstra\backups-agendados
#                       na propria VM (decisao do David, ha espaco no F:).
#   (opcional) PANDORA_BACKUP_S3_* se ja existir bucket/credencial.
# As variaveis podem estar no ambiente da maquina/usuario ou no .env do
# app (PANDORA_ENV_FILE); o CLI carrega o .env via load_settings.
#
# Agendamento diario (rodar uma vez, como administrador):
#   .\Backup-Pandora.ps1 -InstallSchedule
# cria a tarefa "PandoraAstraBackup" todo dia as 03:00 com -RestoreTest.
# Sem -InstallSchedule nada e agendado.
#
# Uso manual:
#   .\Backup-Pandora.ps1                 # so cria o backup
#   .\Backup-Pandora.ps1 -RestoreTest    # cria + testa restore do novo
#   .\Backup-Pandora.ps1 -VerifyOnly     # so testa o backup mais novo
param(
    [string]$Root = "F:\PandoraAstra\repo",
    [string]$PythonExe = "",
    [int]$Retention = 14,
    [switch]$RestoreTest,
    [switch]$VerifyOnly,
    [switch]$InstallSchedule
)

$ErrorActionPreference = "Stop"

if ($InstallSchedule) {
    $scriptPath = $MyInvocation.MyCommand.Path
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -Root `"$Root`" -Retention $Retention -RestoreTest"
    $trigger = New-ScheduledTaskTrigger -Daily -At 03:00
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" `
        -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName "PandoraAstraBackup" -Action $action `
        -Trigger $trigger -Settings $settings -Principal $principal `
        -Force | Out-Null
    Write-Host "Tarefa PandoraAstraBackup agendada: todo dia as 03:00 (backup + restore testado)."
    exit 0
}

if (-not $PythonExe) {
    $venvPython = Join-Path $Root ".venv\Scripts\python.exe"
    $PythonExe = if (Test-Path $venvPython) { $venvPython } else { "python" }
}
if (-not (Test-Path (Join-Path $Root "app\services\backup.py"))) {
    Write-Error "app\services\backup.py nao encontrado em $Root"
    exit 1
}

$logDir = Join-Path $Root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir ("backup-" + (Get-Date -Format "yyyyMMdd") + ".log")

function Invoke-BackupCli {
    param([string[]]$CliArgs)
    Push-Location $Root
    try {
        # Saida do CLI e JSON sem segredos; vai para tela e log.
        $output = & $PythonExe -m app.services.backup @CliArgs 2>&1
        $code = $LASTEXITCODE
        $output | ForEach-Object { Write-Host $_; Add-Content -Path $logFile -Value $_ }
        return $code
    } finally {
        Pop-Location
    }
}

$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Add-Content -Path $logFile -Value "[$stamp] Backup-Pandora iniciado (VerifyOnly=$VerifyOnly RestoreTest=$RestoreTest)"

if (-not $env:PANDORA_BACKUP_DIR) {
    $env:PANDORA_BACKUP_DIR = Join-Path (Split-Path $Root -Parent) "backups-agendados"
}
New-Item -ItemType Directory -Force -Path $env:PANDORA_BACKUP_DIR | Out-Null
# Defaults de producao (tarefa SYSTEM nao herda o ambiente do app)
$BaseDir = Split-Path $Root -Parent
if (-not $env:PANDORA_ENV_FILE) { $env:PANDORA_ENV_FILE = Join-Path $BaseDir ".env" }
if (-not $env:PANDORA_DATA_DIR) { $env:PANDORA_DATA_DIR = Join-Path $BaseDir "data" }
if (-not $env:PANDORA_STORAGE_DIR) { $env:PANDORA_STORAGE_DIR = Join-Path $BaseDir "data\storage" }

$backupFile = $null
if (-not $VerifyOnly) {
    $code = Invoke-BackupCli @("create", "--retention", "$Retention")
    if ($code -ne 0) {
        Write-Error "Falha ao criar backup (exit $code). Veja $logFile"
        exit $code
    }
}

if ($RestoreTest -or $VerifyOnly) {
    # Localiza o backup mais novo no destino configurado (ou no padrao).
    $dest = $env:PANDORA_BACKUP_DIR
    if (-not $dest) { $dest = Join-Path (Split-Path $Root -Parent) "backups-agendados" }
    $latest = Get-ChildItem -Path $dest -Filter "pandora-backup-*.enc" `
        -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) {
        Write-Error "Nenhum backup encontrado em $dest para testar o restore."
        exit 1
    }
    $backupFile = $latest.FullName
    Write-Host "Restore testado em pasta temporaria: $backupFile"
    $code = Invoke-BackupCli @("restore-test", $backupFile)
    if ($code -ne 0) {
        Write-Error "RESTORE TESTADO FALHOU (exit $code): $backupFile"
        exit $code
    }
    Write-Host "Restore testado OK: integridade e contagens conferem."
}

Add-Content -Path $logFile -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Backup-Pandora concluido com sucesso."
Write-Host "Backup concluido. Log: $logFile"
exit 0
