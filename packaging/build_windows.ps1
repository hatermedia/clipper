param(
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Dist = Join-Path $PSScriptRoot "dist\clipper"
$Build = Join-Path $PSScriptRoot "build"
$Release = Join-Path $PSScriptRoot "release"
$Icon = Join-Path $PSScriptRoot "icon.ico"

if (-not (Test-Path $Python)) {
    throw "Python venv not found at $Python. Create it and install the package first."
}

$Version = & $Python -c "import clipper; print(clipper.__version__)"
if (-not $Version) { throw "Could not read clipper.__version__" }

# FFmpeg ships under the GPLv3 and packaging\FFMPEG_SOURCE_MANIFEST.txt records
# its corresponding source plus the exact bundled pair. Authenticate both
# executables before the long PyInstaller run and copy exactly those files.
$FfmpegBin = if ($env:CLIPPER_FFMPEG_DIR) { $env:CLIPPER_FFMPEG_DIR } else { Join-Path $env:USERPROFILE "tools\ffmpeg\bin" }
$FfmpegBinaries = & (Join-Path $PSScriptRoot "verify_ffmpeg.ps1") -BinDir $FfmpegBin

Write-Host "Building Clipper $Version portable..." -ForegroundColor Cyan
Remove-Item -Recurse -Force $Dist, $Build -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $Release | Out-Null

& $Python -m PyInstaller `
    --noconfirm --clean --onedir --console `
    --name clipper `
    --distpath (Join-Path $PSScriptRoot "dist") `
    --workpath $Build `
    --specpath $PSScriptRoot `
    --icon $Icon `
    --collect-all clipper `
    --collect-submodules uvicorn `
    --collect-all faster_whisper `
    --collect-all ctranslate2 `
    --collect-all tokenizers `
    --collect-all onnxruntime `
    --collect-all rapidocr_onnxruntime `
    --collect-all pyclipper `
    --collect-all shapely `
    --collect-all av `
    --hidden-import faster_whisper `
    --hidden-import clipper.web.app `
    --hidden-import uvicorn.logging `
    --hidden-import uvicorn.loops.auto `
    --hidden-import uvicorn.protocols.http.auto `
    --hidden-import uvicorn.protocols.websockets.auto `
    --hidden-import uvicorn.lifespan.on `
    --exclude-module tkinter `
    --exclude-module pytest `
    --exclude-module pip `
    (Join-Path $PSScriptRoot "clipper_entry.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$DistBin = Join-Path $Dist "bin"
New-Item -ItemType Directory -Force $DistBin | Out-Null
foreach ($binary in $FfmpegBinaries) {
    Copy-Item $binary.Path (Join-Path $DistBin $binary.Name) -Force
    Write-Host "Bundled $($binary.Name) ($($binary.Sha256))"
}

Copy-Item (Join-Path $PSScriptRoot "launcher-ui.cmd") (Join-Path $Dist "Clipper UI.cmd") -Force
Copy-Item (Join-Path $PSScriptRoot "launcher-cli.cmd") (Join-Path $Dist "Clipper CLI.cmd") -Force
$ReadmeSource = Join-Path $PSScriptRoot "PORTABLE_README.txt"
$ReadmeText = Get-Content $ReadmeSource -Raw
$ReadmeText = $ReadmeText.Replace("__CLIPPER_VERSION__", $Version)
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText(
    (Join-Path $Dist "README.txt"), $ReadmeText, $Utf8NoBom
)
Copy-Item (Join-Path $Root "LICENSE") (Join-Path $Dist "LICENSE") -Force

& $Python (Join-Path $PSScriptRoot "prepare_whisper_model.py") (Join-Path $PSScriptRoot "models\base.en")
if ($LASTEXITCODE -ne 0) { throw "Could not stage the offline Whisper model" }
& (Join-Path $PSScriptRoot "bundle_runtime.ps1") -Dist $Dist -Python $Python -Root $Root
if ($LASTEXITCODE -ne 0) { throw "Could not bundle runtime dependencies" }

$SizeMb = [math]::Round((Get-ChildItem $Dist -Recurse -File | Measure-Object Length -Sum).Sum / 1MB, 1)
Write-Host "Portable folder: $Dist ($SizeMb MB)" -ForegroundColor Green

if (-not $SkipZip) {
    $Zip = Join-Path $Release "clipper-$Version-windows-x64-portable.zip"
    Write-Host "Compressing to $Zip ..." -ForegroundColor Cyan
    Compress-Archive -Path (Join-Path $Dist "*") -DestinationPath $Zip -CompressionLevel Optimal -Force
    $ZipMb = [math]::Round((Get-Item $Zip).Length / 1MB, 1)
    Write-Host "Zip: $Zip ($ZipMb MB)" -ForegroundColor Green
}
