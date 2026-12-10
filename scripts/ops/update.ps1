# Fast-forward to the remote main, reinstall and run the gate; remember the previous commit.
. (Join-Path $PSScriptRoot 'common.ps1')
Assert-Installed
New-Item -ItemType Directory -Force -Path $State | Out-Null
Push-Location $Root
try {
    if (git status --porcelain --untracked-files=no) { throw 'Local changes present: commit or stash them first' }
    # After a failed update the recorded commit stays the last good one.
    $failed = Join-Path $State 'update-failed'
    if (-not (Test-Path $failed)) { git rev-parse HEAD | Set-Content (Join-Path $State 'previous-commit') }
    Set-Content $failed 'in progress'
    git pull --ff-only
    if ($LASTEXITCODE -ne 0) { throw 'update failed (not a fast-forward)' }
    & $Python -m pip install --quiet -r requirements-dev.lock
    if ($LASTEXITCODE -ne 0) { throw 'dependency installation failed: run scripts\ops\rollback.ps1' }
    & $Python -m pip install --quiet --no-deps -e .
    if ($LASTEXITCODE -ne 0) { throw 'package installation failed: run scripts\ops\rollback.ps1' }
    & $Python scripts\check.py
    if ($LASTEXITCODE -ne 0) { throw 'the gate failed: run scripts\ops\rollback.ps1' }
    Build-Panel
    Remove-Item $failed
} finally { Pop-Location }
