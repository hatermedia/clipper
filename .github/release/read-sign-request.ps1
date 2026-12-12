# Read and authenticate the inputs of an offline signing response.
#
# This validator is data-only. It never signs, never reads a private key, never
# contacts the network, and never executes a file from an uploaded artifact. It
# consumes metadata already fetched by the read-only response workflow and
# verifies:
#
#   -Stage request
#     * the original build run is the first completed, successful
#       workflow_dispatch of release-future.yml from main at exactly the
#       dispatch commit;
#     * it was dispatched by the trusted single maintainer (the exact actor and
#       triggering actor) and its display title is exactly
#       Clipper release request <32 lowercase hex>;
#     * its protected `sign-request` job succeeded;
#     * the small request artifact is named
#       clipper-sign-request-<run_id>-1, is unexpired, has an exact id/API
#       digest, and contains only request.json, the expected checksum file and
#       one attestation bundle;
#     * request.json raw bytes match the out-of-band request SHA-256 and the
#       flat schema is exact;
#     * the request names the exact per-run unsigned artifact id and digest.
#
#   -Stage unsigned
#     * the downloaded unsigned artifact is the request's exact artifact;
#     * the plan, build report and both checksum files match the request
#       digests, the artifact set is exact, no signature is present, and the
#       trusted checkout is the exact clean source commit.
#
#   -Stage attestation
#     * the gh attestation verification output describes exactly one
#       attestation for request.json;
#     * its signing certificate carries the Fulcio Deployment Environment
#       extension (OID 1.3.6.1.4.1.57264.1.23) with the exact value
#       clipper-release-sign-request. This is the truthful environment binding:
#       the GitHub jobs API has no environment field.
#
#   -Stage deployment
#     * exactly one clipper-release-sign-request deployment exists at the exact
#       original build SHA and on main (canonical main or the exact
#       refs/heads/main form);
#     * its successful deployment status carries the exact original run/job URL
#       for the sign-request job. This is the approval provenance; the jobs API
#       has no environment field.
#
#   -Stage environment
#     * the exact protected environment exists under the single-maintainer
#       policy: no required reviewers, no admin bypass, and a custom main-only
#       deployment branch policy. The live API exposes that restriction as an
#       implicit `branch_policy` structural protection rule (verified here and
#       via the separate branch-policies endpoint); an optional zero wait timer
#       is tolerated. Required reviewers and every other rule type are refused.
#
# The output is a trusted verification record plus the plan-derived INPUT_*
# values. The workflow exports those INPUT_* values only after the request has
# also passed GitHub attestation verification and the deployment/environment
# checks.
#
# Exact main freeze: this phase deliberately requires the response dispatch
# commit to equal the original build run's head commit. Main must not advance
# between the request and the response. Relaxing that freeze is a separate
# design change, not a local validator change.
#
# Real sign-request runtime proof remains pending: these checks verify the
# recorded deployment, success status, certificate environment claim and rules,
# not a fresh live protected-environment approval run.


param(
    [Parameter(Mandatory = $true)][ValidateSet('request', 'unsigned', 'attestation', 'environment', 'deployment', 'deployment-status')][string]$Stage,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string]$BuildRunId = '',
    [string]$RequestSha256 = '',
    [string]$SourceCommit = '',
    [string]$ExpectedPublicKey = '',
    [string]$ExpectedMaintainer = '',
    [string]$RequestRoot = '',
    [string]$RunJsonPath = '',
    [string]$JobsJsonPath = '',
    [string]$ArtifactsJsonPath = '',
    [string]$WorkflowJsonPath = '',
    [string]$RequestVerificationPath = '',
    [string]$UnsignedRoot = '',
    [string]$SourceRoot = '',
    [string]$AttestationJsonPath = '',
    [string]$EnvironmentJsonPath = '',
    [string]$BranchPoliciesJsonPath = '',
    [string]$DeploymentsJsonPath = '',
    [string]$DeploymentStatusesJsonPath = '',
    [string]$DeploymentSelectionPath = '',
    [string]$ExpectedRunId = '',
    [string]$ExpectedJobId = '',
    [string]$ExpectedSourceCommit = '',
    [string]$ExpectedEnvironment = 'clipper-release-sign-request'
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

$repo = $script:ExpectedRepository
New-Item -ItemType Directory -Force $OutDir | Out-Null

function Assert-ExactFields {
    param($Object, [string[]]$Names, [string]$Label)
    Assert-True ($null -ne $Object) "$Label is not a JSON object."
    $actual = @($Object.PSObject.Properties.Name)
    $missing = @($Names | Where-Object { $actual -notcontains $_ })
    $extra = @($actual | Where-Object { $Names -notcontains $_ })
    Assert-True ($missing.Count -eq 0) "$Label is missing required fields: $($missing -join ', ')"
    Assert-True ($extra.Count -eq 0) "$Label has unexpected fields: $($extra -join ', ')"
}

function Get-DerUtf8String {
    param([byte[]]$Raw)
    Assert-True ($null -ne $Raw -and $Raw.Length -ge 2) "The certificate extension is not a DER value."
    Assert-True ($Raw[0] -eq 0x0C) "The certificate extension is not a DER UTF8String."
    $offset = 1
    $length = [int]$Raw[$offset]
    $offset++
    if (($length -band 0x80) -ne 0) {
        $count = $length -band 0x7F
        Assert-True ($count -ge 1 -and $count -le 4) "The certificate extension has an unsupported DER length."
        $length = 0
        for ($i = 0; $i -lt $count; $i++) {
            $length = ($length -shl 8) -bor [int]$Raw[$offset]
            $offset++
        }
    }
    Assert-True ($offset + $length -eq $Raw.Length) "The certificate extension DER length is not exact."
    return [System.Text.Encoding]::UTF8.GetString($Raw, $offset, $length)
}

