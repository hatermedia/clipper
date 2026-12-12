# Publish one offline-signed, QA-passed release from the exact signing response.
#
# Publication is a separate manual workflow behind an admin-controlled
# repository variable and a GitHub environment. It is single-maintainer: the
# dispatch, the response run and the original request run must all trace to the
# trusted CLIPPER_RELEASE_MAINTAINER (actor and triggering actor), and both runs
# must carry their exact documented display titles. This script never signs,
# never reads a signing key, never creates a tag, never overwrites an asset, and
# never publishes without all of:
#   * a completed, successful release-sign-response run from main at exactly the
#     trusted dispatch commit, verified through the GitHub run/job/artifact API;
#   * the response provenance artifact clipper-sign-response-<build_run_id>-1
#     with a `verified` response-provenance.json naming the same original build
#     run, request ID, response run/head, signed outputs and strict QA flags,
#     and whose exact `checks` map is all strict boolean true;
#   * the re-read attestation certificate environment, protected environment
#     rules, approval deployment selection and success status evidence, bound
#     to the structured provenance fields;
#   * the exact request.json bytes, attestation bundle, checksums and
#     plan/build digests from clipper-sign-request-<build_run_id>-1;
#   * the exact signed bundle, signed static QA, packaged QA and immutable plan,
#     every request/checksum/plan/build/signing/manifest digest bound and every
#     QA check a strict boolean `true`;
#   * a read-only release-sign-response workflow at the trusted source commit;
#   * a remote tag that still resolves to the exact source commit, and no
#     existing release for it.
#
# It uploads a draft first, re-downloads and hashes every asset, and only then
# clears the draft flag. A failure leaves a non-public draft behind.

param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$QaDir,
    [Parameter(Mandatory = $true)][string]$PlanArtifactPath,
    [Parameter(Mandatory = $true)][string]$ProvenancePath,
    [Parameter(Mandatory = $true)][string]$ProvenanceRoot,
    [Parameter(Mandatory = $true)][string]$RequestRoot,
    [Parameter(Mandatory = $true)][string]$ApiDir,
    [Parameter(Mandatory = $true)][string]$ResponseRunId,
    [Parameter(Mandatory = $true)][string]$BuildRunId,
    [Parameter(Mandatory = $true)][string]$RequestSha256,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$ReleaseTag,
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [Parameter(Mandatory = $true)][string]$OutDir
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -ForbidSigningKey
Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Invalid version '$Version'."
Assert-True ($Mode -cin @('full-only', 'compact')) "Invalid mode '$Mode'."
Assert-True ($ResponseRunId -cmatch '^[1-9][0-9]*$') "ResponseRunId must be a positive numeric run id."
Assert-True ($BuildRunId -cmatch '^[1-9][0-9]*$') "BuildRunId must be a positive numeric run id."
Assert-True ($ResponseRunId -cne $BuildRunId) "ResponseRunId and BuildRunId must name different runs."
Assert-Hex64 $RequestSha256 'RequestSha256'
$RequestSha256 = $RequestSha256.ToLowerInvariant()
Assert-FullCommit $SourceCommit 'SourceCommit'
Assert-True ($ReleaseTag -ceq "v$Version") "ReleaseTag must be v$Version."
Assert-Hex64 $ExpectedPublicKey 'ExpectedPublicKey'
$ExpectedPublicKey = $ExpectedPublicKey.ToLowerInvariant()
$token = Get-EnvValue 'GH_TOKEN'
Assert-True ([bool]$token) "GH_TOKEN is required for the publication job."
$maintainer = Get-EnvValue 'EXPECTED_MAINTAINER'
Assert-True ($maintainer -match '^[A-Za-z0-9-]{1,39}$') "EXPECTED_MAINTAINER is not a GitHub login."
Assert-True ((Get-EnvValue 'GITHUB_ACTOR') -ieq $maintainer) "The publication dispatch actor is not the trusted maintainer."
Assert-True ((Get-EnvValue 'GITHUB_TRIGGERING_ACTOR') -ieq $maintainer) "The publication triggering actor is not the trusted maintainer."
$repo = $script:ExpectedRepository

$releaseDir = Join-Path $SignedRoot 'release'
$evidenceDir = Join-Path $SignedRoot 'evidence'
$reportPath = Join-Path $evidenceDir 'signing-report.json'
$buildReportPath = Join-Path $evidenceDir 'build-report.json'
$planPath = Join-Path $evidenceDir 'release-plan.json'
$staticQaPath = Join-Path $QaDir 'qa-static-report.json'
$packagedQaPath = Join-Path $QaDir 'qa-packaged-report.json'
$responseRunPath = Join-Path $ApiDir 'response-run.json'
$responseJobsPath = Join-Path $ApiDir 'response-jobs.json'
$responseArtifactsPath = Join-Path $ApiDir 'response-artifacts.json'
$responseWorkflowJsonPath = Join-Path $ApiDir 'response-workflow.json'
$buildRunPath = Join-Path $ApiDir 'build-run.json'
$buildArtifactsPath = Join-Path $ApiDir 'build-artifacts.json'
$buildWorkflowJsonPath = Join-Path $ApiDir 'build-workflow.json'

function Assert-StrictTrue {
    param($Value, [string]$Message)
    Assert-True ($Value -is [bool] -and $Value -eq $true) $Message
}

function Assert-PackagedCheck {
    param($Report, [string]$Name)
    Assert-True ($null -ne $Report.checks) "Packaged QA report has no checks; publication stays blocked."
    $property = $Report.checks.PSObject.Properties[$Name]
    Assert-True ($null -ne $property) "Packaged QA report is missing the '$Name' check; publication stays blocked."
    Assert-StrictTrue $property.Value "Packaged QA did not prove '$Name' (a strict boolean true is required)."
}

function Assert-ExactFields {
    param($Object, [string[]]$Names, [string]$Label)
    Assert-True ($null -ne $Object) "$Label is not a JSON object."
    $actual = @($Object.PSObject.Properties.Name)
    $missing = @($Names | Where-Object { $actual -notcontains $_ })
    $extra = @($actual | Where-Object { $Names -notcontains $_ })
    Assert-True ($missing.Count -eq 0) "$Label is missing required fields: $($missing -join ', ')"
    Assert-True ($extra.Count -eq 0) "$Label has unexpected fields: $($extra -join ', ')"
}

function Get-ExactArtifact {
    param($Artifacts, [string]$Name, [string]$Label)
    $found = @($Artifacts.artifacts | Where-Object { [string]$_.name -ceq $Name })
    Assert-True ($found.Count -eq 1) "Expected exactly one $Label artifact named '$Name'; found $($found.Count)."
    return $found[0]
}

function Assert-ArtifactMetadata {
    param($Artifact, [string]$RunId, [string]$SourceCommit, [string]$Label)
    Assert-True ($null -ne $Artifact) "$Label artifact metadata is missing."
    Assert-True ($Artifact.expired -eq $false) "$Label artifact is expired."
    Assert-True ([string]$Artifact.id -cmatch '^[1-9][0-9]*$') "$Label artifact id is not numeric."
    Assert-True ([string]$Artifact.digest -cmatch '^sha256:[0-9a-f]{64}$') "$Label artifact API digest is not one lowercase sha256 digest."
    Assert-True ([int64]$Artifact.size_in_bytes -gt 0) "$Label artifact is empty."
    Assert-True ($null -ne $Artifact.workflow_run) "$Label artifact has no workflow_run provenance."
    Assert-True ([string]$Artifact.workflow_run.id -ceq $RunId) "$Label artifact does not belong to run $RunId."
    Assert-True ([string]$Artifact.workflow_run.head_sha -ceq $SourceCommit) "$Label artifact was not produced at the exact source commit."
}

function Test-ExactRunPath {
    param([string]$Value, [string]$WorkflowPath)
    # The live GitHub Actions run API emits the canonical bare workflow path.
    # Some documented/alternate shapes append the exact main ref. Accept only
    # those two forms; never a different branch, tag or arbitrary suffix.
    return ($Value -ceq $WorkflowPath -or $Value -ceq "$WorkflowPath@refs/heads/main")
}

function Assert-RunWorkflowIdentity {
    param($Run, $Workflow, [string]$WorkflowPath, [string]$ExpectedName, [string]$Label)
    Assert-True ($null -ne $Workflow) "$Label workflow registry metadata is missing."
    Assert-True ([string]$Workflow.id -cmatch '^[1-9][0-9]*$') "$Label workflow registry id is not positive numeric."
    Assert-True ([string]$Workflow.name -ceq $ExpectedName) "$Label workflow registry name is not '$ExpectedName'."
    Assert-True ([string]$Workflow.path -ceq $WorkflowPath) "$Label workflow registry path is not the canonical '$WorkflowPath'."
    Assert-True (Test-ExactRunPath ([string]$Run.path) $WorkflowPath) "$Label run path is not the canonical '$WorkflowPath' or its exact main ref suffix."
    Assert-True ([string]$Run.workflow_id -ceq [string]$Workflow.id) "$Label run does not belong to the '$ExpectedName' workflow registry id $($Workflow.id)."
}

# ---------------------------------------------------------------------------
# The published run and every artifact it exposes must be the exact response.
# GitHub run permissions are not exposed by the API, so the read-only response
# workflow is also checked at the trusted checkout below.
# ---------------------------------------------------------------------------
$responseRun = Read-JsonFile $responseRunPath
$responseJobs = Read-JsonFile $responseJobsPath
$responseArtifacts = Read-JsonFile $responseArtifactsPath
$responseWorkflow = Read-JsonFile $responseWorkflowJsonPath
$buildRun = Read-JsonFile $buildRunPath
$buildArtifacts = Read-JsonFile $buildArtifactsPath
$buildWorkflow = Read-JsonFile $buildWorkflowJsonPath

