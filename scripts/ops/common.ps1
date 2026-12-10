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

# True only when the files the API will serve were built now and are all there. The API works
# without the panel, so each caller decides what a failure means.
function Build-Panel {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        Write-Warning 'Node.js not found: the web panel was not built.'
        return $false
    }
    Push-Location (Join-Path $Root 'web')
    try {
        # Out-Host: npm output must not become part of the return value.
        & npm ci --no-audit --no-fund --silent | Out-Host
        if ($LASTEXITCODE -eq 0) { & npm run build --silent | Out-Host }
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'The web panel was not built (see the npm output).'
            return $false
        }
    } finally {
        Pop-Location
    }
    $dist = Join-Path $Root 'web\dist'
    $index = Join-Path $dist 'index.html'
    if (-not (Test-Path $index)) {
        Write-Warning 'The build left no index.html.'
        return $false
    }
    foreach ($match in [regex]::Matches((Get-Content $index -Raw), '(?:src|href)="/(assets/[^"]+)"')) {
        if (-not (Test-Path (Join-Path $dist $match.Groups[1].Value))) {
            Write-Warning "The build lacks $($match.Groups[1].Value)."
            return $false
        }
    }
    return $true
}

# Whether a failed build matters: there is a toolchain, or an older panel would stay served.
function Test-PanelExpected {
    return [bool]((Get-Command npm -ErrorAction SilentlyContinue) -or (Test-Path (Join-Path $Root 'web\dist\index.html')))
}
