# Import an externally produced detached signature for a hosted release QA run.
#
# This is the data-only counterpart to sign-checksums.ps1. It never reads a
# signing key, never derives a public key, and never invokes a signer. It:
#   * verifies the unprivileged runner context and the exact pinned public key;
#   * re-validates the signed plan, source tree, and unsigned build report;
#   * authenticates every release file against the uploaded checksum set;
#   * requires the caller's checksum SHA-256 to match the uploaded bytes;
#   * accepts one exact 128-character lowercase-hex Ed25519 signature;
#   * verifies that signature with the reviewed checkout's sign_release.py;
#   * writes the canonical 129-byte ASCII `.sig` without clobbering, and
#   * emits the same signing-report.json schema with honest import provenance.
#
# The signature and checksum digest are data. No file from the uploaded bundle
# is executed, imported, or used as a script source; only the trusted checkout
# at -SourceRoot supplies the verifier.

param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [Parameter(Mandatory = $true)][string]$PlanSha256,
    [Parameter(Mandatory = $true)][string]$SignatureHex,
    [Parameter(Mandatory = $true)][string]$ChecksumsSha256,
    [string]$SignatureSha256 = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -ForbidSigningKey
Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Invalid version '$Version'."
Assert-True ($Mode -cin @('full-only', 'compact')) "Invalid mode '$Mode'."
Assert-Hex64 $ExpectedPublicKey 'ExpectedPublicKey'
Assert-Hex64 $PlanSha256 'PlanSha256'
Assert-Hex64 $ChecksumsSha256 'ChecksumsSha256'
if ($SignatureSha256) { Assert-Hex64 $SignatureSha256 'SignatureSha256' }
$ExpectedPublicKey = $ExpectedPublicKey.ToLowerInvariant()
$ChecksumsSha256 = $ChecksumsSha256.ToLowerInvariant()
if ($SignatureSha256) { $SignatureSha256 = $SignatureSha256.ToLowerInvariant() }

# The import accepts only one canonical lowercase hex signature. It is data, not
# a path, so an uploaded bundle can never choose which file is read as a sig.
# Use \z rather than $: .NET's $ also matches before a trailing newline.
Assert-True ($SignatureHex -cmatch '^[0-9a-f]{128}\z') "SignatureHex must be exactly 128 lowercase hex characters."

$releaseDir = Join-Path $SignedRoot 'release'
$evidenceDir = Join-Path $SignedRoot 'evidence'
$versionedSums = Join-Path $releaseDir "SHA256SUMS-$Version.txt"
$genericSums = Join-Path $releaseDir 'SHA256SUMS.txt'
$sigPath = "$versionedSums.sig"

Assert-True (Test-Path -LiteralPath $versionedSums -PathType Leaf) "Versioned checksum file is missing: $versionedSums"
Assert-True (Test-Path -LiteralPath $genericSums -PathType Leaf) "Generic checksum file is missing: $genericSums"
$existingSigs = @(Get-ChildItem -LiteralPath $SignedRoot -Recurse -File -Filter '*.sig')
Assert-True ($existingSigs.Count -eq 0) "A signature already exists; refusing to import twice: $($existingSigs[0].FullName)"

# The uploaded plan is the same immutable plan asserted by the build and sign
# jobs. Re-check its hash, dispatch inputs, reviewed source tree, and notes.
$planPath = Join-Path $evidenceDir 'release-plan.json'
Assert-True ((Get-Sha256 $planPath) -ceq $PlanSha256) "release-plan.json does not match the plan hash."
$plan = Read-JsonFile $planPath
Assert-PlanMatchesInputs -Plan $plan
Assert-True ([string]$plan.source_commit -ceq (Get-EnvValue 'SOURCE_COMMIT')) "Plan source commit does not match SOURCE_COMMIT."
Assert-True ([string]$plan.main_dispatch_sha -ceq (Get-EnvValue 'GITHUB_SHA')) "Plan was not dispatched from this run's main commit."
Assert-True ([string]$plan.version -ceq $Version) "Plan version does not match."
Assert-True ([string]$plan.mode -ceq $Mode) "Plan mode does not match."
Assert-True ([string]$plan.public_key -ceq $ExpectedPublicKey) "Plan public key does not match the pinned key."

