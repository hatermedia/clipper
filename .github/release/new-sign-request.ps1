# Build one outbound signing request from an authenticated unsigned build.
#
# REQUEST ONLY. This script never reads a private key, never creates a signature,
# never executes a build artifact and never contacts the network. It re-validates
# the exact trusted source, plan, build report and unsigned bundle, then writes:
#
#   request.json                 flat schema=1 clipper-sign-request
#   SHA256SUMS-<version>.txt     the exact bytes the offline signer must sign
#
# The workflow adds the GitHub attestation bundle after this script succeeds and
# uploads only those small data files. The request ID is the SHA-256 of the exact
# request.json bytes; it is reported externally and deliberately not embedded.
#
# The dispatch nonce is deliberately absent from the request schema. It is bound
# to the immutable GitHub run title (`Clipper release request <nonce>`), which
# the workflow has already checked against the run API before this script runs.

param(
    [Parameter(Mandatory = $true)][string]$BundleRoot,
    [Parameter(Mandatory = $true)][string]$PlanPath,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$ExpectedPlanSha256,
    [Parameter(Mandatory = $true)][string]$ExpectedBuildReportSha256,
    [Parameter(Mandatory = $true)][string]$ExpectedUnsignedArtifactId,
    [Parameter(Mandatory = $true)][string]$ExpectedUnsignedArtifactDigest,
    [string]$OutDir = (Join-Path $env:RUNNER_TEMP 'sign-request')
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -ForbidSigningKey

$workflowPath = '.github/workflows/release-future.yml'
$expectedWorkflowRef = "$($script:ExpectedRepository)/$workflowPath@refs/heads/main"

Assert-FullCommit $SourceCommit 'SourceCommit'
Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Version must be MAJOR.MINOR.PATCH, not '$Version'."
Assert-True ($Mode -cin @('full-only', 'compact')) "Mode must be full-only or compact, not '$Mode'."
if ($Mode -ceq 'compact') {
    Assert-True ($BaseVersion -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "compact mode needs an exact BaseVersion."
}
else {
    Assert-True (-not $BaseVersion) "full-only mode must not carry a BaseVersion."
}
Assert-Hex64 $ExpectedPlanSha256 'ExpectedPlanSha256'
Assert-Hex64 $ExpectedBuildReportSha256 'ExpectedBuildReportSha256'

$unsignedArtifactId = $ExpectedUnsignedArtifactId.Trim()
Assert-True ($unsignedArtifactId -cmatch '^[1-9][0-9]*$') "UnsignedArtifactId must be the positive numeric GitHub artifact ID."
$unsignedArtifactIdNumber = [long]$unsignedArtifactId

$digestText = $ExpectedUnsignedArtifactDigest.Trim().ToLowerInvariant()
if ($digestText -cmatch '^sha256:([0-9a-f]{64})$') {
    $unsignedArtifactDigest = $Matches[1]
}
elseif ($digestText -cmatch '^([0-9a-f]{64})$') {
    $unsignedArtifactDigest = $Matches[1]
}
else {
    Fail "UnsignedArtifactDigest must be a SHA-256 digest from the GitHub upload output or artifact API."
}

# The request may only describe the exact first-attempt run of this workflow on
# main, at the exact dispatch commit. Re-runs cannot mint a second request.
$dispatchSha = (Get-EnvValue 'GITHUB_SHA').ToLowerInvariant()
$runId = Get-EnvValue 'GITHUB_RUN_ID'
$runAttempt = Get-EnvValue 'GITHUB_RUN_ATTEMPT'
Assert-True ($SourceCommit -ceq $dispatchSha) "SourceCommit does not equal the trusted dispatch commit."
Assert-True ($runId -cmatch '^[1-9][0-9]*$') "GITHUB_RUN_ID is not a positive numeric run ID."
Assert-True ($runAttempt -ceq '1') "Signing requests are produced only by run attempt 1, not '$runAttempt'."
$runIdNumber = [long]$runId
$runAttemptNumber = [long]$runAttempt
Assert-True ((Get-EnvValue 'GITHUB_WORKFLOW_REF') -ceq $expectedWorkflowRef) "The workflow is not the exact reviewed $workflowPath on refs/heads/main."

# The dispatch nonce stays out of the request schema; its authoritative binding
# is the immutable run title, which the workflow verified against the run API.
# Re-check the input shape here so a rewired invocation cannot mint a request
# without the explicit local-command nonce.
$dispatchNonce = Get-EnvValue 'INPUT_DISPATCH_NONCE'
Assert-True ($dispatchNonce -cmatch '^[0-9a-f]{32}$') "INPUT_DISPATCH_NONCE must be exactly 32 lowercase hex characters."

$planSha = Get-Sha256 $PlanPath
Assert-True ($planSha -ceq $ExpectedPlanSha256) "release-plan.json does not match the plan hash produced by the plan job."
$plan = Read-JsonFile $PlanPath
Assert-PlanMatchesInputs -Plan $plan
Assert-True ([string]$plan.source_commit -ceq $SourceCommit) "Plan source_commit does not match the request."
Assert-True ([string]$plan.version -ceq $Version) "Plan version does not match the request."
Assert-True ([string]$plan.mode -ceq $Mode) "Plan mode does not match the request."
Assert-True ([string]$plan.release_tag -ceq "v$Version") "Plan release_tag must be exactly v$Version."
Assert-True ([string]$plan.main_dispatch_sha -ceq $dispatchSha) "Plan main_dispatch_sha does not match the dispatch commit."
Assert-True ([string]$plan.workflow_ref -ceq $expectedWorkflowRef) "Plan workflow_ref is not the exact reviewed workflow on main."
Assert-True ([string]$plan.run_id -ceq $runId) "Plan run_id does not match this run."
Assert-True ([string]$plan.run_attempt -ceq $runAttempt) "Plan run_attempt does not match this attempt."
Assert-SourceTree `
    -SourceRoot $env:GITHUB_WORKSPACE `
    -SourceCommit $SourceCommit `
    -Version $Version `
    -Mode $Mode `
    -ExpectedPublicKey ([string]$plan.public_key)

# The unsigned bundle is data only. Its build report is bound by the build job's
# output digest and its files are re-authenticated against the exact checksum
# bytes the offline signer will sign.
$releaseDir = Join-Path $BundleRoot 'release'
$buildReportPath = Join-Path $BundleRoot 'evidence\build-report.json'
Assert-True (Test-Path -LiteralPath $releaseDir -PathType Container) "The unsigned release directory is missing."
$buildReportSha = Get-Sha256 $buildReportPath
Assert-True ($buildReportSha -ceq $ExpectedBuildReportSha256) "build-report.json does not match the build job's authenticated digest."

$buildReport = Read-JsonFile $buildReportPath
Assert-True ([int]$buildReport.schema -eq 1) "Unsupported build report schema."
Assert-True ([string]$buildReport.kind -ceq 'clipper-unsigned-build') "Not a Clipper unsigned build report."
Assert-True ([string]$buildReport.repository -ceq $script:ExpectedRepository) "Build report repository does not match."
Assert-True ([string]$buildReport.source_commit -ceq $SourceCommit) "Build report source_commit does not match the request."
Assert-True ([string]$buildReport.version -ceq $Version) "Build report version does not match the request."
Assert-True ([string]$buildReport.mode -ceq $Mode) "Build report mode does not match the request."
Assert-True ([string]$buildReport.public_key -ceq ([string]$plan.public_key)) "Build report public key does not match the plan."
Assert-True ([string]$buildReport.plan_sha256 -ceq $planSha) "Build report plan_sha256 does not match the exact plan."
Assert-True ($buildReport.signed -eq $false) "The unsigned build report claims a signature."
if ($Mode -ceq 'compact') {
    Assert-True ([string]$buildReport.base_version -ceq $BaseVersion) "Build report base version does not match."
}
else {
    Assert-True ($null -eq $buildReport.base_version) "full-only build report must not carry a base version."
}

$signatureFiles = @(Get-ChildItem -LiteralPath $releaseDir -Recurse -File -Filter '*.sig')
Assert-True ($signatureFiles.Count -eq 0) "The unsigned input already contains a signature: $($signatureFiles[0].FullName)"

$tarballNames = @(Get-PinnedTarballNames $env:GITHUB_WORKSPACE)
$artifactRecords = Assert-ReleaseChecksumSet `
    -ReleaseDir $releaseDir `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -TarballNames $tarballNames

$checksumsName = "SHA256SUMS-$Version.txt"
$checksumsPath = Join-Path $releaseDir $checksumsName
Assert-True (Test-Path -LiteralPath $checksumsPath -PathType Leaf) "The exact signed-input checksum file is missing: $checksumsName"
$checksumsSize = [long](Get-Item -LiteralPath $checksumsPath).Length
Assert-True ($checksumsSize -ge 1 -and $checksumsSize -le 65536) "The signed-input checksum file must be between 1 and 65536 bytes."
$checksumsSha256 = Get-Sha256 $checksumsPath

# The report must describe exactly the bytes the checksum file authenticates.
$reportedChecksums = $buildReport.checksum_files.PSObject.Properties[$checksumsName]
Assert-True ($null -ne $reportedChecksums) "The build report does not list $checksumsName."
Assert-True ([string]$reportedChecksums.Value.sha256 -ceq $checksumsSha256) "The build report checksum digest does not match $checksumsName."
Assert-True ([long]$reportedChecksums.Value.bytes -eq $checksumsSize) "The build report checksum size does not match $checksumsName."
$genericChecksums = $buildReport.checksum_files.PSObject.Properties['SHA256SUMS.txt']
Assert-True ($null -ne $genericChecksums) "The build report does not list SHA256SUMS.txt."
Assert-True ([string]$genericChecksums.Value.sha256 -ceq $checksumsSha256) "SHA256SUMS.txt and $checksumsName are not the exact same bytes."

$reportedArtifacts = @($buildReport.artifacts.PSObject.Properties)
Assert-True ($reportedArtifacts.Count -eq $artifactRecords.Count) "The build report artifact set is not the authenticated checksum set."
foreach ($name in $artifactRecords.Keys) {
    $reported = $buildReport.artifacts.PSObject.Properties[$name]
    Assert-True ($null -ne $reported) "The build report does not list $name."
    Assert-True ([string]$reported.Value.sha256 -ceq [string]$artifactRecords[$name].sha256) "The build report digest for $name does not match the exact artifact."
    Assert-True ([long]$reported.Value.bytes -eq [long]$artifactRecords[$name].bytes) "The build report size for $name does not match the exact artifact."
}

$manifestName = "ClipperManifest-$Version.json"
Assert-True ($artifactRecords.Contains($manifestName)) "The authenticated checksum set does not include $manifestName."

$request = [ordered]@{
    schema                     = 1
    kind                       = 'clipper-sign-request'
    repository                 = $script:ExpectedRepository
    source_commit              = $SourceCommit
    workflow_path              = $workflowPath
    run_id                     = $runIdNumber
    run_attempt                = $runAttemptNumber
    version                    = $Version
    mode                       = $Mode
    release_tag                = "v$Version"
    public_key                 = ([string]$plan.public_key).ToLowerInvariant()
    plan_sha256                = $planSha
    build_report_sha256        = $buildReportSha
    unsigned_artifact_id       = $unsignedArtifactIdNumber
    unsigned_artifact_digest   = $unsignedArtifactDigest
    checksums_name             = $checksumsName
    checksums_size             = $checksumsSize
    checksums_sha256           = $checksumsSha256
}

$expectedKeys = @(
    'schema',
    'kind',
    'repository',
    'source_commit',
    'workflow_path',
    'run_id',
    'run_attempt',
    'version',
    'mode',
    'release_tag',
    'public_key',
    'plan_sha256',
    'build_report_sha256',
    'unsigned_artifact_id',
    'unsigned_artifact_digest',
    'checksums_name',
    'checksums_size',
    'checksums_sha256'
)

if (Test-Path -LiteralPath $OutDir) {
    $existing = @(Get-ChildItem -LiteralPath $OutDir -Force)
    Assert-True ($existing.Count -eq 0) "The request output directory is not empty: $OutDir"
}
New-Item -ItemType Directory -Force $OutDir | Out-Null

$requestPath = Join-Path $OutDir 'request.json'
Write-JsonFile $requestPath $request

$written = Read-JsonFile $requestPath
$writtenKeys = @($written.PSObject.Properties | ForEach-Object { $_.Name })
$writtenKeysSorted = ($writtenKeys | Sort-Object) -join "`n"
$expectedKeysSorted = ($expectedKeys | Sort-Object) -join "`n"
Assert-True ($writtenKeysSorted -ceq $expectedKeysSorted) "request.json does not have the exact flat clipper-sign-request schema."
Assert-True (@($writtenKeys | Where-Object { $_ -ceq 'request_id' }).Count -eq 0) "request.json must not embed its own external request ID."
Assert-True ([int]$written.schema -eq 1) "request.json schema must be 1."
Assert-True ([string]$written.kind -ceq 'clipper-sign-request') "request.json kind must be clipper-sign-request."
Assert-True ([long]$written.run_id -eq $runIdNumber) "request.json does not carry the exact run ID."
Assert-True ([long]$written.run_attempt -eq 1) "request.json must carry run attempt 1."
Assert-True ([long]$written.unsigned_artifact_id -eq $unsignedArtifactIdNumber) "request.json does not carry the exact unsigned artifact ID."
Assert-True ([string]$written.unsigned_artifact_digest -ceq $unsignedArtifactDigest) "request.json does not carry the exact unsigned artifact digest."

# Copy the exact signed-input bytes, then re-hash the copy so a partial or
# rewritten copy can never be uploaded.
$copiedChecksums = Join-Path $OutDir $checksumsName
Copy-Item -LiteralPath $checksumsPath -Destination $copiedChecksums -Force
Assert-True ((Get-Sha256 $copiedChecksums) -ceq $checksumsSha256) "The copied checksum bytes do not match the authenticated input."
Assert-True ([long](Get-Item -LiteralPath $copiedChecksums).Length -eq $checksumsSize) "The copied checksum size does not match the authenticated input."

# The external request ID is the SHA-256 of the exact request.json bytes.
$requestId = Get-Sha256 $requestPath
Add-Content -Path $env:GITHUB_OUTPUT -Value "request_id=$requestId"

Write-Host "Signing request for Clipper $Version ($Mode) from $SourceCommit"
Write-Host "Request ID: $requestId"
Write-Host "Unsigned artifact: $unsignedArtifactId ($unsignedArtifactDigest)"
Write-Host "Signed input: $checksumsName ($checksumsSize bytes, sha256 $checksumsSha256)"
Write-Host "No key was read, no signature was created, and no artifact was executed."
exit 0