Assert-True ([string]$responseRun.id -ceq $ResponseRunId) "The response run API returned a different run id."
# `run.name` is the workflow name only when `run-name:` is unset. Both
# release-sign-response.yml and release-future.yml set deterministic custom
# run titles, so the live API reports those titles in `run.name` and
# `run.display_title`. The authoritative workflow identity is the registry
# entry resolved by the canonical filename endpoint: exact numeric `id` plus
# exact `name` and `path`.
Assert-RunWorkflowIdentity -Run $responseRun -Workflow $responseWorkflow -WorkflowPath '.github/workflows/release-sign-response.yml' -ExpectedName 'release-sign-response' -Label 'Published response'
Assert-True ([string]$responseRun.repository.full_name -ceq $repo) "The published response run belongs to a different repository."
Assert-True ([string]$responseRun.event -ceq 'workflow_dispatch') "The published run is not a manual dispatch."
Assert-True ([string]$responseRun.status -ceq 'completed') "The published run is not completed."
Assert-True ([string]$responseRun.conclusion -ceq 'success') "The published run did not succeed."
Assert-True ([string]$responseRun.run_attempt -ceq '1') "The published run is not the first attempt."
Assert-True (-not [string]$responseRun.previous_attempt_url) "The published run has a previous attempt URL; only the first attempt is trusted."
Assert-True ([string]$responseRun.head_branch -ceq 'main') "The published run was not dispatched from main."
Assert-True ([string]$responseRun.head_sha -ceq $SourceCommit) "The published run head SHA does not match source_commit."
Assert-True ([string]$responseRun.head_sha -ceq (Get-EnvValue 'GITHUB_SHA')) "The published run head SHA does not match the trusted dispatch commit."
Assert-True ([string]$responseRun.actor.login -ieq $maintainer) "The published response run actor is not the trusted maintainer '$maintainer'."
Assert-True ([string]$responseRun.triggering_actor.login -ieq $maintainer) "The published response run triggering actor is not the trusted maintainer '$maintainer'."
$expectedResponseTitle = "Clipper release response $BuildRunId $RequestSha256"
Assert-True ([string]$responseRun.display_title -ceq $expectedResponseTitle) "The response run display title is not exactly '$expectedResponseTitle'."

Assert-True ([int]$responseJobs.total_count -le 100) "The response run has more jobs than this publisher can enumerate."
Assert-True (@($responseJobs.jobs).Count -eq [int]$responseJobs.total_count) "The response run job list is truncated."
$responseJobsNamed = @($responseJobs.jobs | Where-Object { [string]$_.name -ceq 'response' })
Assert-True ($responseJobsNamed.Count -eq 1) "Expected exactly one response job; found $($responseJobsNamed.Count)."
Assert-True ([string]$responseJobsNamed[0].status -ceq 'completed') "The response job is not completed."
Assert-True ([string]$responseJobsNamed[0].conclusion -ceq 'success') "The response job did not succeed."
if ($null -ne $responseJobsNamed[0].PSObject.Properties['run_id']) {
    Assert-True ([string]$responseJobsNamed[0].run_id -ceq $ResponseRunId) "The response job belongs to a different run."
}

Assert-True ([string]$buildRun.id -ceq $BuildRunId) "The original build run API returned a different run id."
Assert-RunWorkflowIdentity -Run $buildRun -Workflow $buildWorkflow -WorkflowPath '.github/workflows/release-future.yml' -ExpectedName 'release-future' -Label 'Original build'
Assert-True ([string]$buildRun.repository.full_name -ceq $repo) "The original build run belongs to a different repository."
Assert-True ([string]$buildRun.event -ceq 'workflow_dispatch') "The original build run is not a manual dispatch."
Assert-True ([string]$buildRun.status -ceq 'completed') "The original build run is not completed."
Assert-True ([string]$buildRun.conclusion -ceq 'success') "The original build run did not succeed."
Assert-True ([string]$buildRun.run_attempt -ceq '1') "The original build run is not the first attempt."
Assert-True (-not [string]$buildRun.previous_attempt_url) "The original build run has a previous attempt URL; only the first attempt is trusted."
Assert-True ([string]$buildRun.head_branch -ceq 'main') "The original build run was not dispatched from main."
Assert-True ([string]$buildRun.head_sha -ceq $SourceCommit) "The original build run head SHA does not match source_commit."
Assert-True ([string]$buildRun.actor.login -ieq $maintainer) "The original build run actor is not the trusted maintainer '$maintainer'."
Assert-True ([string]$buildRun.triggering_actor.login -ieq $maintainer) "The original build run triggering actor is not the trusted maintainer '$maintainer'."
Assert-True ([string]$buildRun.display_title -cmatch '^Clipper release request [0-9a-f]{32}\z') "The original build run display title is not exactly 'Clipper release request <32 lowercase hex>'."

$tag = "$Version-$Mode"
$provenanceArtifactName = "clipper-sign-response-$BuildRunId-1"
foreach ($name in @(
    $provenanceArtifactName,
    "clipper-$tag-signed",
    "clipper-$tag-qa",
    "clipper-$tag-qa-packaged",
    'clipper-release-plan'
)) {
    $artifact = Get-ExactArtifact $responseArtifacts $name 'response'
    Assert-ArtifactMetadata -Artifact $artifact -RunId $ResponseRunId -SourceCommit $SourceCommit -Label 'Response'
}

$requestArtifactName = "clipper-sign-request-$BuildRunId-1"
$requestArtifact = Get-ExactArtifact $buildArtifacts $requestArtifactName 'request'
Assert-ArtifactMetadata -Artifact $requestArtifact -RunId $BuildRunId -SourceCommit $SourceCommit -Label 'Request'

# The response workflow at the trusted checkout must itself be read-only. The
# response run above proves this exact file was the published workflow.
foreach ($relative in @(
    '.github\release\read-sign-request.ps1',
    '.github\release\import-checksum-signature.ps1',
    '.github\release\new-sign-request.ps1',
    '.github\workflows\release-sign-response.yml',
    '.github\workflows\release-future.yml'
)) {
    Assert-True (Test-Path -LiteralPath (Join-Path $SourceRoot $relative) -PathType Leaf) "Reviewed automation source is missing $relative."
}
$responseWorkflowPath = Join-Path $SourceRoot '.github\workflows\release-sign-response.yml'
$responseWorkflowText = [System.IO.File]::ReadAllText($responseWorkflowPath)
Assert-True ($responseWorkflowText -match '(?m)^permissions:\s*\r?\n  contents: read\s*\r?\n  actions: read\s*\r?\n  attestations: read\s*$') "The release-sign-response workflow at the trusted source is not exactly read-only."
Assert-True ($responseWorkflowText.Contains('run-name: Clipper release response ${{ inputs.build_run_id }} ${{ inputs.request_sha256 }}')) "The release-sign-response workflow at the trusted source does not declare the deterministic response run title."
foreach ($forbidden in @('contents: write', 'CLIPPER_SIGNING_KEY', 'secrets.')) {
    Assert-True (-not $responseWorkflowText.Contains($forbidden)) "The release-sign-response workflow at the trusted source contains '$forbidden'."
}

# ---------------------------------------------------------------------------
# The response provenance record is exact. Missing, null or extra fields are
# refused rather than treated as optional trust.
# ---------------------------------------------------------------------------
$provenance = Read-JsonFile $ProvenancePath
Assert-ExactFields $provenance @(
    'schema', 'kind', 'status', 'repository', 'tooling', 'original_build',
    'request', 'attestation', 'environment_protection', 'deployment',
    'response', 'unsigned', 'release', 'signed_outputs', 'qa', 'checks',
    'runtime_proof', 'created_at_utc'
) 'response-provenance.json'
Assert-ExactFields $provenance.original_build @(
    'run_id', 'run_attempt', 'workflow_id', 'workflow_path', 'head_sha',
    'actor', 'triggering_actor', 'display_title',
    'sign_request_job_id', 'event', 'branch', 'conclusion'
) 'response-provenance.json.original_build'
Assert-ExactFields $provenance.request @(
    'artifact_name', 'artifact_id', 'artifact_digest', 'request_id',
    'archive_digest_verified', 'attestation_bundle',
    'attestation_bundle_sha256', 'attestation_verified',
    'attestation_evidence_sha256'
) 'response-provenance.json.request'
Assert-ExactFields $provenance.attestation @(
    'signature_verified', 'environment_verified', 'deployment_environment',
    'certificate_sha256', 'runner_environment', 'source_repository_digest',
    'build_signer_digest', 'source_repository_ref', 'evidence_sha256'
) 'response-provenance.json.attestation'
Assert-ExactFields $provenance.environment_protection @(
    'verified', 'environment', 'required_reviewers', 'prevent_self_review',
    'can_admins_bypass', 'branch_policy_name', 'branch_policy_type',
    'protection_rule_types', 'evidence_sha256'
) 'response-provenance.json.environment_protection'
Assert-ExactFields $provenance.deployment @(
    'verified', 'environment', 'ref', 'source_commit', 'run_id', 'job_id',
    'deployment_id', 'status_state', 'status_url', 'selection_sha256',
    'proof_sha256'
) 'response-provenance.json.deployment'
Assert-ExactFields $provenance.response @(
    'run_id', 'run_attempt', 'workflow_ref', 'dispatch_sha', 'job'
) 'response-provenance.json.response'
Assert-ExactFields $provenance.unsigned @(
    'artifact_name', 'artifact_id', 'artifact_digest'
) 'response-provenance.json.unsigned'
Assert-ExactFields $provenance.release @(
    'source_commit', 'version', 'mode', 'base_version', 'release_tag',
    'public_key', 'plan_sha256', 'build_report_sha256', 'checksums_name',
    'checksums_size', 'checksums_sha256', 'signature_file', 'signature_sha256'
) 'response-provenance.json.release'
Assert-ExactFields $provenance.qa @('static', 'packaged') 'response-provenance.json.qa'
foreach ($name in @('static', 'packaged')) {
    Assert-ExactFields $provenance.qa.$name @('present', 'file', 'sha256', 'passed') "response-provenance.json.qa.$name"
}
$expectedChecks = @(
    'tooling_preflight',
    'original_run',
    'sign_request_job',
    'request_artifact',
    'request_sha256',
    'request_archive_digest',
    'attestation_signature',
    'attestation_environment',
    'deployment_record',
    'deployment_status',
    'environment_protection',
    'unsigned_metadata',
    'unsigned_artifact',
    'plan',
    'build_report',
    'checksums',
    'source_tree',
    'signature_import',
    'checksums_sha_binding',
    'static_qa',
    'packaged_qa'
)
Assert-ExactFields $provenance.checks $expectedChecks 'response-provenance.json.checks'

