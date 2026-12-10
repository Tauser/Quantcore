# Verify a backup and restore it into a folder (default: a new, separate one to inspect).
param([Parameter(Mandatory)][string]$Backup, [string]$Target, [switch]$Force)
. (Join-Path $PSScriptRoot 'common.ps1')
Assert-Installed
if (-not $Target) { $Target = Join-Path $Root '.artifacts\restore-check' }
$arguments = @('-m', 'quantcore.ops', 'restore', $Backup, $Target)
if ($Force) { $arguments += '--force' }
Push-Location $Root
try { & $Python @arguments; if ($LASTEXITCODE -ne 0) { throw 'restore failed' } } finally { Pop-Location }
