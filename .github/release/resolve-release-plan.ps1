# Validate a future manual release request against one exact main commit.
#
# The plan is the single source of truth for the rest of the run: exact source
# commit, version, release tag, mode, and (for compact mode) immutable base
# asset pins. It contains no credentials and is uploaded as evidence.

param(
    [string]$OutDir = (Join-Path $env:RUNNER_TEMP 'release-plan')
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -ForbidSigningKey

$sourceCommit = (Get-EnvValue 'INPUT_SOURCE_COMMIT').ToLowerInvariant()
$version = Get-EnvValue 'INPUT_VERSION'
$mode = Get-EnvValue 'INPUT_MODE'
$releaseTag = Get-EnvValue 'INPUT_RELEASE_TAG'
$expectedKey = (Get-EnvValue 'EXPECTED_PUBLIC_KEY').ToLowerInvariant()

Assert-FullCommit $sourceCommit 'INPUT_SOURCE_COMMIT'
Assert-True ($version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "INPUT_VERSION must be MAJOR.MINOR.PATCH, not '$version'."
Assert-True ($mode -cin @('full-only', 'compact')) "INPUT_MODE must be full-only or compact, not '$mode'."
Assert-True ($releaseTag -ceq "v$version") "INPUT_RELEASE_TAG must be exactly v$version, not '$releaseTag'."
Assert-Hex64 $expectedKey 'EXPECTED_PUBLIC_KEY'

Assert-SourceTree `
    -SourceRoot $env:GITHUB_WORKSPACE `
    -SourceCommit $sourceCommit `
    -Version $version `
    -Mode $mode `
    -ExpectedPublicKey $expectedKey

$notesRelative = "docs/RELEASE_NOTES_v$version.md"
if (-not (Test-Path -LiteralPath (Join-Path $env:GITHUB_WORKSPACE $notesRelative) -PathType Leaf)) {
    $notesRelative = "docs/RELEASE_NOTES_$version.md"
}

$base = $null
if ($mode -ceq 'compact') {
    $baseVersion = Get-EnvValue 'INPUT_BASE_VERSION'
    $baseTag = Get-EnvValue 'INPUT_BASE_RELEASE_TAG'
    Assert-True ($baseVersion -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "compact mode requires INPUT_BASE_VERSION as MAJOR.MINOR.PATCH."
    Assert-True ($baseTag -ceq "v$baseVersion") "INPUT_BASE_RELEASE_TAG must be v$baseVersion."
    Assert-True ([version]$baseVersion -lt [version]$version) "The compact base $baseVersion must be older than $version."

    $basePins = [ordered]@{
        version          = $baseVersion
        release_tag      = $baseTag
        manifest_sha256  = (Get-EnvValue 'INPUT_BASE_MANIFEST_SHA256').ToLowerInvariant()
        checksums_sha256 = (Get-EnvValue 'INPUT_BASE_CHECKSUMS_SHA256').ToLowerInvariant()
        signature_sha256 = (Get-EnvValue 'INPUT_BASE_SIGNATURE_SHA256').ToLowerInvariant()
        portable_sha256  = (Get-EnvValue 'INPUT_BASE_PORTABLE_SHA256').ToLowerInvariant()
    }
    foreach ($name in @('manifest_sha256', 'checksums_sha256', 'signature_sha256', 'portable_sha256')) {
        Assert-Hex64 $basePins[$name] "INPUT_BASE_$($name.ToUpperInvariant())"
    }
    $base = $basePins
}
else {
    foreach ($name in @(
        'INPUT_BASE_VERSION',
        'INPUT_BASE_RELEASE_TAG',
        'INPUT_BASE_MANIFEST_SHA256',
        'INPUT_BASE_CHECKSUMS_SHA256',
        'INPUT_BASE_SIGNATURE_SHA256',
        'INPUT_BASE_PORTABLE_SHA256'
    )) {
        Assert-True (-not (Get-EnvValue $name)) "full-only mode must leave $name empty."
    }
}

$plan = [ordered]@{
    schema             = 1
    kind               = 'clipper-release-plan'
    repository         = $script:ExpectedRepository
    source_commit      = $sourceCommit
    version            = $version
    release_tag        = $releaseTag
    mode               = $mode
    base               = $base
    public_key         = $expectedKey
    release_notes      = $notesRelative
    main_dispatch_sha  = (Get-EnvValue 'GITHUB_SHA').ToLowerInvariant()
    workflow_ref       = (Get-EnvValue 'GITHUB_WORKFLOW_REF')
    run_id             = (Get-EnvValue 'GITHUB_RUN_ID')
    run_attempt        = (Get-EnvValue 'GITHUB_RUN_ATTEMPT')
    planned_at_utc     = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
}

New-Item -ItemType Directory -Force $OutDir | Out-Null
$planPath = Join-Path $OutDir 'release-plan.json'
Write-JsonFile $planPath $plan
$planSha = Get-Sha256 $planPath

$baseVersionOut = if ($base) { [string]$base.version } else { '' }
Add-Content -Path $env:GITHUB_OUTPUT -Value "source_commit=$sourceCommit"
Add-Content -Path $env:GITHUB_OUTPUT -Value "version=$version"
Add-Content -Path $env:GITHUB_OUTPUT -Value "mode=$mode"
Add-Content -Path $env:GITHUB_OUTPUT -Value "release_tag=$releaseTag"
Add-Content -Path $env:GITHUB_OUTPUT -Value "base_version=$baseVersionOut"
Add-Content -Path $env:GITHUB_OUTPUT -Value "plan_sha256=$planSha"

Write-Host "Release plan accepted: Clipper $version ($mode) from $sourceCommit; plan sha256 $planSha"
if ($base) {
    Write-Host "Compact base: $($base.release_tag) with manifest $($base.manifest_sha256)"
}
exit 0
