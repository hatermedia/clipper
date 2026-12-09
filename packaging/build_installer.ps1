param(
    [string]$Version = "",
    [switch]$SkipBuild,
    # Offline Ed25519 release key (packaging\sign_release.py keygen). When set,
    # SHA256SUMS-<version>.txt.sig is written for upload with the release.
    [string]$SigningKey = "",
    # Emit the compact-update base manifest from the exact tree NSIS packages.
    # Off by default: enabling it adds an asset, it does not change the installer.
    [switch]$EmitCompactManifest,
    # Experimental: install the frozen stable launcher and point shortcuts at it.
    # Off by default, so a normal release build is byte-identical to today's.
    [string]$StableLauncherSource = "",
    # Runtime install location for the launcher, relative to the install root.
    [string]$LauncherSubdir = "",
    [string]$TransactionRoot = "",
    [switch]$EnableRecovery
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$AppDir = Join-Path $PSScriptRoot "desktop-dist\Clipper"
$Release = Join-Path $PSScriptRoot "release"
$Makensis = Join-Path $env:USERPROFILE "tools\nsis\nsis-3.11\makensis.exe"

function Get-ReleaseConfig {
    param([string]$Expression)
    $code = "import sys; sys.path.insert(0, r'$Root\src'); import clipper.update as u; print($Expression)"
    $value = (& $Python -c $code | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Could not read release configuration ($LASTEXITCODE)" }
    return $value
}

# Provenance check for the frozen stable launcher. It never executes the bundle:
# it verifies the build metadata written by build_launcher.ps1, every listed hash
# and byte count, the exact pinned key set, and that no unlisted file would ride
# along into the installer.
function Assert-LauncherBundle {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string[]]$PinnedKeys
    )
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
        throw "Stable launcher source is not a folder: $Source"
    }
    $Source = (Resolve-Path -LiteralPath $Source).Path
    $sourceItem = Get-Item -LiteralPath $Source
    if ($sourceItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        throw "Stable launcher source is a reparse point; refusing to package through it: $Source"
    }
    $entry = Join-Path $Source "ClipperLauncher.exe"
    $internal = Join-Path $Source "_internal"
    $metaPath = Join-Path $Source "ClipperLauncher.build.json"
    if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
        throw "Stable launcher bundle has no ClipperLauncher.exe: $Source"
    }
    if (-not (Test-Path -LiteralPath $internal -PathType Container)) {
        throw "Stable launcher bundle has no _internal runtime folder: $Source"
    }
    if (-not (Test-Path -LiteralPath $metaPath -PathType Leaf)) {
        throw "Stable launcher build metadata is missing (rebuild with packaging\launcher\build_launcher.ps1): $metaPath"
    }
    try {
        $meta = Get-Content -LiteralPath $metaPath -Raw | ConvertFrom-Json
    }
    catch {
        throw "Stable launcher build metadata is not readable JSON: $metaPath"
    }
    if ($meta.schema -ne 1 -or [string]$meta.entry -ne "ClipperLauncher.exe") {
        throw "Stable launcher build metadata has an unsupported schema or entry point"
    }
    $metaKeys = @($meta.pinned_public_keys | ForEach-Object { ([string]$_).Trim().ToLowerInvariant() } | Where-Object { $_ })
    $expectedKeys = @($PinnedKeys | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
    if ($metaKeys.Count -eq 0) {
        throw "Stable launcher build metadata names no pinned release key; recovery could never authenticate"
    }
    if (($metaKeys -join ',') -ne ($expectedKeys -join ',')) {
        throw "Stable launcher pins [$($metaKeys -join ', ')] but this source configures [$($expectedKeys -join ', ')]; rebuild the launcher from this checkout"
    }

    $files = @($meta.files)
    if ($files.Count -eq 0) {
        throw "Stable launcher build metadata lists no files"
    }
    $listed = @{}
    foreach ($file in $files) {
        $relative = [string]$file.path
        if ([string]::IsNullOrWhiteSpace($relative) -or
            $relative -match '^(?:[\\/]|[A-Za-z]:)' -or
            $relative -match '(^|[\\/])\.\.([\\/]|$)') {
            throw "Stable launcher build metadata contains an unsafe path: $relative"
        }
        $full = Join-Path $Source $relative
        if (-not (Test-Path -LiteralPath $full -PathType Leaf)) {
            throw "Stable launcher file listed in metadata is missing: $relative"
        }
        if ((Get-Item -LiteralPath $full).Length -ne [int64]$file.bytes) {
            throw "Stable launcher file size does not match its build metadata: $relative"
        }
        $hash = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($hash -ne ([string]$file.sha256).ToLowerInvariant()) {
            throw "Stable launcher file hash does not match its build metadata: $relative"
        }
        $listed[$relative.ToLowerInvariant()] = $true
    }
    if (-not $listed.ContainsKey("clipperlauncher.exe")) {
        throw "Stable launcher build metadata does not list ClipperLauncher.exe"
    }
    if (@($listed.Keys | Where-Object { $_.StartsWith("_internal\") }).Count -eq 0) {
        throw "Stable launcher build metadata lists no _internal runtime file"
    }

    # Fail closed against extra files: File /r would package anything present,
    # including a file the metadata never vouched for.
    $links = @(Get-ChildItem -LiteralPath $Source -Recurse -Force |
        Where-Object { $_.Attributes -band [System.IO.FileAttributes]::ReparsePoint })
    if ($links.Count -gt 0) {
        throw "Stable launcher bundle contains a reparse point; refusing to package: $($links[0].FullName)"
    }
    $actual = @(Get-ChildItem -LiteralPath $Source -Recurse -File -Force |
        ForEach-Object { $_.FullName.Substring($Source.Length + 1).ToLowerInvariant() } |
        Where-Object { $_ -ne "clipperlauncher.build.json" })
    $unlisted = @($actual | Where-Object { -not $listed.ContainsKey($_) })
    if ($unlisted.Count -gt 0) {
        throw "Stable launcher bundle contains unlisted file(s): $($unlisted -join ', ')"
    }
    if ($actual.Count -ne $listed.Count) {
        throw "Stable launcher bundle file list does not match its build metadata"
    }
}

if (-not $Version) {
    $Version = & $Python -c "import clipper; print(clipper.__version__)"
}
if (-not $Version) { throw "Could not read Clipper version" }
$Commit = (& git -C $Root rev-parse HEAD).Trim()
if (-not $Commit) { throw "Could not read the source commit" }
$Dirty = (& git -C $Root status --porcelain)
if ($Dirty) {
    throw "Refusing to package from a dirty working tree. Commit or stash changes first."
}
$Parts = $Version.Split(".")
while ($Parts.Count -lt 3) { $Parts += "0" }
$ViVersion = "$($Parts[0]).$($Parts[1]).$($Parts[2]).0"

# Fail closed before any build work: a compact-enabled source must ship the
# launcher and opt-in recovery, and the launcher must prove (from its build
# metadata, never by running it) that it is the complete bundle built with the
# exact keys this source configures.
$CompactClient = Get-ReleaseConfig "'1' if u.COMPACT_UPDATES else '0'"
$PinnedKeys = @((Get-ReleaseConfig "(','.join(k.lower() for k in u.UPDATE_PUBLIC_KEYS))") -split ',' | Where-Object { $_ })
if ($CompactClient -eq '1') {
    if (-not $StableLauncherSource) {
        throw "COMPACT_UPDATES is enabled in this source, so this build must provision the stable launcher (-StableLauncherSource). A compact client without its runner could never apply an update."
    }
    if (-not $EnableRecovery) {
        throw "COMPACT_UPDATES is enabled in this source, so -EnableRecovery is required. Without the opt-in recovery switch an interrupted activation could not be restored."
    }
}
elseif ($EnableRecovery) {
    throw "-EnableRecovery requires -StableLauncherSource."
}
if ($StableLauncherSource) {
    if ($PinnedKeys.Count -eq 0) {
        throw "Provisioning the stable launcher requires a pinned release key in UPDATE_PUBLIC_KEYS."
    }
    Assert-LauncherBundle -Source $StableLauncherSource -PinnedKeys $PinnedKeys
}

if (-not $SkipBuild) {
    & (Join-Path $PSScriptRoot "build_desktop.ps1")
    if ($LASTEXITCODE -ne 0) { throw "Desktop build failed" }
}

if (-not (Test-Path (Join-Path $AppDir "Clipper.exe"))) {
    throw "Clipper.exe not found in $AppDir. Run packaging\build_desktop.ps1 first."
}
$RequiredFiles = @(
    "Clipper.exe",
    "README.txt",
    "BUILD_INFO.txt",
    "close_clipper.ps1",
    "THIRD_PARTY_NOTICES.txt",
    "FFMPEG_NOTICE.txt",
    "COPYING.GPLv3.txt",
    "licenses\Apache-2.0.txt",
    "licenses\MPL-2.0.txt",
    "bin\ffmpeg.exe",
    "bin\ffprobe.exe",
    "_internal\clipper\assets\models\base.en\model.bin"
)
foreach ($relative in $RequiredFiles) {
    if (-not (Test-Path (Join-Path $AppDir $relative))) {
        throw "Release payload is missing $relative. Rebuild with packaging\build_desktop.ps1."
    }
}
& $Python (Join-Path $PSScriptRoot "sanitize_payload.py") `
    --dist $AppDir `
    --version $Version `
    --commit $Commit `
    --check
if ($LASTEXITCODE -ne 0) {
    throw "Release payload failed the packaging integrity check. Rebuild with packaging\build_desktop.ps1."
}
$ExeInfo = (Get-Item (Join-Path $AppDir "Clipper.exe")).VersionInfo
if ($ExeInfo.FileVersion -ne $Version -or $ExeInfo.ProductVersion -ne $Version) {
    throw "Clipper.exe version resource does not match $Version. Rebuild the desktop payload."
}
if ($ExeInfo.ProductName -ne "Clipper" -or $ExeInfo.CompanyName -ne "hatermedia") {
    throw "Clipper.exe product metadata is incorrect. Rebuild the desktop payload."
}
$ReadmePath = Join-Path $AppDir "README.txt"
$ReadmeText = Get-Content $ReadmePath -Raw
if (-not $ReadmeText.Contains("Clipper $Version - Windows x64")) {
    throw "README.txt does not contain the build version $Version. Rebuild the desktop payload."
}
if ($ReadmeText.Contains("__CLIPPER_VERSION__")) {
    throw "README.txt still contains the version placeholder. Rebuild the desktop payload."
}
if (-not (Test-Path $Makensis)) {
    throw "NSIS not found at $Makensis"
}

New-Item -ItemType Directory -Force $Release | Out-Null

# Emit the payload manifest from the exact tree NSIS is about to package, before
# makensis runs. The manifest lists payload files only; files NSIS generates at
# install time (Uninstall.exe) are excluded. This must happen in the same build
# as the installer so the manifest describes the exact bytes users receive,
# without relying on reproducible rebuilds.
if ($EmitCompactManifest) {
    $ManifestPath = Join-Path $Release "ClipperManifest-$Version.json"
    Write-Host "Writing payload manifest $ManifestPath ..." -ForegroundColor Cyan
    & $Python (Join-Path $PSScriptRoot "check_payload_parity.py") manifest `
        --dist $AppDir --version $Version --out $ManifestPath
    if ($LASTEXITCODE -ne 0) { throw "Payload manifest generation failed" }
    if (-not (Test-Path $ManifestPath)) { throw "Manifest was not written: $ManifestPath" }
}

Set-Location $PSScriptRoot
Write-Host "Building ClipperSetup-$Version.exe ..." -ForegroundColor Cyan
$MsiArgs = @("/V2", "/DVERSION=$Version", "/DVI_VERSION=$ViVersion")
if ($StableLauncherSource) {
    if (-not (Test-Path (Join-Path $StableLauncherSource "ClipperLauncher.exe"))) {
        throw "Stable launcher source does not contain ClipperLauncher.exe: $StableLauncherSource"
    }
    # The transaction root and the launcher folder are RUNTIME locations supplied
    # as NSIS defines that expand inside the installer. Never compute them from a
    # build-machine path here, or the installer would bake this machine's layout.
    $TxRoot = if ($TransactionRoot) { $TransactionRoot } else { '$LOCALAPPDATA\Clipper' }
    $RecoveryEnabled = if ($EnableRecovery) { 'true' } else { 'false' }
    $MsiArgs += "/DSTABLE_LAUNCHER_DIR_SRC=$StableLauncherSource"
    $MsiArgs += "/DTRANSACTION_ROOT=$TxRoot"
    $MsiArgs += "/DRECOVERY_ENABLED=$RecoveryEnabled"
    if ($LauncherSubdir) { $MsiArgs += "/DSTABLE_LAUNCHER_SUBDIR=$LauncherSubdir" }
    Write-Host "Provisioning stable launcher from $StableLauncherSource" -ForegroundColor Cyan
}
& $Makensis @MsiArgs "clipper.nsi"
if ($LASTEXITCODE -ne 0) { throw "makensis failed with exit code $LASTEXITCODE" }
$Setup = Join-Path $Release "ClipperSetup-$Version.exe"
if (-not (Test-Path $Setup)) { throw "Installer not found: $Setup" }

# Keep SHA256SUMS.txt in sync so the in-app updater and portable users can
# verify downloads.
$Artifacts = @($Setup)
$Portable = Join-Path $Release "clipper-$Version-windows-x64-native.zip"
if (Test-Path $Portable) { $Artifacts += $Portable }
$Dist = Join-Path $Root "dist"
foreach ($name in @(
    "clipper_gg-$Version-py3-none-any.whl",
    "clipper_gg-$Version.tar.gz"
)) {
    $artifact = Join-Path $Dist $name
    if (Test-Path $artifact) { $Artifacts += $artifact }
}
$Sums = Join-Path $Release "SHA256SUMS.txt"
# When a manifest is emitted, prune any signature made for an earlier checksum
# file: it would otherwise look current next to a rewritten versioned file.
$VersionedSums = Join-Path $Release "SHA256SUMS-$Version.txt"
if ($EmitCompactManifest) {
    Remove-Item -LiteralPath "$VersionedSums.sig" -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath "$Sums.sig" -ErrorAction SilentlyContinue
}
$Names = @($Artifacts | ForEach-Object { Split-Path $_ -Leaf })
$Lines = @()
if (Test-Path $Sums) {
    $Lines = @(Get-Content $Sums | Where-Object {
        if (-not $_) { return $false }
        # Drop installer/zip/wheel lines from older versions so the checksum
        # file only describes the release being staged.
        if ($_ -match '\s+(ClipperSetup-.*\.exe|clipper-.*-windows-x64-native\.zip|clipper_gg-.*\.(whl|tar\.gz))$') {
            return $false
        }
        foreach ($name in $Names) {
            if ($_ -match ("\s+" + [regex]::Escape($name) + "$")) { return $false }
        }
        return $true
    })
}
foreach ($artifact in $Artifacts) {
    $Hash = (Get-FileHash $artifact -Algorithm SHA256).Hash.ToLower()
    $Name = Split-Path $artifact -Leaf
    $Lines += "$Hash  $Name"
    Write-Host "SHA-256: $Hash  $Name" -ForegroundColor DarkGray
}
Set-Content -Path $Sums -Value $Lines -Encoding ascii
$VersionedSums = Join-Path $Release "SHA256SUMS-$Version.txt"
Set-Content -Path $VersionedSums -Value $Lines -Encoding ascii
if ($EmitCompactManifest) {
    # The payload manifest is a release artifact in its own right: list it
    # explicitly so the signed checksums describe it.
    $ManifestPath = Join-Path $Release "ClipperManifest-$Version.json"
    if (-not (Test-Path $ManifestPath)) {
        throw "Manifest was not generated, so it cannot be listed: $ManifestPath"
    }
    $ManifestHash = (Get-FileHash $ManifestPath -Algorithm SHA256).Hash.ToLower()
    $ManifestName = Split-Path $ManifestPath -Leaf
    $Lines = @($Lines | Where-Object { $_ -notmatch ("\s+" + [regex]::Escape($ManifestName) + "$") })
    $Lines += "$ManifestHash  $ManifestName"
    Set-Content -Path $Sums -Value $Lines -Encoding ascii
    Set-Content -Path $VersionedSums -Value $Lines -Encoding ascii
    Write-Host "Listed payload manifest: $ManifestName $ManifestHash" -ForegroundColor DarkGray
}
if ($SigningKey) {
    & $Python (Join-Path $PSScriptRoot "sign_release.py") sign $VersionedSums --key $SigningKey
    if ($LASTEXITCODE -ne 0) { throw "Signing $VersionedSums failed" }
    Write-Host "Signature: $VersionedSums.sig" -ForegroundColor Green
} else {
    Write-Host "Checksums are unsigned (no -SigningKey). Builds that set UPDATE_PUBLIC_KEYS will refuse this release." -ForegroundColor Yellow
}
Write-Host ("Installer: {0} ({1:N1} MB)" -f $Setup, ((Get-Item $Setup).Length / 1MB)) -ForegroundColor Green
Write-Host "Checksums: $VersionedSums" -ForegroundColor Green
