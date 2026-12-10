# Start the API on 127.0.0.1 in the background; logs rotate under .artifacts\ops\logs.
param([int]$Port = 8000)
. (Join-Path $PSScriptRoot 'common.ps1')
Assert-Installed
Import-QuantCoreEnv
if (Get-ApiProcess) { Write-Output 'Already running.'; return }
New-Item -ItemType Directory -Force -Path $State | Out-Null
if (-not $env:QUANTCORE_API_LOG_DIR) { $env:QUANTCORE_API_LOG_DIR = Join-Path $State 'logs' }
$process = Start-Process -FilePath $Python -ArgumentList '-m', 'quantcore.api', '--host', '127.0.0.1', '--port', $Port `
    -WorkingDirectory $Root -WindowStyle Hidden -PassThru
Set-Content -Path $PidFile -Value $process.Id
Set-Content -Path (Join-Path $State 'api.port') -Value $Port
$listening = $false
foreach ($attempt in 1..20) {
    Start-Sleep -Milliseconds 500
    if ($process.HasExited) { break }
    $ids = @($process.Id) + @((Get-CimInstance Win32_Process -Filter "ParentProcessId=$($process.Id)").ProcessId)
    $owner = (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue).OwningProcess
    if ($owner | Where-Object { $ids -contains $_ }) { $listening = $true; break }
}
if (-not $listening) {
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    Remove-Item $PidFile
    throw 'The API did not start (is the token set and the port free?)'
}
Write-Output "Started on http://127.0.0.1:$Port (pid $($process.Id))."
