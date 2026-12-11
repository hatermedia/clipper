# Sign the exact unsigned checksum metadata with the protected signer.
#
# This script is the only place in the pipeline that reads
# CLIPPER_SIGNING_KEY. It:
#   * verifies the unsigned build report and every artifact digest;
#   * derives the public key from the seed and requires the exact pinned key;
#   * signs SHA256SUMS-<version>.txt with packaging/sign_release.py;
#   * re-verifies the signature against the same pinned key;
#   * rejects a changed checksum file, a stale signature, or a leaked seed.
#
# The key is materialised only in RUNNER_TEMP, removed in `finally`, and never
# printed. The signed upload contains the detached .sig, never key material.

param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [Parameter(Mandatory = $true)][string]$PlanSha256
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -RequireSigningKey
Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Invalid version '$Version'."
Assert-True ($Mode -cin @('full-only', 'compact')) "Invalid mode '$Mode'."
Assert-Hex64 $ExpectedPublicKey 'ExpectedPublicKey'
Assert-Hex64 $PlanSha256 'PlanSha256'
$ExpectedPublicKey = $ExpectedPublicKey.ToLowerInvariant()

$releaseDir = Join-Path $SignedRoot 'release'
$evidenceDir = Join-Path $SignedRoot 'evidence'
$versionedSums = Join-Path $releaseDir "SHA256SUMS-$Version.txt"
$sigPath = "$versionedSums.sig"
Assert-True (Test-Path -LiteralPath $versionedSums -PathType Leaf) "Versioned checksum file is missing: $versionedSums"
Assert-True (-not (Test-Path -LiteralPath $sigPath)) "A signature already exists; refusing to sign twice: $sigPath"

$buildReportPath = Join-Path $evidenceDir 'build-report.json'
$buildReport = Read-JsonFile $buildReportPath
Assert-True ([string]$buildReport.kind -ceq 'clipper-unsigned-build') "Not an unsigned build report."
Assert-True ($buildReport.signed -eq $false) "The build report claims to be signed."
Assert-True ([string]$buildReport.source_commit -ceq (Get-EnvValue 'SOURCE_COMMIT')) "Build report source commit does not match."
Assert-True ([string]$buildReport.version -ceq $Version) "Build report version does not match."
Assert-True ([string]$buildReport.mode -ceq $Mode) "Build report mode does not match."
Assert-True ([string]$buildReport.public_key -ceq $ExpectedPublicKey) "Build report public key does not match."
Assert-True ([string]$buildReport.plan_sha256 -ceq $PlanSha256) "Build report plan hash does not match."
if ($Mode -ceq 'compact') {
    Assert-True ([string]$buildReport.base_version -ceq $BaseVersion) "Build report base version does not match."
    Assert-True ($null -ne $buildReport.compact_stage) "Build report has no compact staging record."
    Assert-True ($buildReport.compact_stage.base_authenticated -eq $true) "The compact base was not authenticated."
    Assert-True ($buildReport.compact_stage.target_authenticated -eq $false) "The target must still be unsigned."
    Assert-True ($buildReport.compact_stage.releasable -eq $false) "An unsigned target must be non-releasable."
    Assert-True ([int]$buildReport.compact_stage.setup_interlock_protocol -eq 1) "The compact stage does not advertise Setup interlock protocol 1."
}

$tarballNames = @(Get-PinnedTarballNames $SourceRoot)
$artifactRecords = Assert-ReleaseChecksumSet `
    -ReleaseDir $releaseDir `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -TarballNames $tarballNames

# The build report's artifact map must describe exactly the same bytes.
$reported = @($buildReport.artifacts.PSObject.Properties.Name | Sort-Object)
$actual = @($artifactRecords.Keys | Sort-Object)
Assert-True (($reported -join "`n") -ceq ($actual -join "`n")) "Build report artifact names do not match the release set."
foreach ($name in $actual) {
    $reportedRecord = $buildReport.artifacts.PSObject.Properties[$name].Value
    Assert-True ($null -ne $reportedRecord) "Build report has no record for $name."
    Assert-True ([string]$reportedRecord.sha256 -ceq $artifactRecords[$name].sha256) "Build report digest for $name does not match the release file."
}

$buildInfoPath = Join-Path $evidenceDir 'BUILD_INFO.txt'
Assert-True (Test-Path -LiteralPath $buildInfoPath -PathType Leaf) "Evidence BUILD_INFO.txt is missing."
$buildInfoLines = [System.IO.File]::ReadAllLines($buildInfoPath)
Assert-True ($buildInfoLines -contains "Clipper $Version") "Evidence BUILD_INFO.txt does not report Clipper $Version."
Assert-True ($buildInfoLines -contains "Commit: $(Get-EnvValue 'SOURCE_COMMIT')") "Evidence BUILD_INFO.txt does not record the source commit."

$python = (Get-Command python -ErrorAction Stop).Source
$keyMaterial = Get-EnvValue 'CLIPPER_SIGNING_KEY'
Assert-True ([bool]$keyMaterial) "CLIPPER_SIGNING_KEY is not provisioned in the protected signing environment. Refusing to sign."
$tempKey = Join-Path $env:RUNNER_TEMP ("clipper-signing-" + [guid]::NewGuid().ToString('N') + '.key')
$seed = ''

