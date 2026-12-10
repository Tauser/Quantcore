# Back up macro, news, on-chain stores and the model registry (never the token or market data).
param([string]$Destination)
. (Join-Path $PSScriptRoot 'common.ps1')
Assert-Installed
Import-QuantCoreEnv
if (-not $Destination) { $Destination = $DefaultBackups }
$arguments = @('-m', 'quantcore.ops', 'backup', $Destination)
Push-Location $Root
try { & $Python @arguments; if ($LASTEXITCODE -ne 0) { throw 'backup failed' } } finally { Pop-Location }
