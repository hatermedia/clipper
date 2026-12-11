# Hosted, unprivileged verification of the signed release artifact.
#
# This is real signed-artifact QA, not a claim that a packaged install was
# exercised. It re-checks the signature, both checksum files, the payload
# manifest, optional compact assets, BUILD_INFO and launcher provenance against
# the exact source commit and pinned key. The packaged-install QA hook is
# separate and fails closed until a harness is committed.

param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [Parameter(Mandatory = $true)][string]$PlanSha256,
    [Parameter(Mandatory = $true)][string]$BuildReportSha256,
    [Parameter(Mandatory = $true)][string]$SigningReportSha256
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -ForbidSigningKey
Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Invalid version '$Version'."
Assert-True ($Mode -cin @('full-only', 'compact')) "Invalid mode '$Mode'."
Assert-Hex64 $ExpectedPublicKey 'ExpectedPublicKey'
Assert-Hex64 $PlanSha256 'PlanSha256'
Assert-Hex64 $BuildReportSha256 'BuildReportSha256'
Assert-Hex64 $SigningReportSha256 'SigningReportSha256'
$ExpectedPublicKey = $ExpectedPublicKey.ToLowerInvariant()

$releaseDir = Join-Path $SignedRoot 'release'
$evidenceDir = Join-Path $SignedRoot 'evidence'
$planPath = Join-Path $evidenceDir 'release-plan.json'
$buildReportPath = Join-Path $evidenceDir 'build-report.json'
$signingReportPath = Join-Path $evidenceDir 'signing-report.json'

Assert-True ((Get-Sha256 $planPath) -ceq $PlanSha256) "release-plan.json does not match the plan hash."
Assert-True ((Get-Sha256 $buildReportPath) -ceq $BuildReportSha256) "build-report.json does not match the build hash."
Assert-True ((Get-Sha256 $signingReportPath) -ceq $SigningReportSha256) "signing-report.json does not match the signing hash."

$plan = Read-JsonFile $planPath
Assert-PlanMatchesInputs -Plan $plan
$buildReport = Read-JsonFile $buildReportPath
$signingReport = Read-JsonFile $signingReportPath

Assert-True ([string]$buildReport.kind -ceq 'clipper-unsigned-build') "Not an unsigned build report."
Assert-True ($buildReport.signed -eq $false) "The build report claims to be signed."
Assert-True ([string]$buildReport.source_commit -ceq [string]$plan.source_commit) "Build report source commit does not match the plan."
Assert-True ([string]$buildReport.version -ceq $Version) "Build report version does not match."
Assert-True ([string]$buildReport.mode -ceq $Mode) "Build report mode does not match."
Assert-True ([string]$buildReport.public_key -ceq $ExpectedPublicKey) "Build report public key does not match."
Assert-True ([string]$buildReport.plan_sha256 -ceq $PlanSha256) "Build report is not bound to this plan."

Assert-True ([string]$signingReport.kind -ceq 'clipper-signing-report') "Not a signing report."
Assert-True ($signingReport.signed -eq $true) "The signing report does not claim a signature."
Assert-True ([string]$signingReport.source_commit -ceq [string]$plan.source_commit) "Signing report source commit does not match the plan."
Assert-True ([string]$signingReport.version -ceq $Version) "Signing report version does not match."
Assert-True ([string]$signingReport.mode -ceq $Mode) "Signing report mode does not match."
Assert-True ([string]$signingReport.public_key -ceq $ExpectedPublicKey) "Signing report public key does not match."
Assert-True ([string]$signingReport.plan_sha256 -ceq $PlanSha256) "Signing report is not bound to this plan."
Assert-True ([string]$signingReport.build_report_sha256 -ceq $BuildReportSha256) "Signing report is not bound to this build."
if ($Mode -ceq 'compact') {
    Assert-True ([string]$signingReport.base_version -ceq $BaseVersion) "Signing report base version does not match."
}

$tarballNames = @(Get-PinnedTarballNames $SourceRoot)
$artifactRecords = Assert-ReleaseChecksumSet `
    -ReleaseDir $releaseDir `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -TarballNames $tarballNames

$sigFiles = @(Get-ChildItem -LiteralPath $releaseDir -Recurse -File -Filter '*.sig')
Assert-True ($sigFiles.Count -eq 1) "Expected exactly one detached signature, found $($sigFiles.Count)."
$expectedSig = Join-Path $releaseDir "SHA256SUMS-$Version.txt.sig"
Assert-True ($sigFiles[0].FullName -ceq (Resolve-Path -LiteralPath $expectedSig).Path) "Unexpected signature file: $($sigFiles[0].Name)"
Assert-True ((Get-Sha256 $expectedSig) -ceq [string]$signingReport.signature_sha256) "The signature file does not match the signing report."
Assert-True ((Get-Sha256 (Join-Path $releaseDir "SHA256SUMS-$Version.txt")) -ceq [string]$signingReport.checksums_sha256) "The signed checksum file does not match the signing report."