try {
    if (Test-Path -LiteralPath $keyMaterial -PathType Leaf) {
        $resolvedKey = (Resolve-Path -LiteralPath $keyMaterial).Path
        $resolvedSource = (Resolve-Path -LiteralPath $SourceRoot).Path
        Assert-True (-not $resolvedKey.StartsWith($resolvedSource, [System.StringComparison]::OrdinalIgnoreCase)) "Refusing a signing key file inside the repository: $resolvedKey"
        $seed = (Get-Content -LiteralPath $keyMaterial -Raw).Trim()
        Write-Host "Signing with the key file supplied through CLIPPER_SIGNING_KEY."
    }
    else {
        $seed = $keyMaterial.Trim()
        Write-Host "Signing with the key material supplied through CLIPPER_SIGNING_KEY."
    }
    Assert-True ($seed -cmatch '^[0-9a-fA-F]{64}$') "CLIPPER_SIGNING_KEY is neither a readable key file nor a 64-character hex Ed25519 seed."
    $seed = $seed.ToLowerInvariant()
    [System.IO.File]::WriteAllText($tempKey, $seed + "`n", (New-Object System.Text.UTF8Encoding($false)))

    $env:CLIPPER_SIGN_SOURCE = $SourceRoot
    $env:CLIPPER_SIGN_KEY_PATH = $tempKey
    $derive = @'
import os
import sys
from pathlib import Path
sys.path.insert(0, os.path.join(os.environ["CLIPPER_SIGN_SOURCE"], "src"))
from clipper import signing
seed = bytes.fromhex(Path(os.environ["CLIPPER_SIGN_KEY_PATH"]).read_text(encoding="ascii").strip())
print(signing.public_key(seed).hex())
'@
    $derived = (& $python -c $derive | Out-String).Trim().ToLowerInvariant()
    Assert-True ($LASTEXITCODE -eq 0 -and $derived -cmatch '^[0-9a-f]{64}$') "Could not derive the signer's public key."
    Assert-True ($derived -ceq $ExpectedPublicKey) "The provisioned signer derives $derived, but this pipeline pins $ExpectedPublicKey. Refusing to sign."

    $before = Get-Sha256 $versionedSums
    & $python (Join-Path $SourceRoot 'packaging\sign_release.py') sign $versionedSums --key $tempKey
    Assert-True ($LASTEXITCODE -eq 0) "packaging/sign_release.py sign failed ($LASTEXITCODE)."

    $after = Get-Sha256 $versionedSums
    Assert-True ($before -ceq $after) "Signing mutated the checksum file it signed."

    & $python (Join-Path $SourceRoot 'packaging\sign_release.py') verify $versionedSums --public-key $ExpectedPublicKey
    Assert-True ($LASTEXITCODE -eq 0) "The new signature does not verify against the pinned public key."

    Assert-True (Test-Path -LiteralPath $sigPath -PathType Leaf) "The signature file was not written."
    $sigText = [System.IO.File]::ReadAllText($sigPath, [System.Text.Encoding]::ASCII)
    Assert-True ($sigText -cmatch '^[0-9a-f]{128}\r?\n$') "The signature file is not one lowercase Ed25519 signature."

    # Scan every uploadable text file (and every file name) for the seed. Large
    # binaries are skipped because they cannot contain an accidentally written
    # hex seed in a readable form, and the key file itself never enters a bundle.
    foreach ($file in @(Get-ChildItem -LiteralPath $SignedRoot -Recurse -File)) {
        Assert-True ($file.Name -notmatch '\.(key|pem|pfx)$') "A private-key-like file is inside the signing upload: $($file.FullName)"
        if ($file.Length -gt 5MB) { continue }
        $bytes = [System.IO.File]::ReadAllBytes($file.FullName)
        $text = [System.Text.Encoding]::ASCII.GetString($bytes)
        Assert-True (-not $text.Contains($seed)) "The signing seed appears in an uploadable file: $($file.FullName)"
    }

    $report = [ordered]@{
        schema              = 1
        kind                = 'clipper-signing-report'
        repository          = 'hatermedia/clipper'
        source_commit       = (Get-EnvValue 'SOURCE_COMMIT')
        version             = $Version
        mode                = $Mode
        base_version        = if ($Mode -ceq 'compact') { $BaseVersion } else { $null }
        public_key          = $ExpectedPublicKey
        plan_sha256         = $PlanSha256
        build_report_sha256 = Get-Sha256 $buildReportPath
        checksums_sha256    = $before
        signature_sha256    = Get-Sha256 $sigPath
        signature_file      = "SHA256SUMS-$Version.txt.sig"
        key_interface       = 'CLIPPER_SIGNING_KEY'
        key_source          = 'environment'
        signed              = $true
        signed_at_utc       = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    $reportPath = Join-Path $evidenceDir 'signing-report.json'
    Write-JsonFile $reportPath $report
    Write-Host "Signed SHA256SUMS-$Version.txt with the pinned key; signature sha256 $($report.signature_sha256)"
}
finally {
    Remove-Item -LiteralPath $tempKey -Force -ErrorAction SilentlyContinue
    Remove-Item Env:\CLIPPER_SIGNING_KEY -ErrorAction SilentlyContinue
    Remove-Item Env:\CLIPPER_SIGN_SOURCE -ErrorAction SilentlyContinue
    Remove-Item Env:\CLIPPER_SIGN_KEY_PATH -ErrorAction SilentlyContinue
    $seed = ''
}
exit 0
