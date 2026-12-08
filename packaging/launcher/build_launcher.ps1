# Build the stable launcher: a small frozen executable plus its entry point.
#
# It is a separate onedir bundle that contains its own Python runtime, so it does
# not import anything from the Clipper install payload. That is the property that
# makes it survive an install-directory outage.
#
# This is an experimental packaging step. It is not called by release.yml and it
# does not modify the production installer.

param(
    [string]$OutputDir = "",
    [switch]$Quiet
)

$ErrorActionPreference = "Stop"
$Here = $PSScriptRoot
# This script lives in packaging\launcher, so the repository root is two levels up.
$Root = Split-Path -Parent (Split-Path -Parent $Here)
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    # This worktree may not own a venv; fall back to the shared release venv,
    # which sits beside this worktree under the same parent directory.
    $sibling = Join-Path (Split-Path -Parent $Root) "clipper-rc-0.9.8\.venv\Scripts\python.exe"
    if ($env:CLIPPER_LAUNCHER_PYTHON) {
        $Python = $env:CLIPPER_LAUNCHER_PYTHON
    }
    elseif (Test-Path $sibling) {
        $Python = $sibling
    }
}

if (-not (Test-Path $Python)) {
    throw "Python venv not found at $Python"
}
if (-not $OutputDir) {
    $OutputDir = Join-Path $Here "bin"
}

$Work = Join-Path $OutputDir "build"
$Dist = Join-Path $OutputDir "dist"
New-Item -ItemType Directory -Force $OutputDir | Out-Null
Remove-Item -Recurse -Force $Dist, $Work -ErrorAction SilentlyContinue

$Entry = Join-Path $Here "launcher_main.py"
if (-not (Test-Path $Entry)) {
    throw "Launcher entry script not found: $Entry"
}

$Args = @(
    "--noconfirm", "--clean", "--onedir", "--console",
    "--name", "ClipperLauncher",
    "--distpath", $Dist,
    "--workpath", $Work,
    "--specpath", $Work,
    "--paths", (Join-Path $Root "src"),
    "--hidden-import", "clipper.update_recovery",
    "--hidden-import", "clipper.update_manifest",
    "--hidden-import", "clipper.update",
    "--hidden-import", "clipper.signing",
    "--exclude-module", "PySide6",
    "--exclude-module", "numpy",
    "--exclude-module", "scipy",
    "--exclude-module", "cv2",
    "--exclude-module", "onnxruntime",
    "--exclude-module", "av",
    "--exclude-module", "fastapi",
    "--exclude-module", "uvicorn",
    $Entry
)

& $Python -m PyInstaller @Args
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

$Exe = Join-Path $Dist "ClipperLauncher\ClipperLauncher.exe"
if (-not (Test-Path $Exe)) {
    throw "Launcher executable was not produced: $Exe"
}

$Size = [math]::Round(((Get-ChildItem (Split-Path $Exe) -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
if (-not $Quiet) {
    Write-Host ("Launcher bundle: {0} ({1} MB)" -f $Exe, $Size) -ForegroundColor Green
}
[pscustomobject]@{
    Exe = $Exe
    BundleDir = Split-Path $Exe
    SizeMB = $Size
}
