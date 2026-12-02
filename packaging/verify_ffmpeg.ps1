# Verifies the exact GPL FFmpeg executables that Clipper bundles.
#
# The two SHA-256 pins live in FFMPEG_SOURCE_MANIFEST.txt, next to the
# corresponding-source provenance, so this script is the single authority used
# by .github\workflows\release.yml, build_desktop.ps1 and build_windows.ps1.
# No build script or workflow repeats the hashes, and nothing here needs
# Python, so CI can authenticate the staged pair before the venv exists.
#
# Emits one object per verified executable (Name, Path, Sha256) and throws on
# a missing file, a missing pin, or any hash mismatch.

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$BinDir,

    [string]$Manifest
)

$ErrorActionPreference = "Stop"

# Resolve the manifest here, not in the parameter default: Windows PowerShell
# 5.1 evaluates defaults in the caller's scope, where $PSScriptRoot is empty.
if (-not $Manifest) {
    $Manifest = Join-Path $PSScriptRoot "FFMPEG_SOURCE_MANIFEST.txt"
}

if (-not (Test-Path $Manifest -PathType Leaf)) {
    throw "FFmpeg source manifest not found: $Manifest"
}
if (-not (Test-Path $BinDir -PathType Container)) {
    throw "FFmpeg binary directory not found: $BinDir"
}

# Pins are "ffmpeg.exe SHA-256:" / "ffprobe.exe SHA-256:" labels followed by
# the 64 hex digits on the next line, exactly as published in the manifest.
# Line endings are normalised first so the match does not depend on checkout
# settings (git may materialise the file with CRLF or LF).
$text = (Get-Content $Manifest -Raw) -replace "`r`n", "`n"
$pattern = "(?m)^[ \t]*(ffmpeg\.exe|ffprobe\.exe)[ \t]+SHA-256:[ \t]*\n[ \t]*([0-9A-Fa-f]{64})[ \t]*$"
$pins = [ordered]@{}
foreach ($match in [regex]::Matches($text, $pattern)) {
    $pins[$match.Groups[1].Value] = $match.Groups[2].Value.ToLowerInvariant()
}
foreach ($exe in @("ffmpeg.exe", "ffprobe.exe")) {
    if (-not $pins.Contains($exe)) {
        throw "FFmpeg source manifest $Manifest has no 'SHA-256:' pin for $exe."
    }
}

$verified = @()
foreach ($exe in $pins.Keys) {
    $path = Join-Path $BinDir $exe
    if (-not (Test-Path $path -PathType Leaf)) {
        throw "Missing ${path}. Set CLIPPER_FFMPEG_DIR to the pinned FFmpeg build."
    }
    $actual = (Get-FileHash $path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $pins[$exe]) {
        throw "SHA-256 mismatch for $exe at ${path}: expected $($pins[$exe]) (from $Manifest), got $actual. Clipper bundles the exact GPL FFmpeg pair recorded in the manifest, so a different or mismatched build cannot be packaged."
    }
    Write-Host "Verified $exe ($actual)"
    $verified += [pscustomobject]@{ Name = $exe; Path = $path; Sha256 = $actual }
}

return $verified
