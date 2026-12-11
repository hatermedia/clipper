# Re-validate the uploaded release plan inside a later job.
#
# Every job re-checks the exact source commit and every input pin instead of
# trusting an earlier job or an artifact it did not authenticate.

param(
    [string]$PlanPath = '',
    [string]$ExpectedPlanSha256 = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

if (-not $PlanPath) { $PlanPath = Join-Path $env:RUNNER_TEMP 'release-plan\release-plan.json' }
if (-not $ExpectedPlanSha256) { $ExpectedPlanSha256 = Get-EnvValue 'EXPECTED_PLAN_SHA256' }

Assert-ReleaseContext -ForbidSigningKey
Assert-Hex64 $ExpectedPlanSha256 'EXPECTED_PLAN_SHA256'

$actualPlanSha = Get-Sha256 $PlanPath
Assert-True ($actualPlanSha -ceq $ExpectedPlanSha256) "release-plan.json does not match the plan hash produced by the plan job."

$plan = Read-JsonFile $PlanPath
Assert-PlanMatchesInputs -Plan $plan

$sourceCommit = [string]$plan.source_commit
$version = [string]$plan.version
$mode = [string]$plan.mode
$expectedKey = [string]$plan.public_key

Assert-SourceTree `
    -SourceRoot $env:GITHUB_WORKSPACE `
    -SourceCommit $sourceCommit `
    -Version $version `
    -Mode $mode `
    -ExpectedPublicKey $expectedKey

$notes = Join-Path $env:GITHUB_WORKSPACE ([string]$plan.release_notes)
Assert-True (Test-Path -LiteralPath $notes -PathType Leaf) "Release notes recorded in the plan are missing: $($plan.release_notes)"

Write-Host "Plan verified: Clipper $version ($mode) from $sourceCommit; plan sha256 $actualPlanSha"
exit 0
