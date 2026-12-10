# Shared helpers of the QuantCore operation scripts (dot-sourced). Loopback only.
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$State = Join-Path $Root '.artifacts\ops'
$PidFile = Join-Path $State 'api.pid'
$EnvFile = Join-Path $Root '.env'
$DefaultBackups = Join-Path (Split-Path $Root -Parent) 'QuantCore-backups'

function Import-QuantCoreEnv {
    # Reads KEY=VALUE lines of the git-ignored .env into this process only.
    if (Test-Path $EnvFile) {
        foreach ($line in Get-Content $EnvFile) {
            if ($line -match '^\s*(export\s+)?([A-Z][A-Z0-9_]*)=(.*)$') {
                [Environment]::SetEnvironmentVariable($Matches[2], $Matches[3].Trim().Trim('"', "'"), 'Process')
            }
        }
    }
}

function Assert-Installed {
    if (-not (Test-Path $Python)) { throw 'Virtual environment missing: run scripts\ops\install.ps1' }
}

function Get-ApiProcess {
    if (-not (Test-Path $PidFile)) { return $null }
    $id = [int](Get-Content $PidFile -Raw)
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
    if ($process -and $process.CommandLine -match 'quantcore\.api') { return $process }
    return $null
}

# The web panel is optional: a failure here leaves the API working and says so.
function Build-Panel {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        Write-Warning 'Node.js not found: the API works, but the web panel was not built.'
        return
    }
    Push-Location (Join-Path $Root 'web')
    try {
        & npm ci --no-audit --no-fund --silent
        if ($LASTEXITCODE -eq 0) { & npm run build --silent }
        if ($LASTEXITCODE -ne 0) { Write-Warning 'The web panel was not built (see the npm output).' }
    } finally {
        Pop-Location
    }
}