$python = (Get-Command python -ErrorAction Stop).Source
$verifyArgs = @(
    (Join-Path $SourceRoot 'packaging\verify_release.py'),
    '--release-dir', $releaseDir,
    '--version', $Version,
    '--require-portable',
    '--require-manifest'
)
& $python @verifyArgs
Assert-True ($LASTEXITCODE -eq 0) "packaging/verify_release.py failed ($LASTEXITCODE)."

$publishArgs = @(
    (Join-Path $SourceRoot 'packaging\prepare_compact_release.py'),
    'publish-check',
    '--release-dir', $releaseDir,
    '--version', $Version,
    '--public-key', $ExpectedPublicKey
)
& $python @publishArgs
Assert-True ($LASTEXITCODE -eq 0) "The compact/full publish gate failed ($LASTEXITCODE)."

if ($Mode -ceq 'compact') {
    $stagedArgs = @(
        (Join-Path $SourceRoot 'packaging\prepare_compact_release.py'),
        'verify-staged',
        '--release-dir', $releaseDir,
        '--version', $Version,
        '--base-version', $BaseVersion,
        '--public-key', $ExpectedPublicKey
    )
    & $python @stagedArgs
    Assert-True ($LASTEXITCODE -eq 0) "The signed compact asset set did not verify ($LASTEXITCODE)."
}

$buildInfoPath = Join-Path $evidenceDir 'BUILD_INFO.txt'
Assert-True (Test-Path -LiteralPath $buildInfoPath -PathType Leaf) "Evidence BUILD_INFO.txt is missing."
$buildInfoLines = [System.IO.File]::ReadAllLines($buildInfoPath)
Assert-True ($buildInfoLines -contains "Clipper $Version") "BUILD_INFO.txt does not report Clipper $Version."
Assert-True ($buildInfoLines -contains "Commit: $($plan.source_commit)") "BUILD_INFO.txt does not record source commit $($plan.source_commit)."

$launcherPath = Join-Path $evidenceDir 'ClipperLauncher.build.json'
$launcher = Read-JsonFile $launcherPath
Assert-True ([int]$launcher.schema -eq 1) "Unsupported launcher metadata schema."
Assert-True ([string]$launcher.entry -ceq 'ClipperLauncher.exe') "Launcher metadata has an unexpected entry point."
$launcherKeys = @($launcher.pinned_public_keys | ForEach-Object { ([string]$_).ToLowerInvariant() })
Assert-True ($launcherKeys.Count -eq 1 -and $launcherKeys[0] -ceq $ExpectedPublicKey) "The launcher does not pin the release key."

# Prove the Setup interlock capability from the exact signed installer bytes,
# without executing it. This mirrors the compile-time marker build_installer
# already requires and prepare_compact_release later binds into the envelope.
function Test-InterlockMarker([string]$Path, [string]$Marker) {
    $latin1 = [System.Text.Encoding]::GetEncoding(28591)
    $needle = $latin1.GetString([System.Text.Encoding]::Unicode.GetBytes($Marker))
    $overlap = $needle.Length - 1
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $chunk = New-Object byte[] (1024 * 1024)
        $carry = ''
        while (($read = $stream.Read($chunk, 0, $chunk.Length)) -gt 0) {
            $text = $carry + $latin1.GetString($chunk, 0, $read)
            if ($text.IndexOf($needle, [System.StringComparison]::Ordinal) -ge 0) { return $true }
            $keep = [Math]::Min($overlap, $text.Length)
            $carry = if ($keep -gt 0) { $text.Substring($text.Length - $keep) } else { '' }
        }
        return $false
    }
    finally {
        $stream.Dispose()
    }
}
$installerPath = Join-Path $releaseDir "ClipperSetup-$Version.exe"
Assert-True (Test-InterlockMarker -Path $installerPath -Marker 'ClipperSetupInterlockProtocol1') "The signed installer does not carry the Setup interlock marker."

New-Item -ItemType Directory -Force $OutDir | Out-Null
$report = [ordered]@{
    schema                  = 1
    kind                    = 'clipper-signed-static-qa'
    repository              = 'hatermedia/clipper'
    source_commit           = [string]$plan.source_commit
    version                 = $Version
    mode                    = $Mode
    base_version            = if ($Mode -ceq 'compact') { $BaseVersion } else { $null }
    release_tag             = [string]$plan.release_tag
    public_key              = $ExpectedPublicKey
    plan_sha256             = $PlanSha256
    build_report_sha256     = $BuildReportSha256
    signing_report_sha256   = $SigningReportSha256
    assets                  = $artifactRecords
    checks                  = [ordered]@{
        signature          = $true
        checksum_pair      = $true
        installer          = $true
        portable            = $true
        payload_manifest   = $true
        compact_assets     = ($Mode -ceq 'compact')
        build_info         = $true
        launcher_metadata  = $true
        setup_interlock    = $true
    }
    packaged_qa             = 'not_run'
    passed                  = $true
    verified_at_utc         = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
}
$reportPath = Join-Path $OutDir 'qa-static-report.json'
Write-JsonFile $reportPath $report
Write-Host "Signed static QA passed for Clipper $Version ($Mode); report $reportPath"
exit 0
