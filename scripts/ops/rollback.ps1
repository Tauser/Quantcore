# Return to the commit recorded by update.ps1 (a detached checkout; nothing is discarded).
. (Join-Path $PSScriptRoot 'common.ps1')
Assert-Installed
$file = Join-Path $State 'previous-commit'
if (-not (Test-Path $file)) { throw 'No previous commit recorded' }
$commit = (Get-Content $file -Raw).Trim()
if ($commit -notmatch '^[0-9a-f]{40}$') { throw 'The recorded commit is not a hash' }
Push-Location $Root
try {
    if (git status --porcelain --untracked-files=no) { throw 'Local changes present: commit or stash them first' }
    git checkout --detach $commit
    if ($LASTEXITCODE -ne 0) { throw 'checkout failed' }
    & $Python -m pip install --quiet -r requirements-dev.lock
    if ($LASTEXITCODE -ne 0) { throw 'dependency installation failed' }
    & $Python -m pip install --quiet --no-deps -e .
    if ($LASTEXITCODE -ne 0) { throw 'package installation failed' }
    if ((Test-Path (Join-Path $Root 'web\package.json')) -and -not (Build-Panel) -and (Test-PanelExpected)) {
        throw 'code and packages are back, but the panel was not rebuilt: fix npm and run it again'
    }
    Remove-Item (Join-Path $State 'update-failed') -ErrorAction SilentlyContinue
    Write-Output "Now at $commit. Return with: git checkout main"
} finally { Pop-Location }