function Get-CertificateEnvironment {
    param([string]$Base64Der)
    $bytes = $null
    try {
        $bytes = [Convert]::FromBase64String($Base64Der)
    }
    catch {
        Fail "The attestation certificate rawBytes is not valid base64."
    }
    $temp = Join-Path ([System.IO.Path]::GetTempPath()) ("clipper-attestation-" + [guid]::NewGuid().ToString('N') + '.der')
    try {
        [System.IO.File]::WriteAllBytes($temp, $bytes)
        $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($temp)
        try {
            $extension = @($cert.Extensions | Where-Object { $_.Oid.Value -ceq '1.3.6.1.4.1.57264.1.23' })
            Assert-True ($extension.Count -eq 1) "The attestation certificate has no single Fulcio Deployment Environment extension."
            $environment = Get-DerUtf8String -Raw $extension[0].RawData
            return [ordered]@{
                environment        = $environment
                certificate_sha256 = Get-Sha256 $temp
            }
        }
        finally {
            $cert.Dispose()
        }
    }
    finally {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
}

function Test-ExactRunPath {
    param([string]$Value, [string]$WorkflowPath)
    # The live GitHub Actions run API emits the canonical bare workflow path.
    # Some documented/alternate shapes append the exact main ref. Accept only
    # those two forms; never a different branch, tag or arbitrary suffix.
    return ($Value -ceq $WorkflowPath -or $Value -ceq "$WorkflowPath@refs/heads/main")
}

function Test-DeploymentRef {
    param([string]$Ref)
    return ($Ref -ceq 'main' -or $Ref -ceq 'refs/heads/main')
}

function Get-DeploymentStatusUrlMatch {
    param($Status, [string]$Repository, [string]$RunId, [string]$JobId)
    $runUrl = "https://github.com/$Repository/actions/runs/$RunId"
    $jobUrl = "$runUrl/job/$JobId"
    foreach ($field in @('log_url', 'target_url')) {
        $value = [string]$Status.$field
        if ($value -ceq $jobUrl) {
            return [ordered]@{ field = $field; url = $value; kind = 'job' }
        }
        if ($value -ceq $runUrl) {
            return [ordered]@{ field = $field; url = $value; kind = 'run' }
        }
    }
    return $null
}
function Get-ExactArtifact {
    param($Artifacts, [string]$Name, [string]$Label)
    $found = @($Artifacts.artifacts | Where-Object { [string]$_.name -ceq $Name })
    Assert-True ($found.Count -eq 1) "Expected exactly one $Label artifact named '$Name'; found $($found.Count)."
    return $found[0]
}

function Assert-ArtifactMetadata {
    param($Artifact, [string]$BuildRunId, [string]$SourceCommit, [int64]$MaxBytes, [string]$Label)
    Assert-True ($null -ne $Artifact) "$Label artifact metadata is missing."
    Assert-True ($Artifact.expired -eq $false) "$Label artifact is expired."
    Assert-True ([string]$Artifact.id -cmatch '^[1-9][0-9]*$') "$Label artifact id is not numeric."
    Assert-True ([string]$Artifact.digest -cmatch '^sha256:[0-9a-f]{64}$') "$Label artifact API digest is not one lowercase sha256 digest."
    $size = [int64]$Artifact.size_in_bytes
    Assert-True ($size -gt 0 -and $size -le $MaxBytes) "$Label artifact size $size is outside the accepted bound."
    Assert-True ($null -ne $Artifact.workflow_run) "$Label artifact has no workflow_run provenance."
    Assert-True ([string]$Artifact.workflow_run.id -ceq $BuildRunId) "$Label artifact does not belong to build run $BuildRunId."
    Assert-True ([string]$Artifact.workflow_run.head_sha -ceq $SourceCommit) "$Label artifact was not produced at the exact source commit."
}

if ($Stage -ceq 'request') {
    foreach ($required in @('BuildRunId', 'RequestSha256', 'SourceCommit', 'ExpectedPublicKey', 'ExpectedMaintainer', 'RequestRoot', 'RunJsonPath', 'JobsJsonPath', 'ArtifactsJsonPath', 'WorkflowJsonPath')) {
        Assert-True ([bool](Get-Variable -Name $required -ValueOnly)) "-$required is required for -Stage request."
    }
    Assert-ReleaseContext -ForbidSigningKey
    Assert-True ($BuildRunId -cmatch '^[1-9][0-9]*$') "BuildRunId must be a positive numeric run id."
    Assert-Hex64 $RequestSha256 'RequestSha256'
    Assert-FullCommit $SourceCommit 'SourceCommit'
    Assert-True ($SourceCommit -ceq (Get-EnvValue 'GITHUB_SHA')) "SourceCommit must equal the trusted dispatch commit GITHUB_SHA."
    Assert-Hex64 $ExpectedPublicKey 'ExpectedPublicKey'
    $ExpectedPublicKey = $ExpectedPublicKey.ToLowerInvariant()
    Assert-True ($ExpectedMaintainer -match '^[A-Za-z0-9-]{1,39}$') "ExpectedMaintainer is not a GitHub login."

    Assert-True (Test-Path -LiteralPath $RequestRoot -PathType Container) "RequestRoot is not a directory: $RequestRoot"
    foreach ($path in @($RunJsonPath, $JobsJsonPath, $ArtifactsJsonPath, $WorkflowJsonPath)) {
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "API metadata file is missing: $path"
    }

    $run = Read-JsonFile $RunJsonPath
    $workflow = Read-JsonFile $WorkflowJsonPath
    $jobs = Read-JsonFile $JobsJsonPath
    $artifacts = Read-JsonFile $ArtifactsJsonPath

    Assert-True ([string]$run.id -ceq $BuildRunId) "Original run id does not match build_run_id $BuildRunId."
    # `run.name` is the workflow name only when `run-name:` is unset. This
    # workflow sets a nonce title, so the live API reports that same title in
    # both `run.name` and `run.display_title`. The authoritative workflow
    # identity is the registry entry resolved by the canonical filename
    # endpoint: exact numeric `id` plus exact `name` and `path`.
    # The live GET actions/runs/<id> response uses the canonical path without a
    # ref suffix. Older or alternate API shapes may append the exact main ref.
    # Either form is accepted only because head_branch, head_sha, workflow_id and
    # the event below are independently pinned.
    Assert-True (Test-ExactRunPath ([string]$run.path) '.github/workflows/release-future.yml') "Original run workflow path is not the canonical release-future.yml or its exact main ref suffix."
    Assert-True ([string]$run.event -ceq 'workflow_dispatch') "Original run is not a manual dispatch."
    Assert-True ([string]$run.status -ceq 'completed') "Original run is not completed."
    Assert-True ([string]$run.conclusion -ceq 'success') "Original run did not succeed."
    Assert-True ([string]$run.run_attempt -ceq '1') "Original run is not the first attempt."
    Assert-True (-not [string]$run.previous_attempt_url) "Original run has a previous attempt URL; only the first attempt is trusted."
    Assert-True ([string]$run.head_branch -ceq 'main') "Original run was not dispatched from main."
    Assert-True ([string]$run.head_sha -ceq $SourceCommit) "Original run head SHA does not equal the response dispatch SHA."

    # Single-maintainer authorization: only the trusted maintainer may have
    # dispatched the original request, and its title must carry the exact
    # Clipper release request <32 lowercase hex> dispatch nonce shape. The
    # broker separately proves the actual local nonce against its own record;
    # this read-only stage can only correlate the documented title shape.
    $actor = [string]$run.actor.login
    $triggeringActor = [string]$run.triggering_actor.login
    Assert-True ([bool]$actor) "Original run has no actor login."
    Assert-True ([bool]$triggeringActor) "Original run has no triggering actor login."
    Assert-True ($actor -ieq $ExpectedMaintainer) "Original run actor '$actor' is not the trusted maintainer '$ExpectedMaintainer'."
    Assert-True ($triggeringActor -ieq $ExpectedMaintainer) "Original run triggering actor '$triggeringActor' is not the trusted maintainer '$ExpectedMaintainer'."
    $displayTitle = [string]$run.display_title
    Assert-True ($displayTitle -cmatch '^Clipper release request [0-9a-f]{32}\z') "Original run display title is not exactly 'Clipper release request <32 lowercase hex>'."

    Assert-True ([string]$workflow.name -ceq 'release-future') "The release-future workflow metadata has an unexpected name."
    Assert-True ([string]$workflow.path -ceq '.github/workflows/release-future.yml') "The release-future workflow metadata has an unexpected path."
    Assert-True ([string]$workflow.id -cmatch '^[1-9][0-9]*$') "The release-future workflow registry id is not positive numeric."
    Assert-True ([string]$run.workflow_id -ceq [string]$workflow.id) "Original run does not belong to the release-future workflow id."

    Assert-True ([int]$jobs.total_count -le 100) "The original run has more jobs than this validator can enumerate."
    Assert-True (@($jobs.jobs).Count -eq [int]$jobs.total_count) "The original run job list is truncated."
    $signJobs = @($jobs.jobs | Where-Object { [string]$_.name -ceq 'sign-request' })
    Assert-True ($signJobs.Count -eq 1) "Expected exactly one protected sign-request job; found $($signJobs.Count)."
    $signJob = $signJobs[0]
    Assert-True ([string]$signJob.id -cmatch '^[1-9][0-9]*$') "The protected sign-request job id is not numeric."
    Assert-True ([string]$signJob.status -ceq 'completed') "The protected sign-request job is not completed."
    Assert-True ([string]$signJob.conclusion -ceq 'success') "The protected sign-request job did not succeed."
    if ($null -ne $signJob.PSObject.Properties['run_id']) {
        Assert-True ([string]$signJob.run_id -ceq $BuildRunId) "The sign-request job belongs to a different run."
    }
    if ($null -ne $signJob.PSObject.Properties['run_attempt']) {
        Assert-True ([string]$signJob.run_attempt -ceq '1') "The sign-request job is not from the first attempt."
    }

    $requestName = "clipper-sign-request-$BuildRunId-1"
    $requestArtifact = Get-ExactArtifact $artifacts $requestName 'request'
    Assert-ArtifactMetadata -Artifact $requestArtifact -BuildRunId $BuildRunId -SourceCommit $SourceCommit -MaxBytes 33554432 -Label 'Request'

    $requestPath = Join-Path $RequestRoot 'request.json'
    Assert-True (Test-Path -LiteralPath $requestPath -PathType Leaf) "request.json is missing from the request artifact."
    $requestFile = Get-Item -LiteralPath $requestPath
    Assert-True ($requestFile.Length -gt 0 -and $requestFile.Length -le 65536) "request.json size is outside the accepted bound."
    Assert-True ((Get-Sha256 $requestPath) -ceq $RequestSha256) "request.json raw bytes do not match request_sha256."

    $request = Read-JsonFile $requestPath
    Assert-ExactFields $request @(
        'schema', 'kind', 'repository', 'source_commit', 'workflow_path',
        'run_id', 'run_attempt', 'version', 'mode', 'release_tag',
        'public_key', 'plan_sha256', 'build_report_sha256',
        'unsigned_artifact_id', 'unsigned_artifact_digest',
        'checksums_name', 'checksums_size', 'checksums_sha256'
    ) 'request.json'
    Assert-True ([int]$request.schema -eq 1) "Unsupported request schema."
    Assert-True ([string]$request.kind -ceq 'clipper-sign-request') "Not a Clipper signing request."
    Assert-True ([string]$request.repository -ceq $repo) "Request repository does not match."
    Assert-True ([string]$request.source_commit -ceq $SourceCommit) "Request source_commit does not match the dispatch commit."
    Assert-True ([string]$request.workflow_path -cmatch '^(?:hatermedia/clipper/)?\.github/workflows/release-future\.yml(?:@refs/heads/main)?\z') "Request workflow_path is not the exact main release-future workflow."
    Assert-True ([string]$request.run_id -ceq $BuildRunId) "Request run_id does not match build_run_id."
    Assert-True ([string]$request.run_attempt -ceq '1') "Request run_attempt is not 1."
    $version = [string]$request.version
    $mode = [string]$request.mode
    Assert-True ($version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Request version is not MAJOR.MINOR.PATCH."
    Assert-True ($mode -cin @('full-only', 'compact')) "Request mode is not full-only or compact."
    Assert-True ([string]$request.release_tag -ceq "v$version") "Request release_tag is not v<version>."
    Assert-True ([string]$request.public_key -ceq $ExpectedPublicKey) "Request public_key does not match the pinned release key."
    Assert-Hex64 ([string]$request.plan_sha256) 'request.plan_sha256'
    Assert-Hex64 ([string]$request.build_report_sha256) 'request.build_report_sha256'
    Assert-True ([string]$request.unsigned_artifact_id -cmatch '^[1-9][0-9]*$') "Request unsigned_artifact_id is not numeric."
    Assert-Hex64 ([string]$request.unsigned_artifact_digest) 'request.unsigned_artifact_digest'
    Assert-True ([string]$request.checksums_name -ceq "SHA256SUMS-$version.txt") "Request checksums_name is not the exact versioned checksum file."
    $checksumsSize = [int64]$request.checksums_size
    Assert-True ($checksumsSize -gt 0 -and $checksumsSize -le 8388608) "Request checksums_size is outside the accepted bound."
    Assert-Hex64 ([string]$request.checksums_sha256) 'request.checksums_sha256'

    $checksumsPath = Join-Path $RequestRoot ([string]$request.checksums_name)
    Assert-True (Test-Path -LiteralPath $checksumsPath -PathType Leaf) "The request checksum member is missing: $($request.checksums_name)"
    $checksumsFile = Get-Item -LiteralPath $checksumsPath
    Assert-True ($checksumsFile.Length -eq $checksumsSize) "The request checksum member size does not match checksums_size."
    Assert-True ((Get-Sha256 $checksumsPath) -ceq [string]$request.checksums_sha256) "The request checksum member does not match checksums_sha256."

    $requestEntries = @(Get-ChildItem -LiteralPath $RequestRoot -Force)
    Assert-True (@($requestEntries | Where-Object { $_.PSIsContainer }).Count -eq 0) "The request artifact must contain files only, not directories."
    $bundleCandidates = @($requestEntries | Where-Object {
        (-not $_.PSIsContainer) -and $_.Name -ceq 'request.attestation.jsonl'
    })
    Assert-True ($bundleCandidates.Count -eq 1) "The request artifact must contain exactly one attestation bundle named request.attestation.jsonl."
    $bundle = $bundleCandidates[0]
    $allowedNames = @('request.json', [string]$request.checksums_name, $bundle.Name)
    $actualNames = @($requestEntries | ForEach-Object { $_.Name })
    $extraNames = @($actualNames | Where-Object { $allowedNames -notcontains $_ })
    $missingNames = @($allowedNames | Where-Object { $actualNames -notcontains $_ })
    Assert-True ($extraNames.Count -eq 0) "The request artifact contains unexpected members: $($extraNames -join ', ')"
    Assert-True ($missingNames.Count -eq 0) "The request artifact is missing members: $($missingNames -join ', ')"
    Assert-True ($bundle.Length -gt 0 -and $bundle.Length -le 16777216) "The attestation bundle size is outside the accepted bound."
    $requestTotal = ($requestEntries | Measure-Object -Property Length -Sum).Sum
    Assert-True ($requestTotal -le 33554432) "The request artifact members exceed the accepted total size."

    $unsignedName = "clipper-$version-$mode-unsigned"
    $unsignedArtifact = Get-ExactArtifact $artifacts $unsignedName 'unsigned'
    Assert-ArtifactMetadata -Artifact $unsignedArtifact -BuildRunId $BuildRunId -SourceCommit $SourceCommit -MaxBytes 4294967296 -Label 'Unsigned'
    Assert-True ([string]$unsignedArtifact.id -ceq [string]$request.unsigned_artifact_id) "The per-run unsigned artifact id does not match the request."
    Assert-True ([string]$unsignedArtifact.digest -ceq "sha256:$([string]$request.unsigned_artifact_digest)") "The per-run unsigned artifact API digest does not match the request."

    $verification = [ordered]@{
        schema                    = 1
        kind                      = 'clipper-sign-request-verification'
        repository                = $repo
        build_run_id              = $BuildRunId
        build_run_attempt         = 1
        build_workflow_id         = [string]$workflow.id
        build_workflow_path       = [string]$workflow.path
        build_head_sha            = $SourceCommit
        build_actor               = $actor
        build_triggering_actor    = $triggeringActor
        build_display_title       = $displayTitle
        original_run_verified     = $true
        sign_request_job_verified = $true
        sign_request_job_id       = [string]$signJob.id
        request_artifact_verified = $true
        unsigned_artifact_metadata_verified = $true
        request_artifact_name     = [string]$requestArtifact.name
        request_artifact_id       = [string]$requestArtifact.id
        request_artifact_digest   = [string]$requestArtifact.digest
        request_artifact_size     = [int64]$requestArtifact.size_in_bytes
        request_sha256            = $RequestSha256
        request_bundle_name       = $bundle.Name
        request_bundle_sha256     = Get-Sha256 $bundle.FullName
        unsigned_artifact_name    = $unsignedName
        unsigned_artifact_id      = [string]$request.unsigned_artifact_id
        unsigned_artifact_digest  = [string]$request.unsigned_artifact_digest
        source_commit             = $SourceCommit
        version                   = $version
        mode                      = $mode
        release_tag               = "v$version"
        public_key                = $ExpectedPublicKey
        plan_sha256               = [string]$request.plan_sha256
        build_report_sha256       = [string]$request.build_report_sha256
        checksums_name            = [string]$request.checksums_name
        checksums_size            = [int64]$request.checksums_size
        checksums_sha256          = [string]$request.checksums_sha256
        verified_at_utc           = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-JsonFile (Join-Path $OutDir 'request-verification.json') $verification
    Write-Host "Accepted request $requestName (id $($requestArtifact.id)) for Clipper $version ($mode)."
    exit 0
}

if ($Stage -ceq 'unsigned') {
    foreach ($required in @('RequestVerificationPath', 'UnsignedRoot', 'SourceRoot')) {
        Assert-True ([bool](Get-Variable -Name $required -ValueOnly)) "-$required is required for -Stage unsigned."
    }
    Assert-ReleaseContext -ForbidSigningKey
    $verification = Read-JsonFile $RequestVerificationPath
    Assert-True ([int]$verification.schema -eq 1) "Unsupported request verification schema."
    Assert-True ([string]$verification.kind -ceq 'clipper-sign-request-verification') "Not a Clipper request verification record."
    Assert-True ([string]$verification.repository -ceq $repo) "Request verification repository does not match."
    $buildRunId = [string]$verification.build_run_id
    $sourceCommit = [string]$verification.source_commit
    $version = [string]$verification.version
    $mode = [string]$verification.mode
    $expectedPublicKey = [string]$verification.public_key
    Assert-True ($buildRunId -cmatch '^[1-9][0-9]*$') "Request verification build_run_id is not numeric."
    Assert-FullCommit $sourceCommit 'verification.source_commit'
    Assert-True ($sourceCommit -ceq (Get-EnvValue 'GITHUB_SHA')) "The unsigned build source commit does not equal the response dispatch SHA."
    Assert-True ($version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Request verification version is not MAJOR.MINOR.PATCH."
    Assert-True ($mode -cin @('full-only', 'compact')) "Request verification mode is not full-only or compact."
    Assert-Hex64 $expectedPublicKey 'verification.public_key'
    Assert-True ($expectedPublicKey -ceq (Get-EnvValue 'EXPECTED_PUBLIC_KEY').ToLowerInvariant()) "Request verification public key is not the pinned release key."

    if ($RequestRoot) {
        $requestPath = Join-Path $RequestRoot 'request.json'
        Assert-True ((Get-Sha256 $requestPath) -ceq [string]$verification.request_sha256) "request.json no longer matches the verified request SHA."
        $checksumsPath = Join-Path $RequestRoot ([string]$verification.checksums_name)
        Assert-True ((Get-Sha256 $checksumsPath) -ceq [string]$verification.checksums_sha256) "The request checksum member no longer matches the verified SHA."
        Assert-True ((Get-Item -LiteralPath $checksumsPath).Length -eq [int64]$verification.checksums_size) "The request checksum member no longer matches the verified size."
    }

    Assert-True (Test-Path -LiteralPath $UnsignedRoot -PathType Container) "UnsignedRoot is not a directory: $UnsignedRoot"
    $topEntries = @(Get-ChildItem -LiteralPath $UnsignedRoot -Force)
    $topNames = @($topEntries | ForEach-Object { $_.Name } | Sort-Object)
    Assert-True ($topEntries.Count -eq 2) "The unsigned artifact must contain exactly release/ and evidence/."
    Assert-True (($topNames -join "`n") -ceq "evidence`nrelease") "The unsigned artifact top level is not exactly release/ and evidence/."
    Assert-True (@($topEntries | Where-Object { -not $_.PSIsContainer }).Count -eq 0) "The unsigned artifact top level must contain directories only."
    $releaseDir = Join-Path $UnsignedRoot 'release'
    $evidenceDir = Join-Path $UnsignedRoot 'evidence'
    Assert-True (Test-Path -LiteralPath $releaseDir -PathType Container) "The unsigned release directory is missing."
    Assert-True (Test-Path -LiteralPath $evidenceDir -PathType Container) "The unsigned evidence directory is missing."

    $planPath = Join-Path $evidenceDir 'release-plan.json'
    Assert-True ((Get-Sha256 $planPath) -ceq [string]$verification.plan_sha256) "release-plan.json does not match the request plan digest."
    Assert-True ((Get-Item -LiteralPath $planPath).Length -le 1048576) "release-plan.json is larger than the accepted bound."
    $plan = Read-JsonFile $planPath
    Assert-ExactFields $plan @(
        'schema', 'kind', 'repository', 'source_commit', 'version',
        'release_tag', 'mode', 'base', 'public_key', 'release_notes',
        'main_dispatch_sha', 'workflow_ref', 'run_id', 'run_attempt',
        'planned_at_utc'
    ) 'release-plan.json'
    Assert-True ([int]$plan.schema -eq 1) "Unsupported release plan schema."
    Assert-True ([string]$plan.kind -ceq 'clipper-release-plan') "Not a Clipper release plan."
    Assert-True ([string]$plan.repository -ceq $repo) "Plan repository does not match."
    Assert-True ([string]$plan.source_commit -ceq $sourceCommit) "Plan source_commit does not match the request."
    Assert-True ([string]$plan.version -ceq $version) "Plan version does not match the request."
    Assert-True ([string]$plan.mode -ceq $mode) "Plan mode does not match the request."
    Assert-True ([string]$plan.release_tag -ceq "v$version") "Plan release_tag does not match."
    Assert-True ([string]$plan.public_key -ceq $expectedPublicKey) "Plan public key does not match the pinned key."
    Assert-True ([string]$plan.main_dispatch_sha -ceq $sourceCommit) "Plan main_dispatch_sha does not equal the request source commit."
    Assert-True ([string]$plan.workflow_ref -ceq 'hatermedia/clipper/.github/workflows/release-future.yml@refs/heads/main') "Plan workflow_ref is not the exact main release-future workflow."
    Assert-True ([string]$plan.run_id -ceq $buildRunId) "Plan run_id does not match the request build run id."
    Assert-True ([string]$plan.run_attempt -ceq '1') "Plan run_attempt is not 1."

    $baseVersion = ''
    if ($mode -ceq 'compact') {
        Assert-True ($null -ne $plan.base) "The compact plan is missing its base pins."
        $baseVersion = [string]$plan.base.version
        Assert-True ($baseVersion -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "The compact base version is not MAJOR.MINOR.PATCH."
        Assert-True ([version]$baseVersion -lt [version]$version) "The compact base version must be older than the target version."
        Assert-True ([string]$plan.base.release_tag -ceq "v$baseVersion") "The compact base release_tag does not match the base version."
        foreach ($pin in @('manifest_sha256', 'checksums_sha256', 'signature_sha256', 'portable_sha256')) {
            Assert-Hex64 ([string]$plan.base.$pin) "plan.base.$pin"
        }
    }
    else {
        Assert-True ($null -eq $plan.base) "A full-only plan must not carry base pins."
    }

    $notesPath = Join-Path $SourceRoot ([string]$plan.release_notes)
    Assert-True (Test-Path -LiteralPath $notesPath -PathType Leaf) "The release notes in the plan are missing from the source tree."
    $buildReportPath = Join-Path $evidenceDir 'build-report.json'
    Assert-True ((Get-Sha256 $buildReportPath) -ceq [string]$verification.build_report_sha256) "build-report.json does not match the request build report digest."
    Assert-True ((Get-Item -LiteralPath $buildReportPath).Length -le 1048576) "build-report.json is larger than the accepted bound."
    $buildReport = Read-JsonFile $buildReportPath
    Assert-ExactFields $buildReport @(
        'schema', 'kind', 'repository', 'source_commit', 'version', 'mode',
        'base_version', 'public_key', 'plan_sha256', 'signed', 'artifacts',
        'checksum_files', 'build_info', 'launcher', 'compact_stage',
        'built_at_utc'
    ) 'build-report.json'
    Assert-True ([int]$buildReport.schema -eq 1) "Unsupported build report schema."
    Assert-True ([string]$buildReport.kind -ceq 'clipper-unsigned-build') "Not an unsigned build report."
    Assert-True ($buildReport.signed -eq $false) "The build report claims to be signed."
    Assert-True ([string]$buildReport.source_commit -ceq $sourceCommit) "Build report source commit does not match."
    Assert-True ([string]$buildReport.version -ceq $version) "Build report version does not match."
    Assert-True ([string]$buildReport.mode -ceq $mode) "Build report mode does not match."
    Assert-True ([string]$buildReport.public_key -ceq $expectedPublicKey) "Build report public key does not match."
    Assert-True ([string]$buildReport.plan_sha256 -ceq [string]$verification.plan_sha256) "Build report plan digest does not match."
    if ($mode -ceq 'compact') {
        Assert-True ([string]$buildReport.base_version -ceq $baseVersion) "Build report base version does not match the plan."
        Assert-True ($null -ne $buildReport.compact_stage) "Build report has no compact staging record."
        Assert-True ($buildReport.compact_stage.base_authenticated -eq $true) "The compact base was not authenticated."
        Assert-True ($buildReport.compact_stage.target_authenticated -eq $false) "The compact target must still be unsigned."
        Assert-True ($buildReport.compact_stage.releasable -eq $false) "An unsigned compact target must be non-releasable."
        Assert-True ([int]$buildReport.compact_stage.setup_interlock_protocol -eq 1) "The compact stage does not advertise Setup interlock protocol 1."
    }
    else {
        Assert-True ($null -eq $buildReport.base_version) "A full-only build report must not carry a base version."
        Assert-True ($null -eq $buildReport.compact_stage) "A full-only build report must not carry compact staging."
    }

    $versionedSums = Join-Path $releaseDir "SHA256SUMS-$version.txt"
    $genericSums = Join-Path $releaseDir 'SHA256SUMS.txt'
    Assert-True ((Get-Sha256 $versionedSums) -ceq [string]$verification.checksums_sha256) "The unsigned versioned checksum file does not match the request checksum SHA."
    Assert-True ((Get-Sha256 $genericSums) -ceq [string]$verification.checksums_sha256) "The generic and versioned checksum files are not identical."
    Assert-True ((Get-Item -LiteralPath $versionedSums).Length -eq [int64]$verification.checksums_size) "The unsigned checksum file size does not match the request checksum size."

    foreach ($name in @("SHA256SUMS-$version.txt", 'SHA256SUMS.txt')) {
        $record = $buildReport.checksum_files.PSObject.Properties[$name]
        Assert-True ($null -ne $record) "Build report has no checksum record for $name."
        Assert-True ([string]$record.Value.sha256 -ceq [string]$verification.checksums_sha256) "Build report checksum digest for $name does not match."
        Assert-True ([int64]$record.Value.bytes -eq [int64]$verification.checksums_size) "Build report checksum size for $name does not match."
    }

    $tarballNames = @(Get-PinnedTarballNames $SourceRoot)
    $artifactRecords = Assert-ReleaseChecksumSet `
        -ReleaseDir $releaseDir `
        -Version $version `
        -Mode $mode `
        -BaseVersion $baseVersion `
        -TarballNames $tarballNames

    $expectedNames = @(
        Get-ExpectedArtifactNames -Version $version -Mode $mode -BaseVersion $baseVersion -TarballNames $tarballNames
    )
    $rootAllowed = @($expectedNames | Where-Object { $tarballNames -notcontains $_ }) + @("SHA256SUMS-$version.txt", 'SHA256SUMS.txt')
    $rootActual = @(Get-ChildItem -LiteralPath $releaseDir -File | ForEach-Object { $_.Name })
    $rootExtra = @($rootActual | Where-Object { $rootAllowed -notcontains $_ })
    $rootMissing = @($rootAllowed | Where-Object { $rootActual -notcontains $_ })
    Assert-True ($rootExtra.Count -eq 0) "The unsigned release directory contains unexpected files: $($rootExtra -join ', ')"
    Assert-True ($rootMissing.Count -eq 0) "The unsigned release directory is missing files: $($rootMissing -join ', ')"
    $sourceActual = @(Get-ChildItem -LiteralPath (Join-Path $releaseDir 'ffmpeg-source') -File | ForEach-Object { $_.Name })
    $sourceExtra = @($sourceActual | Where-Object { $tarballNames -notcontains $_ })
    Assert-True ($sourceExtra.Count -eq 0) "The ffmpeg-source directory contains unexpected files: $($sourceExtra -join ', ')"
    Assert-True ($sourceActual.Count -eq $tarballNames.Count) "The ffmpeg-source directory is missing pinned tarballs."
    Assert-True (@(Get-ChildItem -LiteralPath $UnsignedRoot -Recurse -File -Filter '*.sig').Count -eq 0) "The unsigned artifact already contains a signature."

    $evidenceAllowed = @(
        'BUILD_INFO.txt', 'ClipperLauncher.build.json', 'build_desktop.log',
        'build_installer.log', 'pytest.xml', 'pytest.log', 'pip-freeze.txt',
        'compact-stage.json', 'compact-verify.json', 'release-plan.json',
        'build-report.json'
    )
    $evidenceActual = @(Get-ChildItem -LiteralPath $evidenceDir -File | ForEach-Object { $_.Name })
    $evidenceExtra = @($evidenceActual | Where-Object { $evidenceAllowed -notcontains $_ })
    Assert-True ($evidenceExtra.Count -eq 0) "The unsigned evidence directory contains unexpected files: $($evidenceExtra -join ', ')"
    Assert-True (@(Get-ChildItem -LiteralPath $evidenceDir -Directory).Count -eq 0) "The unsigned evidence directory must contain files only."
    foreach ($required in @('BUILD_INFO.txt', 'ClipperLauncher.build.json', 'release-plan.json', 'build-report.json')) {
        Assert-True ($evidenceActual -contains $required) "The unsigned evidence directory is missing $required."
    }
    $reported = @($buildReport.artifacts.PSObject.Properties.Name | Sort-Object)
    $actual = @($artifactRecords.Keys | Sort-Object)
    Assert-True (($reported -join "`n") -ceq ($actual -join "`n")) "Build report artifact names do not match the release set."
    foreach ($name in $actual) {
        $reportedRecord = $buildReport.artifacts.PSObject.Properties[$name]
        Assert-True ($null -ne $reportedRecord) "Build report has no record for $name."
        Assert-True ([string]$reportedRecord.Value.sha256 -ceq [string]$artifactRecords[$name].sha256) "Build report digest for $name does not match the release file."
        Assert-True ([int64]$reportedRecord.Value.bytes -eq [int64]$artifactRecords[$name].bytes) "Build report size for $name does not match the release file."
    }

    $buildInfoLines = [System.IO.File]::ReadAllLines((Join-Path $evidenceDir 'BUILD_INFO.txt'))
    Assert-True ($buildInfoLines -contains "Clipper $version") "BUILD_INFO.txt does not report Clipper $version."
    Assert-True ($buildInfoLines -contains "Commit: $sourceCommit") "BUILD_INFO.txt does not record the source commit."

    $launcher = Read-JsonFile (Join-Path $evidenceDir 'ClipperLauncher.build.json')
    Assert-True ([int]$launcher.schema -eq 1) "Unsupported launcher metadata schema."
    Assert-True ([string]$launcher.entry -ceq 'ClipperLauncher.exe') "Launcher metadata has an unexpected entry point."
    $launcherKeys = @($launcher.pinned_public_keys | ForEach-Object { ([string]$_).ToLowerInvariant() })
    Assert-True ($launcherKeys.Count -eq 1 -and $launcherKeys[0] -ceq $expectedPublicKey) "The launcher does not pin the exact release key."

    foreach ($file in @(Get-ChildItem -LiteralPath $UnsignedRoot -Recurse -File)) {
        Assert-True ($file.Name -notmatch '\.(key|pem|pfx)$') "A private-key-like file is inside the unsigned artifact: $($file.FullName)"
    }

    Assert-SourceTree `
        -SourceRoot $SourceRoot `
        -SourceCommit $sourceCommit `
        -Version $version `
        -Mode $mode `
        -ExpectedPublicKey $expectedPublicKey

    $releaseOutputs = [ordered]@{}
    foreach ($name in $actual) {
        $releaseOutputs[$name] = [ordered]@{
            sha256 = [string]$artifactRecords[$name].sha256
            bytes  = [int64]$artifactRecords[$name].bytes
        }
    }

    $unsignedVerification = [ordered]@{
        schema              = 1
        kind                = 'clipper-sign-request-unsigned-verification'
        repository          = $repo
        build_run_id        = $buildRunId
        source_commit       = $sourceCommit
        version             = $version
        mode                = $mode
        base_version        = $baseVersion
        release_tag         = "v$version"
        public_key          = $expectedPublicKey
        plan_sha256         = [string]$verification.plan_sha256
        build_report_sha256 = [string]$verification.build_report_sha256
        checksums_name      = [string]$verification.checksums_name
        checksums_size      = [int64]$verification.checksums_size
        checksums_sha256    = [string]$verification.checksums_sha256
        release_assets      = $releaseOutputs
        unsigned_artifact_verified = $true
        plan_verified       = $true
        build_report_verified = $true
        checksums_verified  = $true
        source_tree_verified = $true
        verified_at_utc     = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-JsonFile (Join-Path $OutDir 'unsigned-verification.json') $unsignedVerification

    $signingInputs = [ordered]@{
        source_commit             = $sourceCommit
        version                   = $version
        mode                      = $mode
        release_tag               = "v$version"
        base_version              = if ($mode -ceq 'compact') { $baseVersion } else { '' }
        base_release_tag          = if ($mode -ceq 'compact') { "v$baseVersion" } else { '' }
        base_manifest_sha256      = if ($mode -ceq 'compact') { [string]$plan.base.manifest_sha256 } else { '' }
        base_checksums_sha256     = if ($mode -ceq 'compact') { [string]$plan.base.checksums_sha256 } else { '' }
        base_signature_sha256     = if ($mode -ceq 'compact') { [string]$plan.base.signature_sha256 } else { '' }
        base_portable_sha256      = if ($mode -ceq 'compact') { [string]$plan.base.portable_sha256 } else { '' }
        plan_sha256               = [string]$verification.plan_sha256
        build_report_sha256       = [string]$verification.build_report_sha256
        checksums_name            = [string]$verification.checksums_name
        checksums_size            = [int64]$verification.checksums_size
        checksums_sha256          = [string]$verification.checksums_sha256
    }
    Write-JsonFile (Join-Path $OutDir 'signing-inputs.json') $signingInputs
    Write-Host "Accepted unsigned artifact for Clipper $version ($mode) from build run $buildRunId."
    exit 0
}

if ($Stage -ceq 'attestation') {
    Assert-True ([bool]$AttestationJsonPath) "-AttestationJsonPath is required for -Stage attestation."
    Assert-ReleaseContext -ForbidSigningKey
    Assert-True (Test-Path -LiteralPath $AttestationJsonPath -PathType Leaf) "The gh attestation verification output is missing."
    $attestations = Read-JsonFile $AttestationJsonPath
    $entries = @($attestations)
    Assert-True ($entries.Count -eq 1) "Expected exactly one verified attestation; found $($entries.Count)."
    $entry = $entries[0]
    $rawBytes = [string]$entry.attestation.bundle.verificationMaterial.certificate.rawBytes
    Assert-True ([bool]$rawBytes) "The verified attestation has no signing certificate rawBytes."
    $certificate = Get-CertificateEnvironment -Base64Der $rawBytes
    $environment = [string]$certificate.environment
    Assert-True ($environment -ceq $ExpectedEnvironment) "The attestation certificate deployment environment '$environment' is not '$ExpectedEnvironment'."

    $runnerEnvironment = ''
    $sourceDigest = ''
    $signerDigest = ''
    $sourceRef = ''
    $signerUri = ''
    $sourceUri = ''
    $subjectAlternativeName = ''
    $certificateInfo = $entry.verificationResult.signature.certificate
    if ($null -ne $certificateInfo) {
        if ($null -ne $certificateInfo.PSObject.Properties['runnerEnvironment']) { $runnerEnvironment = [string]$certificateInfo.runnerEnvironment }
        if ($null -ne $certificateInfo.PSObject.Properties['sourceRepositoryDigest']) { $sourceDigest = [string]$certificateInfo.sourceRepositoryDigest }
        if ($null -ne $certificateInfo.PSObject.Properties['buildSignerDigest']) { $signerDigest = [string]$certificateInfo.buildSignerDigest }
        if ($null -ne $certificateInfo.PSObject.Properties['sourceRepositoryRef']) { $sourceRef = [string]$certificateInfo.sourceRepositoryRef }
        if ($null -ne $certificateInfo.PSObject.Properties['buildSignerURI']) { $signerUri = [string]$certificateInfo.buildSignerURI }
        if ($null -ne $certificateInfo.PSObject.Properties['sourceRepositoryURI']) { $sourceUri = [string]$certificateInfo.sourceRepositoryURI }
        if ($null -ne $certificateInfo.PSObject.Properties['subjectAlternativeName']) { $subjectAlternativeName = [string]$certificateInfo.subjectAlternativeName }
    }
    if ($runnerEnvironment) {
        Assert-True ($runnerEnvironment -ceq 'github-hosted') "The attestation certificate was not produced on a GitHub-hosted runner."
    }
    if ($sourceDigest) {
        $normalizedSourceDigest = $sourceDigest -replace '^sha256:', ''
        Assert-True ($normalizedSourceDigest -ceq (Get-EnvValue 'GITHUB_SHA')) "The attestation certificate source digest is not the response dispatch SHA."
    }
    if ($signerDigest) {
        $normalizedSignerDigest = $signerDigest -replace '^sha256:', ''
        Assert-True ($normalizedSignerDigest -ceq (Get-EnvValue 'GITHUB_SHA')) "The attestation certificate signer digest is not the response dispatch SHA."
    }
    if ($sourceRef) {
        Assert-True ($sourceRef -ceq 'refs/heads/main') "The attestation certificate source ref is not refs/heads/main."
    }
    if ($signerUri) {
        Assert-True ($signerUri -match '/\.github/workflows/release-future\.yml(?:@refs/heads/main)?$') "The attestation certificate signer workflow is not release-future.yml on main."
    }
    if ($sourceUri) {
        $normalizedSourceUri = $sourceUri.TrimEnd('/')
        Assert-True ($normalizedSourceUri -ceq 'https://github.com/hatermedia/clipper') "The attestation certificate source repository URI is not hatermedia/clipper."
    }

    $verification = [ordered]@{
        schema                    = 1
        kind                      = 'clipper-sign-request-attestation-verification'
        repository                = $repo
        attestation_count         = 1
        expected_environment      = $ExpectedEnvironment
        deployment_environment    = $environment
        deployment_environment_oid = '1.3.6.1.4.1.57264.1.23'
        deployment_environment_source = 'attestation.bundle.verificationMaterial.certificate.rawBytes'
        certificate_sha256        = [string]$certificate.certificate_sha256
        runner_environment        = $runnerEnvironment
        source_repository_digest  = $sourceDigest
        build_signer_digest       = $signerDigest
        source_repository_ref     = $sourceRef
        source_repository_uri     = $sourceUri
        subject_alternative_name  = $subjectAlternativeName
        build_signer_uri          = $signerUri
        ok                        = $true
        verified_at_utc           = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-JsonFile (Join-Path $OutDir 'attestation-verification.json') $verification
    Write-Host "Verified single attestation certificate environment '$environment'."
    exit 0
}

if ($Stage -ceq 'deployment') {
    foreach ($required in @('DeploymentsJsonPath', 'ExpectedEnvironment', 'ExpectedSourceCommit', 'ExpectedRunId', 'ExpectedJobId')) {
        Assert-True ([bool](Get-Variable -Name $required -ValueOnly)) "-$required is required for -Stage deployment."
    }
    Assert-ReleaseContext -ForbidSigningKey
    Assert-True ($ExpectedRunId -cmatch '^[1-9][0-9]*$') "ExpectedRunId must be the positive numeric original run id."
    Assert-True ($ExpectedJobId -cmatch '^[1-9][0-9]*$') "ExpectedJobId must be the positive numeric sign-request job id."
    Assert-FullCommit $ExpectedSourceCommit 'ExpectedSourceCommit'
    Assert-True (Test-Path -LiteralPath $DeploymentsJsonPath -PathType Leaf) "The deployments API response is missing."

    $deployments = Read-JsonFile $DeploymentsJsonPath
    $deploymentList = @($deployments)
    $candidates = @($deploymentList | Where-Object {
        [string]$_.environment -ceq $ExpectedEnvironment -and
        [string]$_.sha -ceq $ExpectedSourceCommit -and
        (Test-DeploymentRef ([string]$_.ref))
    })
    Assert-True ($candidates.Count -eq 1) "Expected exactly one $ExpectedEnvironment deployment at $ExpectedSourceCommit on main; found $($candidates.Count). Refusing an ambiguous approval record."
    $deployment = $candidates[0]
    Assert-True ([string]$deployment.id -cmatch '^[1-9][0-9]*$') "The approval deployment id is not positive numeric."
    Assert-True ([string]$deployment.environment -ceq $ExpectedEnvironment) "The approval deployment environment is not exact."
    Assert-True ([string]$deployment.sha -ceq $ExpectedSourceCommit) "The approval deployment SHA is not the original build SHA."
    Assert-True (Test-DeploymentRef ([string]$deployment.ref)) "The approval deployment ref is not main or refs/heads/main."

    $selection = [ordered]@{
        schema          = 1
        kind            = 'clipper-sign-request-deployment-selection'
        repository      = $repo
        environment     = $ExpectedEnvironment
        source_commit   = $ExpectedSourceCommit
        run_id          = $ExpectedRunId
        job_id          = $ExpectedJobId
        deployment_id   = [string]$deployment.id
        deployment_ref  = [string]$deployment.ref
        deployment_sha  = [string]$deployment.sha
        ok              = $true
        verified_at_utc = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-JsonFile (Join-Path $OutDir 'deployment-selection.json') $selection
    Write-Host "Selected approval deployment $($deployment.id) for $ExpectedEnvironment at $ExpectedSourceCommit on $($deployment.ref)."
    exit 0
}

if ($Stage -ceq 'deployment-status') {
    foreach ($required in @('DeploymentSelectionPath', 'DeploymentStatusesJsonPath')) {
        Assert-True ([bool](Get-Variable -Name $required -ValueOnly)) "-$required is required for -Stage deployment-status."
    }
    Assert-ReleaseContext -ForbidSigningKey
    $selection = Read-JsonFile $DeploymentSelectionPath
    Assert-True ([int]$selection.schema -eq 1) "Unsupported deployment selection schema."
    Assert-True ([string]$selection.kind -ceq 'clipper-sign-request-deployment-selection') "Not a deployment selection record."
    Assert-True ([string]$selection.repository -ceq $repo) "Deployment selection repository does not match."
    Assert-True ([string]$selection.ok -ceq 'True') "Deployment selection is not ok."
    Assert-True ([string]$selection.environment -ceq 'clipper-release-sign-request') "Deployment selection environment is not exact."
    Assert-FullCommit ([string]$selection.source_commit) 'Deployment selection source_commit'
    Assert-True ([string]$selection.run_id -cmatch '^[1-9][0-9]*$') "Deployment selection run_id is not numeric."
    Assert-True ([string]$selection.job_id -cmatch '^[1-9][0-9]*$') "Deployment selection job_id is not numeric."
    Assert-True ([string]$selection.deployment_id -cmatch '^[1-9][0-9]*$') "Deployment selection deployment_id is not numeric."
    Assert-True (Test-DeploymentRef ([string]$selection.deployment_ref)) "Deployment selection ref is not main."
    Assert-True (Test-Path -LiteralPath $DeploymentStatusesJsonPath -PathType Leaf) "The deployment statuses API response is missing."

    $statuses = Read-JsonFile $DeploymentStatusesJsonPath
    $statusList = @($statuses)
    $successes = @($statusList | Where-Object { [string]$_.state -ceq 'success' })
    Assert-True ($successes.Count -eq 1) "Expected exactly one successful deployment status; found $($successes.Count). Refusing an ambiguous approval status."
    $success = $successes[0]
    if ($null -ne $success.environment) {
        Assert-True ([string]$success.environment -ceq [string]$selection.environment) "The successful deployment status environment is not exact."
    }
    $urlMatch = Get-DeploymentStatusUrlMatch -Status $success -Repository $repo -RunId ([string]$selection.run_id) -JobId ([string]$selection.job_id)
    Assert-True ($null -ne $urlMatch) "The successful deployment status URL is not the exact original run/job URL."

    $proof = [ordered]@{
        schema              = 1
        kind                = 'clipper-sign-request-deployment-proof'
        repository          = $repo
        environment         = [string]$selection.environment
        source_commit       = [string]$selection.source_commit
        run_id              = [string]$selection.run_id
        job_id              = [string]$selection.job_id
        deployment_id       = [string]$selection.deployment_id
        deployment_ref      = [string]$selection.deployment_ref
        status_id           = [string]$success.id
        status_state        = 'success'
        status_url          = [string]$urlMatch.url
        status_url_field    = [string]$urlMatch.field
        status_url_kind     = [string]$urlMatch.kind
        ok                  = $true
        verified_at_utc     = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-JsonFile (Join-Path $OutDir 'deployment-proof.json') $proof
    Write-Host "Verified successful deployment status $($success.id) with exact $($urlMatch.kind) URL."
    exit 0
}

if ($Stage -ceq 'environment') {
    foreach ($required in @('EnvironmentJsonPath', 'BranchPoliciesJsonPath', 'ExpectedEnvironment')) {
        Assert-True ([bool](Get-Variable -Name $required -ValueOnly)) "-$required is required for -Stage environment."
    }
    Assert-ReleaseContext -ForbidSigningKey
    Assert-True ($ExpectedEnvironment -ceq 'clipper-release-sign-request') "The only accepted signing-request environment is clipper-release-sign-request."
    Assert-True (Test-Path -LiteralPath $EnvironmentJsonPath -PathType Leaf) "The environment API response is missing."
    Assert-True (Test-Path -LiteralPath $BranchPoliciesJsonPath -PathType Leaf) "The environment branch-policy API response is missing."

    $environmentJson = Read-JsonFile $EnvironmentJsonPath
    $branchPoliciesJson = Read-JsonFile $BranchPoliciesJsonPath

    Assert-True ([string]$environmentJson.name -ceq $ExpectedEnvironment) "The API returned a different environment name."
    # Single-maintainer policy: the environment is branch-only. It must not
    # require reviewers (a sole maintainer cannot approve their own deployment).
    # The live API reports the custom main-only restriction as an implicit
    # branch_policy structural rule, which is accepted only together with the
    # separate exact main branch-policies endpoint below. A zero wait timer is
    # tolerated; required reviewers and every unknown rule type are refused.
    $rules = @($environmentJson.protection_rules)
    $ruleTypes = @($rules | ForEach-Object { [string]$_.type })
    $allowedRuleTypes = @('branch_policy', 'wait_timer')
    $unsupportedRules = @($ruleTypes | Where-Object { $allowedRuleTypes -notcontains $_ })
    Assert-True ($unsupportedRules.Count -eq 0) "The environment must have no required reviewers and only the structural branch_policy rule plus an optional zero wait timer; found: $($unsupportedRules -join ', ')."
    $branchRules = @($rules | Where-Object { [string]$_.type -ceq 'branch_policy' })
    Assert-True ($branchRules.Count -le 1) "The environment reports more than one implicit branch_policy protection rule."
    foreach ($branchRule in $branchRules) {
        Assert-True ([string]$branchRule.id -cmatch '^[1-9][0-9]*$') "The implicit branch_policy protection rule has no positive numeric id."
    }
    $waitRules = @($rules | Where-Object { [string]$_.type -ceq 'wait_timer' })
    Assert-True ($waitRules.Count -le 1) "The environment reports more than one wait_timer protection rule."
    foreach ($waitRule in $waitRules) {
        # Windows PowerShell 5.1 and PowerShell 7 ConvertFrom-Json can return
        # the JSON integer zero as Int32 or Int64. Accept only those real integer
        # types with value zero; bool, string, float, null and non-zero refuse.
        $waitTimer = $waitRule.wait_timer
        $integerZero = (
            ($waitTimer -is [int] -or $waitTimer -is [long]) -and
            $waitTimer -eq 0
        )
        Assert-True $integerZero "The environment wait_timer must be the numeric integer zero."
    }

    Assert-True ($environmentJson.can_admins_bypass -is [bool]) "The environment API did not report can_admins_bypass; refusing to assume it is false."
    Assert-True ($environmentJson.can_admins_bypass -eq $false) "can_admins_bypass must be exactly false."
    Assert-True ($null -ne $environmentJson.deployment_branch_policy) "The environment has no deployment branch policy."
    Assert-True ($environmentJson.deployment_branch_policy.protected_branches -is [bool] -and $environmentJson.deployment_branch_policy.protected_branches -eq $false) "protected_branches must be exactly false."
    Assert-True ($environmentJson.deployment_branch_policy.custom_branch_policies -is [bool] -and $environmentJson.deployment_branch_policy.custom_branch_policies -eq $true) "custom_branch_policies must be exactly true."

    Assert-True ([int]$branchPoliciesJson.total_count -eq 1) "The environment must have exactly one deployment branch policy."
    $policies = @($branchPoliciesJson.branch_policies)
    Assert-True ($policies.Count -eq 1) "The deployment branch policy list is not exactly one entry."
    Assert-True ([string]$policies[0].name -ceq 'main') "The deployment branch policy is not exactly main."
    Assert-True ([string]$policies[0].type -ceq 'branch') "The deployment branch policy is not a branch policy."

    $verification = [ordered]@{
        schema                = 1
        kind                  = 'clipper-sign-request-environment-protection'
        repository            = $repo
        environment           = $ExpectedEnvironment
        required_reviewers    = 0
        prevent_self_review   = $false
        can_admins_bypass     = $false
        protected_branches    = $false
        custom_branch_policies = $true
        branch_policy_name    = [string]$policies[0].name
        branch_policy_type    = [string]$policies[0].type
        protection_rule_types = $ruleTypes
        ok                    = $true
        verified_at_utc       = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-JsonFile (Join-Path $OutDir 'environment-protection.json') $verification
    Write-Host "Verified environment ${ExpectedEnvironment}: branch-only single-maintainer policy, no required reviewers, no admin bypass, exact main policy."
    exit 0
}

Fail "Unknown validator stage '$Stage'."






