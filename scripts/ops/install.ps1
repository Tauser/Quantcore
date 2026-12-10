# Create the virtual environment, install the pinned dependencies and, once, an API token.
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not (Test-Path $Python)) {
    & py -3.14 -m venv (Join-Path $Root '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.14 is required' }
}
& $Python -m pip install --quiet -r (Join-Path $Root 'requirements-dev.lock')
if ($LASTEXITCODE -ne 0) { throw 'dependency installation failed' }
& $Python -m pip install --quiet --no-deps -e $Root
if ($LASTEXITCODE -ne 0) { throw 'package installation failed' }
if (Get-Command npm -ErrorAction SilentlyContinue) {
    Push-Location (Join-Path $Root 'web')
    try {
        & npm ci --no-audit --no-fund --silent
        if ($LASTEXITCODE -ne 0) { throw 'panel dependency installation failed' }
        & npm run build --silent
        if ($LASTEXITCODE -ne 0) { throw 'panel build failed' }
    } finally {
        Pop-Location
    }
} else {
    Write-Warning 'Node.js not found: the API works, but the web panel was not built.'
}
New-Item -ItemType Directory -Force -Path $State | Out-Null
$hasToken = (Test-Path $EnvFile) -and (Select-String -Path $EnvFile -Pattern '^QUANTCORE_API_TOKEN=' -Quiet)
if (-not $hasToken) {
    $bytes = [byte[]]::new(32)
    [Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    $token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    # A file without a final newline would glue the token to its last line.
    if ((Test-Path $EnvFile) -and (Get-Content $EnvFile -Raw) -and -not (Get-Content $EnvFile -Raw).EndsWith("`n")) {
        Add-Content -Path $EnvFile -Value ''
    }
    Add-Content -Path $EnvFile -Value "QUANTCORE_API_TOKEN=$token"
    Write-Output 'A new API token was written to .env (not shown).'
} else {
    Write-Output 'An API token already exists in .env (unchanged).'
}
# Only the current user may read the file that holds the secrets.
& icacls $EnvFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'could not restrict the permissions of .env' }
Write-Output 'Installed.'
