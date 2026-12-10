# Stop the API started by start.ps1 (only a process that really is the QuantCore API).
. (Join-Path $PSScriptRoot 'common.ps1')
$process = Get-ApiProcess
if (-not $process) { Write-Output 'Not running.' }
else {
    # The venv launcher may keep a child interpreter: stop the tree.
    Get-CimInstance Win32_Process -Filter "ParentProcessId=$($process.ProcessId)" |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Stop-Process -Id $process.ProcessId -Force
    Write-Output 'Stopped.'
}
Remove-Item $PidFile -ErrorAction SilentlyContinue
