# Ask the running API for liveness and readiness, with the token in the Authorization header.
param([int]$Port = 0)
. (Join-Path $PSScriptRoot 'common.ps1')
Import-QuantCoreEnv
if ($Port -eq 0) {
    $file = Join-Path $State 'api.port'
    $Port = if (Test-Path $file) { [int](Get-Content $file -Raw) } else { 8000 }
}
if (-not $env:QUANTCORE_API_TOKEN) { throw 'QUANTCORE_API_TOKEN is not set' }
# The token goes only to a listener that is the API this machine started.
$process = Get-ApiProcess
if (-not $process) { throw 'The API started by start.ps1 is not running' }
$owners = (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue).OwningProcess
$children = (Get-CimInstance Win32_Process -Filter "ParentProcessId=$($process.ProcessId)").ProcessId
if (-not ($owners | Where-Object { $_ -eq $process.ProcessId -or $children -contains $_ })) {
    throw "Port $Port is not held by the QuantCore API"
}
$headers = @{ Authorization = "Bearer $($env:QUANTCORE_API_TOKEN)" }
$base = "http://127.0.0.1:$Port/api/v1"
$health = Invoke-RestMethod -Uri "$base/health" -Headers $headers -TimeoutSec 10
$ready = Invoke-RestMethod -Uri "$base/ready" -Headers $headers -TimeoutSec 20
[pscustomobject]@{ health = $health.status; datasets = ($ready | ForEach-Object { "$($_.name)=$($_.available)" }) -join ' ' }
