# Pandora Astra — para o servidor (idempotente).
param([string]$Root = "F:\PandoraAstra")
$PidFile = Join-Path $Root "pandora.pid"
if (-not (Test-Path $PidFile)) {
    Write-Host "Pandora Astra não está rodando (sem arquivo PID)."
    exit 0
}
$pidValue = Get-Content $PidFile -ErrorAction SilentlyContinue
if ($pidValue -and (Get-Process -Id $pidValue -ErrorAction SilentlyContinue)) {
    Stop-Process -Id $pidValue -Force
    Write-Host "Pandora Astra parado (PID $pidValue)."
} else {
    Write-Host "Processo já não existia; limpando PID."
}
Remove-Item $PidFile -ErrorAction SilentlyContinue
