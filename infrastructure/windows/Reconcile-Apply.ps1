# Pandora Astra - aplica reconciliacao de assinaturas SEM expor o token.
# O token e lido do .env local da VM e usado so no header da chamada
# localhost. Uso:
#   .\Reconcile-Apply.ps1 -CheckOnly
#   .\Reconcile-Apply.ps1 -PayloadFile C:\temp\reconcile.json
# Payload: {"provider":"stripe","external_id":"sub_...","plan_id":"pro",
#           "status":"active","email":"cliente@exemplo.com",
#           "current_period_end":"2027-01-23T00:00:00Z"}
param(
  [string]$PayloadFile = "",
  [switch]$CheckOnly,
  [switch]$State,
  [string]$EnvFile = "F:\PandoraAstra\.env",
  [string]$BaseUrl = "http://127.0.0.1:8810"
)
$ErrorActionPreference = "Stop"
$token = $null
foreach ($line in Get-Content $EnvFile) {
  if ($line -match '^\s*PANDORA_BILLING_RECONCILE_TOKEN\s*=\s*(.+)\s*$') {
    $token = $Matches[1].Trim().Trim('"').Trim("'")
  }
}
if (-not $token) { throw "PANDORA_BILLING_RECONCILE_TOKEN ausente no .env" }
$headers = @{ "x-billing-token" = $token }
if ($State) {
  $resp = Invoke-RestMethod -Method Get -Headers $headers `
    -Uri "$BaseUrl/api/v1/billing/reconcile/state" -TimeoutSec 30
  $resp | ConvertTo-Json -Depth 6 -Compress
  exit 0
}
if ($CheckOnly) {
  $resp = Invoke-RestMethod -Method Get -Headers $headers `
    -Uri "$BaseUrl/api/v1/billing/reconcile/state" -TimeoutSec 30
  Write-Output ("OK token aceito; assinaturas conhecidas=" +
    @($resp.subscriptions).Count + " eventos pendentes=" +
    @($resp.pending_events).Count)
  exit 0
}
if (-not $PayloadFile) { throw "Informe -PayloadFile ou -CheckOnly" }
$body = Get-Content $PayloadFile -Raw
$result = Invoke-RestMethod -Method Post -Headers $headers `
  -ContentType "application/json" -Body $body `
  -Uri "$BaseUrl/api/v1/billing/reconcile" -TimeoutSec 30
$result | ConvertTo-Json -Compress