Assert-SourceTree `
    -SourceRoot $SourceRoot `
    -SourceCommit ([string]$plan.source_commit) `
    -Version $Version `
    -Mode $Mode `
    -ExpectedPublicKey $ExpectedPublicKey

$notes = Join-Path $SourceRoot ([string]$plan.release_notes)
Assert-True (Test-Path -LiteralPath $notes -PathType Leaf) "Release notes recorded in the plan are missing: $($plan.release_notes)"

# The unsigned build report must describe this exact release and the same plan.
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

# The caller's digest must equal the exact uploaded bytes before any signature is
# trusted, and the unsigned build report must already have bound those bytes.
$before = Get-Sha256 $versionedSums
Assert-True ($before -ceq $ChecksumsSha256) "ChecksumsSha256 does not match the uploaded checksum file."
Assert-True ($before -ceq (Get-Sha256 $genericSums)) "The two uploaded checksum files are not identical."
foreach ($name in @("SHA256SUMS-$Version.txt", 'SHA256SUMS.txt')) {
    $reported = $buildReport.checksum_files.PSObject.Properties[$name]
    Assert-True ($null -ne $reported) "Build report has no checksum record for $name."
    Assert-True ([string]$reported.Value.sha256 -ceq $before) "Build report checksum digest for $name does not match."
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
$signRelease = Join-Path $SourceRoot 'packaging\sign_release.py'
Assert-True (Test-Path -LiteralPath $signRelease -PathType Leaf) "The reviewed verifier packaging/sign_release.py is missing."

$tempRoot = $env:RUNNER_TEMP
if (-not $tempRoot) { $tempRoot = [System.IO.Path]::GetTempPath() }
$verifyDir = Join-Path $tempRoot ("clipper-import-verify-" + [guid]::NewGuid().ToString('N'))
$tempSig = Join-Path $releaseDir (".clipper-import-" + [guid]::NewGuid().ToString('N') + '.tmp')
$created = $false
$success = $false

try {
    $sigText = $SignatureHex + "`n"
    $sigBytes = [System.Text.Encoding]::ASCII.GetBytes($sigText)
    Assert-True ($sigBytes.Length -eq 129) "The canonical signature is not 129 bytes."

    New-Item -ItemType Directory -Force $verifyDir | Out-Null
    $verifySums = Join-Path $verifyDir "SHA256SUMS-$Version.txt"
    $verifySig = "$verifySums.sig"
    Copy-Item -LiteralPath $versionedSums -Destination $verifySums -Force
    [System.IO.File]::WriteAllBytes($verifySig, $sigBytes)

    $importedSha = Get-Sha256 $verifySig
    if ($SignatureSha256) {
        Assert-True ($importedSha -ceq $SignatureSha256) "SignatureSha256 does not match the imported signature."
    }

    # Cryptographic verification uses only the exact reviewed checkout's
    # sign_release.py, which checks UPDATE_PUBLIC_KEYS formatting too.
    & $python $signRelease verify $verifySums --public-key $ExpectedPublicKey
    Assert-True ($LASTEXITCODE -eq 0) "The imported signature does not verify against the pinned public key."

    # Stage the canonical bytes in the same directory, then rename without
    # clobber. File.Move fails if the destination appeared in the meantime.
    [System.IO.File]::WriteAllBytes($tempSig, $sigBytes)
    Assert-True ((Get-Item -LiteralPath $tempSig).Length -eq 129) "The staged signature is not 129 bytes."
    Assert-True (-not (Test-Path -LiteralPath $sigPath)) "A signature appeared while staging; refusing to clobber: $sigPath"
    [System.IO.File]::Move($tempSig, $sigPath)
    $created = $true

    $sigText = [System.IO.File]::ReadAllText($sigPath, [System.Text.Encoding]::ASCII)
    Assert-True ($sigText -cmatch '^[0-9a-f]{128}\r?\n$') "The signature file is not one lowercase Ed25519 signature."
    Assert-True ((Get-Item -LiteralPath $sigPath).Length -eq 129) "The signature file is not 129 bytes."
    Assert-True ((Get-Sha256 $sigPath) -ceq $importedSha) "The written signature does not match the imported bytes."

    & $python $signRelease verify $versionedSums --public-key $ExpectedPublicKey
    Assert-True ($LASTEXITCODE -eq 0) "The written signature does not verify against the pinned public key."

    $after = Get-Sha256 $versionedSums
    Assert-True ($before -ceq $after) "Importing the signature mutated the checksum file it signs."
    Assert-True (@(Get-ChildItem -LiteralPath $releaseDir -File -Filter '*.sig').Count -eq 1) "Expected exactly one imported signature."

    foreach ($file in @(Get-ChildItem -LiteralPath $SignedRoot -Recurse -File)) {
        Assert-True ($file.Name -notmatch '\.(key|pem|pfx)$') "A private-key-like file is inside the signing upload: $($file.FullName)"
    }

    # Keep the existing schema exactly. The provenance values are honest: the
    # signature came from an external detached signer, and signed_at_utc is the
    # import time because the external signer's clock is not trusted.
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
        key_interface       = 'detached-signature-import'
        key_source          = 'external-detached'
        signed              = $true
        signed_at_utc       = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    $reportPath = Join-Path $evidenceDir 'signing-report.json'
    Write-JsonFile $reportPath $report
    $success = $true
    Write-Host "Imported SHA256SUMS-$Version.txt.sig for the pinned key; signature sha256 $($report.signature_sha256)"
}
finally {
    Remove-Item -LiteralPath $tempSig -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $verifyDir -Recurse -Force -ErrorAction SilentlyContinue
    if (-not $success -and $created -and (Test-Path -LiteralPath $sigPath)) {
        Remove-Item -LiteralPath $sigPath -Force -ErrorAction SilentlyContinue
    }
}
exit 0
