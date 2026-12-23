# Pandora Astra — estado do processo e saúde HTTP.
param(
    [string]$Root = "F:\PandoraAstra",
    [int]$Port = 8123
)
$PidFile = Join-Path $Root "pandora.pid"
$running = $false
if (Test-Path $PidFile) {
    $pidValue = Get-Content $PidFile -ErrorAction SilentlyContinue
    if ($pidValue -and (Get-Process -Id $pidValue -ErrorAction SilentlyContinue)) {
        Write-Host "Processo: rodando (PID $pidValue)"
        $running = $true
    }
}
if (-not $running) { Write-Host "Processo: parado" }
try {
    $live = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health/live" -TimeoutSec 5
    Write-Host "Health live: $($live.status) (versão $($live.version))"
    $ready = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health/ready" -TimeoutSec 5
    Write-Host "Health ready: $($ready.status) banco=$($ready.checks.database) storage=$($ready.checks.storage)"
} catch {
    Write-Host "Health: sem resposta em http://127.0.0.1:$Port ($($_.Exception.Message))"
}