Assert-True ([int]$provenance.schema -eq 1) "Unsupported response provenance schema."
Assert-True ([string]$provenance.kind -ceq 'clipper-sign-response') "Not a Clipper signing response."
Assert-True ([string]$provenance.status -ceq 'verified') "The response provenance is not verified; publication stays blocked."
Assert-True ([string]$provenance.repository -ceq $repo) "Response provenance repository does not match."

# ---------------------------------------------------------------------------
# The response tooling block is mandatory and strictly shaped. The publisher
# re-reads the recorded gh preflight and binds it to the provenance instead of
# accepting a free-form or partial tooling claim.
# ---------------------------------------------------------------------------
$toolingFeatureFlags = @(
    '--signer-workflow',
    '--signer-digest',
    '--source-ref',
    '--source-digest',
    '--deny-self-hosted-runners',
    '--bundle',
    '--format'
)
$ghPreflightPath = Join-Path $ProvenanceRoot 'gh-preflight.json'
$ghPreflight = Read-JsonFile $ghPreflightPath
Assert-ExactFields $ghPreflight @(
    'schema', 'kind', 'gh_version', 'gh_version_text', 'features', 'ok',
    'verified_at_utc'
) 'gh-preflight.json'
Assert-True ([int]$ghPreflight.schema -eq 1) "Unsupported gh preflight schema."
Assert-True ([string]$ghPreflight.kind -ceq 'clipper-sign-response-tooling') "Not a response tooling preflight record."
Assert-True ([string]$ghPreflight.gh_version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "The recorded gh version is not a strict MAJOR.MINOR.PATCH."
Assert-True ([string]$ghPreflight.gh_version_text -cmatch ('^gh version ' + [regex]::Escape([string]$ghPreflight.gh_version) + '(?:\s|$)')) "The recorded gh version text does not start with the exact gh version."
Assert-StrictTrue $ghPreflight.ok "The gh tooling preflight did not report ok."
Assert-ExactFields $ghPreflight.features $toolingFeatureFlags 'gh-preflight.json.features'
foreach ($feature in $toolingFeatureFlags) {
    Assert-StrictTrue $ghPreflight.features.$feature "The gh preflight feature '$feature' is not a strict true."
}

Assert-ExactFields $provenance.tooling @(
    'gh_version', 'gh_version_text', 'features', 'preflight_sha256'
) 'response-provenance.json.tooling'
Assert-True ([string]$provenance.tooling.gh_version -ceq [string]$ghPreflight.gh_version) "Response provenance gh version does not match the preflight."
Assert-True ([string]$provenance.tooling.gh_version_text -ceq [string]$ghPreflight.gh_version_text) "Response provenance gh version text does not match the preflight."
Assert-ExactFields $provenance.tooling.features $toolingFeatureFlags 'response-provenance.json.tooling.features'
foreach ($feature in $toolingFeatureFlags) {
    Assert-StrictTrue $provenance.tooling.features.$feature "Response provenance tooling feature '$feature' is not a strict true."
}
Assert-Hex64 ([string]$provenance.tooling.preflight_sha256) 'response-provenance.tooling.preflight_sha256'
Assert-True ((Get-Sha256 $ghPreflightPath) -ceq [string]$provenance.tooling.preflight_sha256) "The gh preflight evidence does not match the response provenance."

# Every response check is mandatory and must be the JSON boolean true. The
# response derives `verified` from this map; publication requires the map itself
# so a rewritten status cannot hide a failed or missing check.
foreach ($checkName in $expectedChecks) {
    Assert-StrictTrue $provenance.checks.$checkName "Response provenance check '$checkName' is not a strict true; publication stays blocked."
}
Assert-StrictTrue $provenance.request.archive_digest_verified "Response provenance does not prove the request archive digest."
Assert-True ([string]$provenance.request.archive_digest_verified -ceq [string]$provenance.checks.request_archive_digest) "Response provenance request archive digest flag disagrees with the checks map."

# The response records the current runtime-proof contract honestly. It is not a
# live protected-environment approval proof, so publication must not treat it as
# one or silently upgrade it.
Assert-True ([string]$provenance.runtime_proof -ceq 'pending') "Response provenance runtime_proof is not the current pending contract."

Assert-True ([string]$provenance.original_build.run_id -ceq $BuildRunId) "Response provenance names a different original build run."
Assert-True ([string]$provenance.original_build.run_attempt -ceq '1') "Response provenance original build run is not the first attempt."
Assert-True ([string]$provenance.original_build.workflow_id -ceq [string]$buildRun.workflow_id) "Response provenance names a different original workflow id."
Assert-True ([string]$provenance.original_build.workflow_path -ceq '.github/workflows/release-future.yml') "Response provenance original workflow path is not release-future."
Assert-True ([string]$provenance.original_build.head_sha -ceq $SourceCommit) "Response provenance original build head SHA does not match."
Assert-True ([string]$provenance.original_build.actor -ceq [string]$buildRun.actor.login) "Response provenance original build actor does not match the API."
Assert-True ([string]$provenance.original_build.triggering_actor -ceq [string]$buildRun.triggering_actor.login) "Response provenance original build triggering actor does not match the API."
Assert-True ([string]$provenance.original_build.display_title -ceq [string]$buildRun.display_title) "Response provenance original build display title does not match the API."
Assert-True ([string]$provenance.original_build.actor -ieq $maintainer) "Response provenance original build actor is not the trusted maintainer."
Assert-True ([string]$provenance.original_build.triggering_actor -ieq $maintainer) "Response provenance original build triggering actor is not the trusted maintainer."
Assert-True ([string]$provenance.original_build.sign_request_job_id -cmatch '^[1-9][0-9]*$') "Response provenance sign_request_job_id is not a positive numeric job id."
Assert-True ([string]$provenance.original_build.event -ceq 'workflow_dispatch') "Response provenance original build was not a manual dispatch."
Assert-True ([string]$provenance.original_build.branch -ceq 'main') "Response provenance original build was not from main."
Assert-True ([string]$provenance.original_build.conclusion -ceq 'success') "Response provenance original build did not succeed."

Assert-True ([string]$provenance.request.artifact_name -ceq $requestArtifactName) "Response provenance names a different request artifact."
Assert-True ([string]$provenance.request.artifact_id -ceq [string]$requestArtifact.id) "Response provenance request artifact id does not match the API."
Assert-True ([string]$provenance.request.artifact_digest -ceq [string]$requestArtifact.digest) "Response provenance request artifact digest does not match the API."
Assert-True ([string]$provenance.request.request_id -ceq $RequestSha256) "Response provenance request_id does not match request_sha256."
Assert-True ([string]$provenance.request.attestation_bundle -ceq 'request.attestation.jsonl') "Response provenance names an unexpected attestation bundle."
Assert-StrictTrue $provenance.request.attestation_verified "Response provenance does not prove request attestation verification."
Assert-Hex64 ([string]$provenance.request.attestation_bundle_sha256) 'response-provenance.request.attestation_bundle_sha256'
Assert-Hex64 ([string]$provenance.request.attestation_evidence_sha256) 'response-provenance.request.attestation_evidence_sha256'

Assert-True ([string]$provenance.response.run_id -ceq $ResponseRunId) "Response provenance names a different response run."
Assert-True ([string]$provenance.response.run_attempt -ceq '1') "Response provenance response run is not the first attempt."
Assert-True ([string]$provenance.response.workflow_ref -ceq "$repo/.github/workflows/release-sign-response.yml@refs/heads/main") "Response provenance workflow_ref is not the exact response workflow on main."
Assert-True ([string]$provenance.response.dispatch_sha -ceq $SourceCommit) "Response provenance dispatch SHA does not match the original build."
Assert-True ([string]$provenance.response.job -ceq 'response') "Response provenance job is not the response job."

Assert-True ([string]$provenance.unsigned.artifact_name -ceq "clipper-$tag-unsigned") "Response provenance names a different unsigned artifact."
Assert-True ([string]$provenance.unsigned.artifact_id -cmatch '^[1-9][0-9]*$') "Response provenance unsigned artifact id is not numeric."
Assert-Hex64 ([string]$provenance.unsigned.artifact_digest) 'response-provenance.unsigned.artifact_digest'

Assert-True ([string]$provenance.release.source_commit -ceq $SourceCommit) "Response provenance release source commit does not match."
Assert-True ([string]$provenance.release.version -ceq $Version) "Response provenance release version does not match."
Assert-True ([string]$provenance.release.mode -ceq $Mode) "Response provenance release mode does not match."
Assert-True ([string]$provenance.release.base_version -ceq $BaseVersion) "Response provenance release base version does not match."
Assert-True ([string]$provenance.release.release_tag -ceq $ReleaseTag) "Response provenance release tag does not match."
Assert-True ([string]$provenance.release.public_key -ceq $ExpectedPublicKey) "Response provenance public key does not match the pinned key."
Assert-Hex64 ([string]$provenance.release.plan_sha256) 'response-provenance.release.plan_sha256'
Assert-Hex64 ([string]$provenance.release.build_report_sha256) 'response-provenance.release.build_report_sha256'
Assert-True ([string]$provenance.release.checksums_name -ceq "SHA256SUMS-$Version.txt") "Response provenance names an unexpected checksum file."
Assert-True ([int64]$provenance.release.checksums_size -gt 0) "Response provenance checksum size is not positive."
Assert-Hex64 ([string]$provenance.release.checksums_sha256) 'response-provenance.release.checksums_sha256'
Assert-True ([string]$provenance.release.signature_file -ceq "SHA256SUMS-$Version.txt.sig") "Response provenance names an unexpected signature file."
Assert-Hex64 ([string]$provenance.release.signature_sha256) 'response-provenance.release.signature_sha256'

# ---------------------------------------------------------------------------
# The response now records the attestation environment, the protected
# environment rules and the approval deployment status it actually verified.
# Re-read that evidence, validate its exact schema and re-bind the structured
# provenance fields to it. A `verified` flag alone is not sufficient.
# ---------------------------------------------------------------------------
$attestationVerificationPath = Join-Path $ProvenanceRoot 'attestation-verification.json'
$environmentProtectionPath = Join-Path $ProvenanceRoot 'environment-protection.json'
$deploymentSelectionPath = Join-Path $ProvenanceRoot 'deployment-selection.json'
$deploymentProofPath = Join-Path $ProvenanceRoot 'deployment-proof.json'
$attestationVerification = Read-JsonFile $attestationVerificationPath
$environmentProtection = Read-JsonFile $environmentProtectionPath
$deploymentSelection = Read-JsonFile $deploymentSelectionPath
$deploymentProof = Read-JsonFile $deploymentProofPath

Assert-ExactFields $attestationVerification @(
    'schema', 'kind', 'repository', 'attestation_count', 'expected_environment',
    'deployment_environment', 'deployment_environment_oid',
    'deployment_environment_source', 'certificate_sha256', 'runner_environment',
    'source_repository_digest', 'build_signer_digest', 'source_repository_ref',
    'source_repository_uri', 'subject_alternative_name', 'build_signer_uri',
    'ok', 'verified_at_utc'
) 'attestation-verification.json'
Assert-True ([int]$attestationVerification.schema -eq 1) "Unsupported attestation verification schema."
Assert-True ([string]$attestationVerification.kind -ceq 'clipper-sign-request-attestation-verification') "Not an attestation verification record."
Assert-True ([string]$attestationVerification.repository -ceq $repo) "Attestation verification repository does not match."
Assert-True ([int]$attestationVerification.attestation_count -eq 1) "Attestation verification does not describe exactly one attestation."
Assert-True ([string]$attestationVerification.expected_environment -ceq 'clipper-release-sign-request') "Attestation expected environment is not the protected sign-request environment."
Assert-True ([string]$attestationVerification.deployment_environment -ceq 'clipper-release-sign-request') "Attestation certificate environment is not the protected sign-request environment."
Assert-Hex64 ([string]$attestationVerification.certificate_sha256) 'attestation-verification.certificate_sha256'
Assert-True ([string]$attestationVerification.deployment_environment_oid -ceq '1.3.6.1.4.1.57264.1.23') "Attestation certificate environment OID is not the Fulcio deployment environment extension."
Assert-True ([string]$attestationVerification.deployment_environment_source -ceq 'attestation.bundle.verificationMaterial.certificate.rawBytes') "Attestation certificate environment source is not the verified DER leaf."
# These optional certificate claims are checked only when the response carried
# them, matching the response validator exactly; the provenance fields below
# must still equal whatever evidence was recorded.
if ([string]$attestationVerification.runner_environment) {
    Assert-True ([string]$attestationVerification.runner_environment -ceq 'github-hosted') "Attestation certificate was not produced on a GitHub-hosted runner."
}
if ([string]$attestationVerification.source_repository_digest) {
    Assert-True ((([string]$attestationVerification.source_repository_digest) -replace '^sha256:', '') -ceq $SourceCommit) "Attestation source repository digest is not the trusted dispatch commit."
}
if ([string]$attestationVerification.build_signer_digest) {
    Assert-True ((([string]$attestationVerification.build_signer_digest) -replace '^sha256:', '') -ceq $SourceCommit) "Attestation build signer digest is not the trusted dispatch commit."
}
if ([string]$attestationVerification.source_repository_ref) {
    Assert-True ([string]$attestationVerification.source_repository_ref -ceq 'refs/heads/main') "Attestation source repository ref is not main."
}
if ([string]$attestationVerification.build_signer_uri) {
    Assert-True ([string]$attestationVerification.build_signer_uri -match '/\.github/workflows/release-future\.yml(?:@refs/heads/main)?$') "Attestation signer workflow is not release-future.yml on main."
}
if ([string]$attestationVerification.source_repository_uri) {
    Assert-True ((([string]$attestationVerification.source_repository_uri).TrimEnd('/')) -ceq 'https://github.com/hatermedia/clipper') "Attestation source repository URI is not hatermedia/clipper."
}
if ([string]$attestationVerification.subject_alternative_name) {
    Assert-True ([string]$attestationVerification.subject_alternative_name -match '/\.github/workflows/release-future\.yml(?:@refs/heads/main)?$') "Attestation subject alternative name is not the release-future workflow on main."
}
Assert-StrictTrue $attestationVerification.ok "Attestation certificate environment verification did not report ok."
Assert-StrictTrue $provenance.attestation.signature_verified "Response provenance does not prove the attestation signature."
Assert-StrictTrue $provenance.attestation.environment_verified "Response provenance does not prove the attestation environment."
Assert-True ([string]$provenance.attestation.deployment_environment -ceq [string]$attestationVerification.deployment_environment) "Response provenance attestation environment does not match the verified certificate environment."
Assert-True ([string]$provenance.attestation.certificate_sha256 -ceq [string]$attestationVerification.certificate_sha256) "Response provenance attestation certificate digest does not match the evidence."
Assert-True ([string]$provenance.attestation.runner_environment -ceq [string]$attestationVerification.runner_environment) "Response provenance attestation runner environment does not match the evidence."
Assert-True ([string]$provenance.attestation.source_repository_digest -ceq [string]$attestationVerification.source_repository_digest) "Response provenance attestation source digest does not match the evidence."
Assert-True ([string]$provenance.attestation.build_signer_digest -ceq [string]$attestationVerification.build_signer_digest) "Response provenance attestation signer digest does not match the evidence."
Assert-True ([string]$provenance.attestation.source_repository_ref -ceq [string]$attestationVerification.source_repository_ref) "Response provenance attestation source ref does not match the evidence."
Assert-Hex64 ([string]$provenance.attestation.evidence_sha256) 'response-provenance.attestation.evidence_sha256'
Assert-True ((Get-Sha256 $attestationVerificationPath) -ceq [string]$provenance.attestation.evidence_sha256) "The attestation verification evidence does not match the response provenance."

Assert-ExactFields $environmentProtection @(
    'schema', 'kind', 'repository', 'environment', 'required_reviewers',
    'prevent_self_review', 'can_admins_bypass', 'protected_branches',
    'custom_branch_policies', 'branch_policy_name', 'branch_policy_type',
    'protection_rule_types', 'ok', 'verified_at_utc'
) 'environment-protection.json'
Assert-True ([int]$environmentProtection.schema -eq 1) "Unsupported environment protection schema."
Assert-True ([string]$environmentProtection.kind -ceq 'clipper-sign-request-environment-protection') "Not an environment protection record."
Assert-True ([string]$environmentProtection.repository -ceq $repo) "Environment protection repository does not match."
Assert-True ([string]$environmentProtection.environment -ceq 'clipper-release-sign-request') "Environment protection is not for the protected sign-request environment."
Assert-True ([int]$environmentProtection.required_reviewers -eq 0) "Environment protection is not the branch-only single-maintainer policy: required reviewers must be exactly zero."
Assert-True ($environmentProtection.prevent_self_review -is [bool] -and $environmentProtection.prevent_self_review -eq $false) "Environment protection prevent_self_review must be exactly false when no reviewers are configured."
Assert-True ($environmentProtection.can_admins_bypass -is [bool] -and $environmentProtection.can_admins_bypass -eq $false) "Environment protection allows administrator bypass."
Assert-True ($environmentProtection.protected_branches -is [bool] -and $environmentProtection.protected_branches -eq $false) "Environment protection does not use the exact custom branch policy."
Assert-True ($environmentProtection.custom_branch_policies -is [bool] -and $environmentProtection.custom_branch_policies -eq $true) "Environment protection does not prove custom branch policies."
Assert-True ([string]$environmentProtection.branch_policy_name -ceq 'main') "Environment protection branch policy is not main."
Assert-True ([string]$environmentProtection.branch_policy_type -ceq 'branch') "Environment protection branch policy is not a branch policy."
$observedRuleTypes = @($environmentProtection.protection_rule_types)
$allowedRuleTypes = @('branch_policy', 'wait_timer')
Assert-True (@($observedRuleTypes | Where-Object { $allowedRuleTypes -notcontains $_ }).Count -eq 0) "Environment protection carries a non-tolerated protection rule: $($observedRuleTypes -join ', ')."
Assert-True (@($observedRuleTypes | Where-Object { $_ -ceq 'branch_policy' }).Count -le 1) "Environment protection carries more than one implicit branch_policy rule."
Assert-True (@($observedRuleTypes | Where-Object { $_ -ceq 'required_reviewers' }).Count -eq 0) "Environment protection carries a required_reviewers rule; the single-maintainer policy forbids it."
Assert-StrictTrue $environmentProtection.ok "Environment protection verification did not report ok."
Assert-StrictTrue $provenance.environment_protection.verified "Response provenance does not prove environment protection."
Assert-True ([string]$provenance.environment_protection.environment -ceq [string]$environmentProtection.environment) "Response provenance environment protection name does not match the evidence."
Assert-True ([int]$provenance.environment_protection.required_reviewers -eq [int]$environmentProtection.required_reviewers) "Response provenance required reviewer count does not match the evidence."
Assert-True ($provenance.environment_protection.prevent_self_review -is [bool] -and $provenance.environment_protection.prevent_self_review -eq $environmentProtection.prevent_self_review) "Response provenance self-review flag does not match the evidence."
Assert-True ($provenance.environment_protection.can_admins_bypass -is [bool] -and $provenance.environment_protection.can_admins_bypass -eq $environmentProtection.can_admins_bypass) "Response provenance administrator-bypass flag does not match the evidence."
Assert-True ([string]$provenance.environment_protection.branch_policy_name -ceq [string]$environmentProtection.branch_policy_name) "Response provenance branch policy name does not match the evidence."
Assert-True ([string]$provenance.environment_protection.branch_policy_type -ceq [string]$environmentProtection.branch_policy_type) "Response provenance branch policy type does not match the evidence."
Assert-True ((@($provenance.environment_protection.protection_rule_types) -join ',') -ceq (@($environmentProtection.protection_rule_types) -join ',')) "Response provenance protection rule types do not match the evidence."
Assert-Hex64 ([string]$provenance.environment_protection.evidence_sha256) 'response-provenance.environment_protection.evidence_sha256'
Assert-True ((Get-Sha256 $environmentProtectionPath) -ceq [string]$provenance.environment_protection.evidence_sha256) "The environment protection evidence does not match the response provenance."

Assert-ExactFields $deploymentSelection @(
    'schema', 'kind', 'repository', 'environment', 'source_commit', 'run_id',
    'job_id', 'deployment_id', 'deployment_ref', 'deployment_sha', 'ok',
    'verified_at_utc'
) 'deployment-selection.json'
Assert-True ([int]$deploymentSelection.schema -eq 1) "Unsupported deployment selection schema."
Assert-True ([string]$deploymentSelection.kind -ceq 'clipper-sign-request-deployment-selection') "Not a deployment selection record."
Assert-True ([string]$deploymentSelection.repository -ceq $repo) "Deployment selection repository does not match."
Assert-True ([string]$deploymentSelection.environment -ceq 'clipper-release-sign-request') "Deployment selection environment is not the protected sign-request environment."
Assert-True ([string]$deploymentSelection.source_commit -ceq $SourceCommit) "Deployment selection source commit is not the original build SHA."
Assert-True ([string]$deploymentSelection.run_id -ceq $BuildRunId) "Deployment selection run id is not the original build run."
Assert-True ([string]$deploymentSelection.job_id -ceq [string]$provenance.original_build.sign_request_job_id) "Deployment selection job id is not the protected sign-request job."
Assert-True ([string]$deploymentSelection.deployment_id -cmatch '^[1-9][0-9]*$') "Deployment selection id is not positive numeric."
Assert-True ($deploymentSelection.deployment_ref -cin @('main', 'refs/heads/main')) "Deployment selection ref is not main."
Assert-True ([string]$deploymentSelection.deployment_sha -ceq $SourceCommit) "Deployment selection SHA is not the original build SHA."
Assert-StrictTrue $deploymentSelection.ok "Deployment selection did not report ok."

Assert-ExactFields $deploymentProof @(
    'schema', 'kind', 'repository', 'environment', 'source_commit', 'run_id',
    'job_id', 'deployment_id', 'deployment_ref', 'status_id', 'status_state',
    'status_url', 'status_url_field', 'status_url_kind', 'ok',
    'verified_at_utc'
) 'deployment-proof.json'
Assert-True ([int]$deploymentProof.schema -eq 1) "Unsupported deployment proof schema."
Assert-True ([string]$deploymentProof.kind -ceq 'clipper-sign-request-deployment-proof') "Not a deployment proof record."
Assert-True ([string]$deploymentProof.repository -ceq $repo) "Deployment proof repository does not match."
Assert-True ([string]$deploymentProof.environment -ceq 'clipper-release-sign-request') "Deployment proof environment is not the protected sign-request environment."
Assert-True ([string]$deploymentProof.source_commit -ceq $SourceCommit) "Deployment proof source commit is not the original build SHA."
Assert-True ([string]$deploymentProof.run_id -ceq $BuildRunId) "Deployment proof run id is not the original build run."
Assert-True ([string]$deploymentProof.job_id -ceq [string]$provenance.original_build.sign_request_job_id) "Deployment proof job id is not the protected sign-request job."
Assert-True ([string]$deploymentProof.deployment_id -ceq [string]$deploymentSelection.deployment_id) "Deployment proof id does not match the selection."
Assert-True ([string]$deploymentProof.deployment_ref -ceq [string]$deploymentSelection.deployment_ref) "Deployment proof ref does not match the selection."
Assert-True ([string]$deploymentProof.status_id -cmatch '^[1-9][0-9]*$') "Deployment proof status id is not positive numeric."
Assert-True ([string]$deploymentProof.status_state -ceq 'success') "Deployment proof status is not success."
Assert-True ([string]$deploymentProof.status_url_field -cin @('log_url', 'target_url')) "Deployment proof uses an unexpected status URL field."
Assert-True ([string]$deploymentProof.status_url_kind -cin @('run', 'job')) "Deployment proof uses an unexpected status URL kind."
$expectedRunUrl = "https://github.com/$repo/actions/runs/$BuildRunId"
$expectedJobUrl = "$expectedRunUrl/job/$($provenance.original_build.sign_request_job_id)"
Assert-True ([string]$deploymentProof.status_url -ceq $expectedRunUrl -or [string]$deploymentProof.status_url -ceq $expectedJobUrl) "Deployment proof status URL is not the exact original run/job URL."
if ([string]$deploymentProof.status_url_kind -ceq 'job') {
    Assert-True ([string]$deploymentProof.status_url -ceq $expectedJobUrl) "Deployment proof job status URL is not the exact original job URL."
}
else {
    Assert-True ([string]$deploymentProof.status_url -ceq $expectedRunUrl) "Deployment proof run status URL is not the exact original run URL."
}
Assert-StrictTrue $deploymentProof.ok "Deployment status verification did not report ok."

Assert-StrictTrue $provenance.deployment.verified "Response provenance does not prove the approval deployment and success status."
Assert-True ([string]$provenance.deployment.environment -ceq [string]$deploymentProof.environment) "Response provenance deployment environment does not match the evidence."
Assert-True ([string]$provenance.deployment.ref -ceq [string]$deploymentProof.deployment_ref) "Response provenance deployment ref does not match the evidence."
Assert-True ([string]$provenance.deployment.source_commit -ceq [string]$deploymentProof.source_commit) "Response provenance deployment source commit does not match the evidence."
Assert-True ([string]$provenance.deployment.run_id -ceq [string]$deploymentProof.run_id) "Response provenance deployment run id does not match the evidence."
Assert-True ([string]$provenance.deployment.job_id -ceq [string]$deploymentProof.job_id) "Response provenance deployment job id does not match the evidence."
Assert-True ([string]$provenance.deployment.job_id -ceq [string]$provenance.original_build.sign_request_job_id) "Response provenance deployment job id is not the protected sign-request job."
Assert-True ([string]$provenance.deployment.deployment_id -ceq [string]$deploymentProof.deployment_id) "Response provenance deployment id does not match the evidence."
Assert-True ([string]$provenance.deployment.status_state -ceq [string]$deploymentProof.status_state) "Response provenance deployment status does not match the evidence."
Assert-True ([string]$provenance.deployment.status_url -ceq [string]$deploymentProof.status_url) "Response provenance deployment status URL does not match the evidence."
Assert-Hex64 ([string]$provenance.deployment.selection_sha256) 'response-provenance.deployment.selection_sha256'
Assert-Hex64 ([string]$provenance.deployment.proof_sha256) 'response-provenance.deployment.proof_sha256'
Assert-True ((Get-Sha256 $deploymentSelectionPath) -ceq [string]$provenance.deployment.selection_sha256) "The deployment selection evidence does not match the response provenance."
Assert-True ((Get-Sha256 $deploymentProofPath) -ceq [string]$provenance.deployment.proof_sha256) "The deployment proof evidence does not match the response provenance."

foreach ($name in @('static', 'packaged')) {
    $record = $provenance.qa.$name
    Assert-True ([string]$record.file -ceq "qa-$name-report.json") "Response provenance QA record '$name' names an unexpected file."
    Assert-Hex64 ([string]$record.sha256) "response-provenance.qa.$name.sha256"
    Assert-StrictTrue $record.present "Response provenance does not prove the $name QA report is present."
    Assert-StrictTrue $record.passed "Response provenance does not prove the $name QA report passed."
}

# The evidence the response collected must still be byte-identical here.
$attestationEvidencePath = Join-Path $ProvenanceRoot 'attestation-verify.json'
Assert-True (Test-Path -LiteralPath $attestationEvidencePath -PathType Leaf) "The verified attestation evidence is missing."
Assert-True ((Get-Sha256 $attestationEvidencePath) -ceq [string]$provenance.request.attestation_evidence_sha256) "The attestation evidence does not match the response provenance."

# ---------------------------------------------------------------------------
# The request artifact is the exact out-of-band request. Its bytes, checksums,
# attestation bundle and plan/build digests are re-derived, not trusted.
# ---------------------------------------------------------------------------
$requestJsonPath = Join-Path $RequestRoot 'request.json'
Assert-True ((Get-Sha256 $requestJsonPath) -ceq $RequestSha256) "request.json raw bytes do not match request_sha256."
$request = Read-JsonFile $requestJsonPath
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
Assert-True ([string]$request.source_commit -ceq $SourceCommit) "Request source_commit does not match."
Assert-True ([string]$request.workflow_path -cmatch '^(?:hatermedia/clipper/)?\.github/workflows/release-future\.yml(?:@refs/heads/main)?\z') "Request workflow_path is not the exact main release-future workflow."
Assert-True ([string]$request.run_id -ceq $BuildRunId) "Request run_id does not match build_run_id."
Assert-True ([string]$request.run_attempt -ceq '1') "Request run_attempt is not 1."
Assert-True ([string]$request.version -ceq $Version) "Request version does not match."
Assert-True ([string]$request.mode -ceq $Mode) "Request mode does not match."
Assert-True ([string]$request.release_tag -ceq $ReleaseTag) "Request release_tag does not match."
Assert-True ([string]$request.public_key -ceq $ExpectedPublicKey) "Request public_key does not match the pinned release key."
Assert-True ([string]$request.plan_sha256 -ceq [string]$provenance.release.plan_sha256) "Request plan digest does not match the response provenance."
Assert-True ([string]$request.build_report_sha256 -ceq [string]$provenance.release.build_report_sha256) "Request build report digest does not match the response provenance."
Assert-True ([string]$request.unsigned_artifact_id -ceq [string]$provenance.unsigned.artifact_id) "Request unsigned artifact id does not match the response provenance."
Assert-True ([string]$request.unsigned_artifact_digest -ceq [string]$provenance.unsigned.artifact_digest) "Request unsigned artifact digest does not match the response provenance."
Assert-True ([string]$request.checksums_name -ceq [string]$provenance.release.checksums_name) "Request checksum name does not match the response provenance."
Assert-True ([int64]$request.checksums_size -eq [int64]$provenance.release.checksums_size) "Request checksum size does not match the response provenance."
Assert-True ([string]$request.checksums_sha256 -ceq [string]$provenance.release.checksums_sha256) "Request checksum digest does not match the response provenance."

$requestEntries = @(Get-ChildItem -LiteralPath $RequestRoot -Force)
Assert-True (@($requestEntries | Where-Object { $_.PSIsContainer }).Count -eq 0) "The request artifact must contain files only, not directories."
$requestChecksumsPath = Join-Path $RequestRoot ([string]$request.checksums_name)
$requestBundlePath = Join-Path $RequestRoot ([string]$provenance.request.attestation_bundle)
Assert-True (Test-Path -LiteralPath $requestChecksumsPath -PathType Leaf) "The request checksum member is missing."
Assert-True (Test-Path -LiteralPath $requestBundlePath -PathType Leaf) "The request attestation bundle is missing."
Assert-True ((Get-Sha256 $requestChecksumsPath) -ceq [string]$request.checksums_sha256) "The request checksum member does not match checksums_sha256."
Assert-True ([int64](Get-Item -LiteralPath $requestChecksumsPath).Length -eq [int64]$request.checksums_size) "The request checksum member size does not match."
Assert-True ((Get-Sha256 $requestBundlePath) -ceq [string]$provenance.request.attestation_bundle_sha256) "The request attestation bundle does not match the response provenance."
$requestAllowed = @('request.json', [string]$request.checksums_name, [string]$provenance.request.attestation_bundle)
$requestActual = @($requestEntries | ForEach-Object { $_.Name })
$requestExtra = @($requestActual | Where-Object { $requestAllowed -notcontains $_ })
$requestMissing = @($requestAllowed | Where-Object { $requestActual -notcontains $_ })
Assert-True ($requestExtra.Count -eq 0) "The request artifact contains unexpected members: $($requestExtra -join ', ')"
Assert-True ($requestMissing.Count -eq 0) "The request artifact is missing members: $($requestMissing -join ', ')"

# ---------------------------------------------------------------------------
# The immutable plan, the signed evidence and both QA reports must describe the
# same release and the same signed bytes.
# ---------------------------------------------------------------------------
$plan = Read-JsonFile $planPath
$buildReport = Read-JsonFile $buildReportPath
$signingReport = Read-JsonFile $reportPath
$staticQa = Read-JsonFile $staticQaPath
$packagedQa = Read-JsonFile $packagedQaPath
$planSha = Get-Sha256 $planPath
$buildReportSha = Get-Sha256 $buildReportPath
$signingReportSha = Get-Sha256 $reportPath

Assert-ExactFields $plan @(
    'schema', 'kind', 'repository', 'source_commit', 'version',
    'release_tag', 'mode', 'base', 'public_key', 'release_notes',
    'main_dispatch_sha', 'workflow_ref', 'run_id', 'run_attempt',
    'planned_at_utc'
) 'release-plan.json'
Assert-ExactFields $buildReport @(
    'schema', 'kind', 'repository', 'source_commit', 'version', 'mode',
    'base_version', 'public_key', 'plan_sha256', 'signed', 'artifacts',
    'checksum_files', 'build_info', 'launcher', 'compact_stage',
    'built_at_utc'
) 'build-report.json'
Assert-ExactFields $signingReport @(
    'schema', 'kind', 'repository', 'source_commit', 'version', 'mode',
    'base_version', 'public_key', 'plan_sha256', 'build_report_sha256',
    'checksums_sha256', 'signature_sha256', 'signature_file',
    'key_interface', 'key_source', 'signed', 'signed_at_utc'
) 'signing-report.json'
Assert-True ([int]$signingReport.schema -eq 1) "Unsupported signing report schema."
Assert-True ([string]$signingReport.kind -ceq 'clipper-signing-report') "Not a signing report."
Assert-True ([string]$signingReport.repository -ceq $repo) "The signing report is for a different repository."
Assert-True ([string]$signingReport.key_interface -ceq 'detached-signature-import') "The signing report is not a detached signature import."
Assert-True ([string]$signingReport.key_source -ceq 'external-detached') "The signing report is not external-detached."
Assert-StrictTrue $signingReport.signed "The signing report does not claim a signature."

Assert-True ($planSha -ceq [string]$provenance.release.plan_sha256) "The signed plan does not match the response provenance plan digest."
Assert-True ($buildReportSha -ceq [string]$provenance.release.build_report_sha256) "The signed build report does not match the response provenance build digest."
Assert-True ($planSha -ceq [string]$request.plan_sha256) "The signed plan does not match the request plan digest."
Assert-True ($buildReportSha -ceq [string]$request.build_report_sha256) "The signed build report does not match the request build digest."
Assert-True ((Get-Sha256 $PlanArtifactPath) -ceq $planSha) "The signed release plan does not match the immutable release-plan artifact from the accepted build run."

$versionedSums = Join-Path $releaseDir "SHA256SUMS-$Version.txt"
$genericSums = Join-Path $releaseDir 'SHA256SUMS.txt'
$signaturePath = Join-Path $releaseDir ([string]$provenance.release.signature_file)
$checksumsSha = Get-Sha256 $versionedSums
$checksumsSize = [int64](Get-Item -LiteralPath $versionedSums).Length
Assert-True ($checksumsSha -ceq [string]$provenance.release.checksums_sha256) "The signed checksum file does not match the response provenance."
Assert-True ((Get-Sha256 $genericSums) -ceq $checksumsSha) "SHA256SUMS.txt and the versioned checksum file are not identical."
Assert-True ($checksumsSha -ceq (Get-Sha256 $requestChecksumsPath)) "The signed checksum bytes do not match the exact request checksum bytes."
Assert-True ($checksumsSize -eq [int64]$request.checksums_size) "The signed checksum size does not match the exact request checksum size."
Assert-True ([string]$signingReport.checksums_sha256 -ceq $checksumsSha) "The signing report does not bind the signed checksum bytes."
Assert-True ((Get-Sha256 $signaturePath) -ceq [string]$provenance.release.signature_sha256) "The signature file does not match the response provenance."
Assert-True ([string]$signingReport.signature_sha256 -ceq [string]$provenance.release.signature_sha256) "The signature file does not match the signing report."
Assert-True ([string]$signingReport.signature_file -ceq [string]$provenance.release.signature_file) "The signing report names an unexpected signature file."

Assert-PlanMatchesInputs -Plan $plan
Assert-SourceTree `
    -SourceRoot $SourceRoot `
    -SourceCommit $SourceCommit `
    -Version $Version `
    -Mode $Mode `
    -ExpectedPublicKey $ExpectedPublicKey
Assert-True ((Get-EnvValue 'GITHUB_SHA').ToLowerInvariant() -ceq $SourceCommit) "SourceCommit must equal the trusted dispatch commit GITHUB_SHA."
Assert-True ([string]$plan.source_commit -ceq $SourceCommit) "The signed artifact was built from a different source commit."
Assert-True ([string]$plan.main_dispatch_sha -ceq $SourceCommit) "The signed plan was not dispatched from the exact source commit."
Assert-True ([string]$plan.version -ceq $Version) "The signed artifact has a different version."
Assert-True ([string]$plan.mode -ceq $Mode) "The signed artifact has a different mode."
Assert-True ([string]$plan.release_tag -ceq $ReleaseTag) "The signed artifact has a different release tag."
Assert-True ([string]$plan.public_key -ceq $ExpectedPublicKey) "The signed artifact has a different pinned key."
Assert-True ([string]$plan.workflow_ref -ceq "$repo/.github/workflows/release-future.yml@refs/heads/main") "The signed plan was not produced by release-future on main."
Assert-True ([string]$plan.run_id -ceq $BuildRunId) "The signed artifact was produced by run '$($plan.run_id)', not the original build run '$BuildRunId'."
Assert-True ([string]$plan.run_attempt -ceq '1') "The signed plan is not from the first attempt."

Assert-True ([string]$provenance.release.plan_sha256 -ceq $planSha) "The response provenance plan digest does not match the signed plan."
Assert-True ([string]$provenance.release.build_report_sha256 -ceq $buildReportSha) "The response provenance build digest does not match the signed build report."
Assert-True ([string]$provenance.release.signature_sha256 -ceq [string]$signingReport.signature_sha256) "The response provenance signature digest does not match the signing report."

Assert-True ([string]$staticQa.kind -ceq 'clipper-signed-static-qa') "Not a signed static QA report."
Assert-StrictTrue $staticQa.passed "Signed static QA did not pass."
Assert-True ([string]$staticQa.source_commit -ceq $SourceCommit) "Signed static QA is for a different source commit."
Assert-True ([string]$staticQa.version -ceq $Version) "Signed static QA is for a different version."
Assert-True ([string]$staticQa.mode -ceq $Mode) "Signed static QA is for a different mode."
Assert-True ([string]$staticQa.release_tag -ceq $ReleaseTag) "Signed static QA is for a different release tag."
Assert-True ([string]$staticQa.plan_sha256 -ceq $planSha) "Signed static QA is not bound to this plan."
Assert-True ([string]$staticQa.build_report_sha256 -ceq $buildReportSha) "Signed static QA is not bound to this build."
Assert-True ([string]$staticQa.signing_report_sha256 -ceq $signingReportSha) "Signed static QA is not bound to this signature."
Assert-True ((Get-Sha256 $staticQaPath) -ceq [string]$provenance.qa.static.sha256) "The static QA report does not match the response provenance."

Assert-True ([string]$packagedQa.kind -ceq 'clipper-packaged-qa') "No packaged QA report is present; publication stays blocked."
Assert-StrictTrue $packagedQa.passed "Packaged QA did not pass; publication stays blocked."
Assert-True ([string]$packagedQa.repository -ceq $repo) "Packaged QA report is for a different repository."
Assert-True ([string]$packagedQa.source_commit -ceq $SourceCommit) "Packaged QA is for a different source commit."
Assert-True ([string]$packagedQa.version -ceq $Version) "Packaged QA is for a different version."
Assert-True ([string]$packagedQa.mode -ceq $Mode) "Packaged QA is for a different mode."
Assert-True ([string]$packagedQa.release_tag -ceq $ReleaseTag) "Packaged QA is for a different release tag."
Assert-True ([string]$packagedQa.public_key -ceq $ExpectedPublicKey) "Packaged QA was measured against a different pinned key."
Assert-True ((Get-Sha256 $packagedQaPath) -ceq [string]$provenance.qa.packaged.sha256) "The packaged QA report does not match the response provenance."

# Every mode must carry the full packaged proof, including launcher/portable
# parity and user sentinels, not only the install/smoke/uninstall subset.
$fullPackagedChecks = @(
    'install',
    'smoke_test',
    'uninstall',
    'payload_parity',
    'launcher_parity',
    'portable_parity',
    'sentinels_preserved'
)
foreach ($check in $fullPackagedChecks) {
    Assert-PackagedCheck -Report $packagedQa -Name $check
}

# Compact publication additionally needs the runtime proof that static checks
# cannot substitute for.  A missing or non-true field blocks publication even
# when the full-only checks passed.
if ($Mode -ceq 'compact') {
    foreach ($check in @(
        'base_authenticated',
        'compact_runtime',
        'compact_apply_relaunch',
        'automatic_full_fallback',
        'fallback_once',
        'fallback_no_manual_restart'
    )) {
        Assert-PackagedCheck -Report $packagedQa -Name $check
    }
    Assert-True ([string]$packagedQa.base_version -ceq $BaseVersion) "Packaged QA authenticated a different compact base version."
    Assert-True ([string]$packagedQa.base_version -ceq [string]$plan.base.version) "Packaged QA base version does not match the signed plan."

    # Every base pin that the immutable plan carries must be reproduced exactly.
    # The plan schema (resolve-release-plan.ps1) carries version, release_tag,
    # manifest, checksums, signature and portable pins; it has no installer pin.
    Assert-True ([string]$packagedQa.base_manifest_sha256 -ceq [string]$plan.base.manifest_sha256) "Packaged QA base manifest pin does not match the signed plan."
    Assert-True ([string]$packagedQa.base_checksums_sha256 -ceq [string]$plan.base.checksums_sha256) "Packaged QA base checksums pin does not match the signed plan."
    Assert-True ([string]$packagedQa.base_signature_sha256 -ceq [string]$plan.base.signature_sha256) "Packaged QA base signature pin does not match the signed plan."
    Assert-True ([string]$packagedQa.base_portable_sha256 -ceq [string]$plan.base.portable_sha256) "Packaged QA base portable pin does not match the signed plan."

    # The plan does not pin the base installer digest.  Join it to the exact
    # base-authentication evidence written while verify_base_assets.py parsed
    # the signed base checksums: that report records the installer digest it
    # checked against the authenticated sums.  Its four plan-pinned inputs are
    # re-checked here, and its installer digest must equal the packaged report.
    # Publication does not re-download the base sums (they are not in the signed
    # target bundle), so this is a QA-evidence join, not an independent hash.
    Assert-Hex64 ([string]$packagedQa.base_installer_sha256) 'Packaged QA base_installer_sha256'
    $baseAuth = Read-JsonFile (Join-Path $QaDir 'base-authenticate.json')
    Assert-StrictTrue $baseAuth.ok "Compact base authentication did not report ok."
    Assert-StrictTrue $baseAuth.authenticated "Compact base checksums were not authenticated."
    Assert-True ([string]$baseAuth.base_version -ceq $BaseVersion) "Compact base authentication is for a different base version."
    Assert-True ([string]$baseAuth.manifest_sha256 -ceq [string]$plan.base.manifest_sha256) "Compact base authentication manifest pin does not match the signed plan."
    Assert-True ([string]$baseAuth.checksums_sha256 -ceq [string]$plan.base.checksums_sha256) "Compact base authentication checksums pin does not match the signed plan."
    Assert-True ([string]$baseAuth.signature_sha256 -ceq [string]$plan.base.signature_sha256) "Compact base authentication signature pin does not match the signed plan."
    Assert-True ([string]$baseAuth.portable_sha256 -ceq [string]$plan.base.portable_sha256) "Compact base authentication portable pin does not match the signed plan."
    Assert-True ([string]$baseAuth.installer_sha256 -ceq [string]$packagedQa.base_installer_sha256) "Packaged QA base installer digest does not match the authenticated base evidence."
}
else {
    Assert-True (-not [string]$packagedQa.base_version) "Full-only packaged QA must not claim a compact base version."
}

# Re-run the signed-artifact gate on this runner before any remote write.
$reverifyDir = Join-Path $OutDir 'reverify'
& (Join-Path $PSScriptRoot 'verify-signed-release.ps1') `
    -SignedRoot $SignedRoot `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -ExpectedPublicKey $ExpectedPublicKey `
    -SourceRoot $SourceRoot `
    -OutDir $reverifyDir `
    -PlanSha256 $planSha `
    -BuildReportSha256 $buildReportSha `
    -SigningReportSha256 $signingReportSha
Assert-True ($LASTEXITCODE -eq 0) "The signed-artifact gate failed on the publication runner."

$tarballNames = @(Get-PinnedTarballNames $SourceRoot)
$artifactRecords = Assert-ReleaseChecksumSet `
    -ReleaseDir $releaseDir `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -TarballNames $tarballNames

$installer = "ClipperSetup-$Version.exe"
$portable = "clipper-$Version-windows-x64-native.zip"
Assert-True ([string]$packagedQa.installer_sha256 -ceq $artifactRecords[$installer].sha256) "Packaged QA installer hash does not match the signed artifact."
Assert-True ([string]$packagedQa.portable_sha256 -ceq $artifactRecords[$portable].sha256) "Packaged QA portable hash does not match the signed artifact."

# The packaged report is written by the unprivileged QA job, not by the release
# key.  It must nevertheless carry the exact signed-envelope digests.  These are
# required (not optional): a report that omits or rewrites them cannot pass.
$envelopeBindings = [ordered]@{
    plan_sha256           = $planSha
    build_report_sha256   = $buildReportSha
    signing_report_sha256 = $signingReportSha
}
foreach ($field in $envelopeBindings.Keys) {
    $property = $packagedQa.PSObject.Properties[$field]
    Assert-True ($null -ne $property) "Packaged QA report is missing the signed-envelope binding '$field'."
    Assert-True ([string]$property.Value -ceq $envelopeBindings[$field]) "Packaged QA report '$field' is not bound to the exact signed envelope."
}

# Target manifest/payload/envelope evidence must also describe the exact signed
# bytes, not merely a matching version string.
Assert-True ([string]$packagedQa.manifest_sha256 -ceq $artifactRecords["ClipperManifest-$Version.json"].sha256) "Packaged QA target manifest digest does not match the signed artifact."
if ($Mode -ceq 'compact') {
    # The signed target bundle does carry the base manifest.  Bind the actual
    # signed bytes to the immutable plan base pin here, independently of the
    # QA report.
    Assert-True ($artifactRecords["ClipperManifest-$BaseVersion.json"].sha256 -ceq [string]$plan.base.manifest_sha256) "The signed base manifest does not match the signed plan base pin."
    Assert-True ([string]$packagedQa.payload_sha256 -ceq $artifactRecords["ClipperPayload-$Version.zip"].sha256) "Packaged QA compact payload digest does not match the signed artifact."
    Assert-True ([string]$packagedQa.envelope_sha256 -ceq $artifactRecords["ClipperPayload-$Version.json"].sha256) "Packaged QA compact envelope digest does not match the signed artifact."
}

# The response recorded every signed output it uploaded.  The published bundle
# must contain exactly that set, with those exact digests and sizes, and must
# additionally be exactly the signed artifact set plus its checksum files.
$actualOutputs = [ordered]@{}
foreach ($file in @(Get-ChildItem -LiteralPath $releaseDir -Recurse -File | Sort-Object FullName)) {
    $relative = $file.FullName.Substring($releaseDir.Length).TrimStart([char[]]@('\', '/')).Replace('\', '/')
    $actualOutputs[$relative] = [ordered]@{
        sha256 = (Get-Sha256 $file.FullName)
        bytes  = [int64]$file.Length
    }
}
$expectedOutputNames = [System.Collections.Generic.List[string]]::new()
foreach ($name in $artifactRecords.Keys) {
    if ($tarballNames -contains $name) { $expectedOutputNames.Add("ffmpeg-source/$name") }
    else { $expectedOutputNames.Add($name) }
}
foreach ($name in @("SHA256SUMS-$Version.txt", 'SHA256SUMS.txt', "SHA256SUMS-$Version.txt.sig")) {
    $expectedOutputNames.Add($name)
}
$expectedOutputs = @($expectedOutputNames | Sort-Object)
$actualOutputNames = @($actualOutputs.Keys | Sort-Object)
Assert-True (($expectedOutputs -join "`n") -ceq ($actualOutputNames -join "`n")) "The signed release directory is not exactly the expected signed artifact set.`nExpected: $($expectedOutputs -join ', ')`nActual: $($actualOutputNames -join ', ')"
$claimedOutputNames = @($provenance.signed_outputs.PSObject.Properties.Name | Sort-Object)
Assert-True (($claimedOutputNames -join "`n") -ceq ($actualOutputNames -join "`n")) "The response provenance signed outputs do not name exactly the signed artifact set.`nProvenance: $($claimedOutputNames -join ', ')`nActual: $($actualOutputNames -join ', ')"
foreach ($name in $actualOutputNames) {
    $claimed = $provenance.signed_outputs.PSObject.Properties[$name]
    Assert-True ($null -ne $claimed) "Response provenance has no record for signed output '$name'."
    Assert-ExactFields $claimed.Value @('sha256', 'bytes') "response-provenance.signed_outputs.$name"
    Assert-True ([string]$claimed.Value.sha256 -ceq [string]$actualOutputs[$name].sha256) "Response provenance digest for '$name' does not match the signed output."
    Assert-True ([int64]$claimed.Value.bytes -eq [int64]$actualOutputs[$name].bytes) "Response provenance size for '$name' does not match the signed output."
}

foreach ($file in @(Get-ChildItem -LiteralPath $SignedRoot -Recurse -File)) {
    Assert-True ($file.Name -notmatch '\.(key|pem|pfx)$') "A private-key-like file is inside the signed bundle: $($file.FullName)"
}

# The tag must already exist and still resolve to the exact source commit.
function Assert-RemoteTagCommit {
    $refRaw = (& gh api "repos/$repo/git/ref/tags/$ReleaseTag" 2>$null | Out-String).Trim()
    Assert-True ($LASTEXITCODE -eq 0 -and [bool]$refRaw) "Could not read the remote tag $ReleaseTag."
    $ref = $refRaw | ConvertFrom-Json
    $tagSha = [string]$ref.object.sha
    if ([string]$ref.object.type -ceq 'tag') {
        $tagRaw = (& gh api "repos/$repo/git/tags/$tagSha" 2>$null | Out-String).Trim()
        Assert-True ($LASTEXITCODE -eq 0 -and [bool]$tagRaw) "Could not peel the annotated tag $ReleaseTag."
        $tagSha = [string](($tagRaw | ConvertFrom-Json).object.sha)
    }
    Assert-True ($tagSha -ceq $SourceCommit) "Remote tag $ReleaseTag resolves to $tagSha, not $SourceCommit. Refusing to publish."
}
Assert-RemoteTagCommit

# A release may not already exist. 404 is the only accepted "missing" signal.
$releaseRaw = (& gh api --include "repos/$repo/releases/tags/$ReleaseTag" 2>&1 | Out-String)
$releaseStatus = $null
foreach ($line in ($releaseRaw -split "`n")) {
    $match = [regex]::Match($line.Trim(), '^HTTP/\S+\s+(\d{3})')
    if ($match.Success) { $releaseStatus = [int]$match.Groups[1].Value; break }
}
Assert-True ($null -ne $releaseStatus) "Could not determine whether release $ReleaseTag already exists."
Assert-True ($releaseStatus -eq 404) "Release $ReleaseTag already exists (HTTP $releaseStatus); refusing to overwrite it."

$allDigests = @{}
foreach ($name in $artifactRecords.Keys) { $allDigests[$name] = $artifactRecords[$name].sha256 }
$assetPaths = @()
foreach ($name in ($artifactRecords.Keys | Sort-Object)) {
    $path = if ($tarballNames -contains $name) {
        Join-Path (Join-Path $releaseDir 'ffmpeg-source') $name
    } else {
        Join-Path $releaseDir $name
    }
    Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Release asset is missing: $name"
    Assert-True ((Get-Sha256 $path) -ceq $artifactRecords[$name].sha256) "Release asset changed before upload: $name"
    $assetPaths += $path
}
$checksumAssets = [ordered]@{
    "SHA256SUMS-$Version.txt" = [string]$signingReport.checksums_sha256
    'SHA256SUMS.txt'          = [string]$signingReport.checksums_sha256
    "SHA256SUMS-$Version.txt.sig" = [string]$signingReport.signature_sha256
}
foreach ($name in $checksumAssets.Keys) {
    $path = Join-Path $releaseDir $name
    Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Release checksum asset is missing: $name"
    Assert-True ((Get-Sha256 $path) -ceq $checksumAssets[$name]) "Release checksum asset does not match the signing report: $name"
    $allDigests[$name] = $checksumAssets[$name]
    $assetPaths += $path
}

$notes = Join-Path $SourceRoot "docs\RELEASE_NOTES_v$Version.md"
if (-not (Test-Path -LiteralPath $notes -PathType Leaf)) {
    $notes = Join-Path $SourceRoot "docs\RELEASE_NOTES_$Version.md"
}

$ghArgs = @(
    'release', 'create', $ReleaseTag,
    '--repo', $repo,
    '--draft',
    '--verify-tag',
    '--title', "Clipper $ReleaseTag"
)
if (Test-Path -LiteralPath $notes -PathType Leaf) {
    $ghArgs += @('--notes-file', $notes)
}
else {
    $ghArgs += '--generate-notes'
}
$ghArgs += $assetPaths

Write-Host "Creating a draft release $ReleaseTag with $($assetPaths.Count) assets."
$strict = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& gh @ghArgs
$createCode = $LASTEXITCODE
$ErrorActionPreference = $strict
Assert-True ($createCode -eq 0) "gh release create --draft failed ($createCode)."

# Verify the uploaded draft assets byte-for-byte before making anything public.
$verifyDir = Join-Path $OutDir 'draft-assets'
New-Item -ItemType Directory -Force $verifyDir | Out-Null
& gh release download $ReleaseTag --repo $repo --dir $verifyDir --pattern '*'
Assert-True ($LASTEXITCODE -eq 0) "Could not download the draft assets for verification ($LASTEXITCODE)."

$downloaded = @(Get-ChildItem -LiteralPath $verifyDir -Recurse -File)
$expectedNames = @($assetPaths | ForEach-Object { Split-Path -Leaf $_ } | Sort-Object)
$downloadedNames = @($downloaded | ForEach-Object { $_.Name } | Sort-Object)
Assert-True (($expectedNames -join "`n") -ceq ($downloadedNames -join "`n")) "The draft asset set does not match the signed asset set."
foreach ($file in $downloaded) {
    Assert-True ($allDigests.ContainsKey($file.Name)) "Unexpected draft asset: $($file.Name)"
    Assert-True ((Get-Sha256 $file.FullName) -ceq $allDigests[$file.Name]) "Draft asset digest mismatch: $($file.Name)"
}

# Re-check the immutable tag immediately before clearing the draft flag.
Assert-RemoteTagCommit
& gh release edit $ReleaseTag --repo $repo --draft=false --latest
Assert-True ($LASTEXITCODE -eq 0) "Could not publish the verified draft ($LASTEXITCODE)."

$published = (& gh release view $ReleaseTag --repo $repo --json isDraft,isPrerelease,tagName,url | Out-String).Trim()
Assert-True ($LASTEXITCODE -eq 0 -and [bool]$published) "Could not read back the published release."
$publishedJson = $published | ConvertFrom-Json
Assert-True ($publishedJson.isDraft -eq $false) "Release $ReleaseTag is still a draft."
Assert-True ($publishedJson.isPrerelease -eq $false) "Release $ReleaseTag is a prerelease."
Assert-True ([string]$publishedJson.tagName -ceq $ReleaseTag) "Published release has an unexpected tag."

$report = [ordered]@{
    schema                   = 1
    kind                     = 'clipper-publication-report'
    repository               = $repo
    source_commit            = $SourceCommit
    version                  = $Version
    mode                     = $Mode
    release_tag              = $ReleaseTag
    public_key               = $ExpectedPublicKey
    build_run_id             = $BuildRunId
    response_run_id          = $ResponseRunId
    request_sha256           = $RequestSha256
    request_artifact_id      = [string]$requestArtifact.id
    request_artifact_digest  = [string]$requestArtifact.digest
    provenance_sha256        = Get-Sha256 $ProvenancePath
    plan_sha256              = $planSha
    build_report_sha256      = $buildReportSha
    signing_report_sha256    = $signingReportSha
    checksums_sha256         = $checksumsSha
    signature_sha256         = [string]$signingReport.signature_sha256
    asset_count              = $assetPaths.Count
    public_url               = [string]$publishedJson.url
    published_at_utc         = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
}
Write-JsonFile (Join-Path $OutDir 'publish-report.json') $report
Write-Host "Published $ReleaseTag from response run $ResponseRunId (original build run $BuildRunId) with $($assetPaths.Count) verified assets."
exit 0
