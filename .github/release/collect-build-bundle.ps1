# Collect one unsigned release build into an authenticated upload layout.
#
# Input layout is the exact release directory produced by the existing
# packaging scripts. Output layout:
#
#   <OutDir>/release/    every file that will be signed and published
#   <OutDir>/evidence/   plan, build report, logs, launcher metadata
#
# This script never signs and refuses to run if a signature already exists.

param(
    [Parameter(Mandatory = $true)][string]$RepoRoot,
    [Parameter(Mandatory = $true)][string]$ReleaseDir,
    [Parameter(Mandatory = $true)][string]$EvidenceDir,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [Parameter(Mandatory = $true)][string]$PlanPath,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$PlanSha256
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -ForbidSigningKey
Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Invalid version '$Version'."
Assert-True ($Mode -cin @('full-only', 'compact')) "Invalid mode '$Mode'."
Assert-FullCommit $SourceCommit 'SourceCommit'
Assert-Hex64 $PlanSha256 'PlanSha256'
if ($Mode -ceq 'compact') { Assert-True ($BaseVersion -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "compact mode needs BaseVersion." }

$releaseDir = (Resolve-Path -LiteralPath $ReleaseDir).Path
$outRoot = $OutDir
if (Test-Path -LiteralPath $outRoot) { Remove-Item -Recurse -Force $outRoot }
New-Item -ItemType Directory -Force $outRoot | Out-Null
$outRelease = Join-Path $outRoot 'release'
$outEvidence = Join-Path $outRoot 'evidence'
New-Item -ItemType Directory -Force $outRelease | Out-Null
New-Item -ItemType Directory -Force $outEvidence | Out-Null

# No unsigned build may carry a signature. Signing is a separate protected job.
$staleSigs = @(Get-ChildItem -LiteralPath $releaseDir -Recurse -File -Filter '*.sig')
Assert-True ($staleSigs.Count -eq 0) "The build produced a signature; it must be unsigned: $($staleSigs[0].FullName)"

# The source manifest is the single authority for the GPL corresponding-source
# tarballs.
$tarballNames = @(Get-PinnedTarballNames $RepoRoot)
$expectedNames = @(
    Get-ExpectedArtifactNames -Version $Version -Mode $Mode -BaseVersion $BaseVersion -TarballNames $tarballNames
)
$artifactRecords = Assert-ReleaseChecksumSet `
    -ReleaseDir $releaseDir `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -TarballNames $tarballNames

# Fail closed on unexpected files: only the signed artifact set, the two
# checksum files, and the pinned GPL sources may be uploaded.
$allowedRoot = @(
    $expectedNames | Where-Object { $tarballNames -notcontains $_ }
) + @("SHA256SUMS-$Version.txt", 'SHA256SUMS.txt')
$actualRoot = @(Get-ChildItem -LiteralPath $releaseDir -File | ForEach-Object { $_.Name })
$unexpectedRoot = @($actualRoot | Where-Object { $allowedRoot -notcontains $_ })
Assert-True ($unexpectedRoot.Count -eq 0) "Unexpected file(s) in the release directory: $($unexpectedRoot -join ', ')"
$actualSources = @(Get-ChildItem -LiteralPath (Join-Path $releaseDir 'ffmpeg-source') -File | ForEach-Object { $_.Name })
$unexpectedSources = @($actualSources | Where-Object { $tarballNames -notcontains $_ })
Assert-True ($unexpectedSources.Count -eq 0) "Unexpected file(s) in ffmpeg-source: $($unexpectedSources -join ', ')"

$checksumFiles = [ordered]@{}
foreach ($name in @("SHA256SUMS-$Version.txt", 'SHA256SUMS.txt')) {
    $path = Join-Path $releaseDir $name
    Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Checksum file is missing: $name"
    $checksumFiles[$name] = [ordered]@{
        sha256 = Get-Sha256 $path
        bytes  = (Get-Item -LiteralPath $path).Length
    }
}

$buildInfoSource = Join-Path $RepoRoot 'packaging\desktop-dist\Clipper\BUILD_INFO.txt'
Assert-True (Test-Path -LiteralPath $buildInfoSource -PathType Leaf) "BUILD_INFO.txt is missing from the packaged payload."
$buildInfoLines = [System.IO.File]::ReadAllLines($buildInfoSource)
Assert-True ($buildInfoLines -contains "Clipper $Version") "BUILD_INFO.txt does not report Clipper $Version."
Assert-True ($buildInfoLines -contains "Commit: $SourceCommit") "BUILD_INFO.txt does not record source commit $SourceCommit."

$launcherMeta = Get-EnvValue 'LAUNCHER_METADATA'
Assert-True ([bool]$launcherMeta -and (Test-Path -LiteralPath $launcherMeta -PathType Leaf)) "Launcher build metadata is missing."
$launcher = Read-JsonFile $launcherMeta
Assert-True ([int]$launcher.schema -eq 1) "Unsupported launcher metadata schema."
Assert-True ([string]$launcher.entry -ceq 'ClipperLauncher.exe') "Launcher metadata has an unexpected entry point."
$launcherKeys = @($launcher.pinned_public_keys | ForEach-Object { ([string]$_).ToLowerInvariant() })
$expectedKey = (Get-EnvValue 'EXPECTED_PUBLIC_KEY').ToLowerInvariant()
Assert-True ($launcherKeys.Count -eq 1 -and $launcherKeys[0] -ceq $expectedKey) "The launcher was not built with this pipeline's pinned release key."

$compactStage = $null
if ($Mode -ceq 'compact') {
    $stagePath = Join-Path $EvidenceDir 'compact-stage.json'
    Assert-True (Test-Path -LiteralPath $stagePath -PathType Leaf) "Compact staging report is missing: $stagePath"
    $compactStage = Read-JsonFile $stagePath
    Assert-True ($compactStage.ok -eq $true) "Compact staging did not report success."
    Assert-True ($compactStage.base_authenticated -eq $true) "Compact staging did not authenticate the pinned base release."
    Assert-True ($compactStage.target_authenticated -eq $false) "Compact staging must be unsigned at this point."
    Assert-True ($compactStage.releasable -eq $false) "An unsigned compact staging must be non-releasable."
    Assert-True ([int]$compactStage.setup_interlock_protocol -eq 1) "Compact staging did not bind Setup interlock protocol 1."
}

# Copy only the exact release set plus evidence. The target dist tree and the
# build venv are deliberately not uploaded.
Copy-Item -Path (Join-Path $releaseDir '*') -Destination $outRelease -Recurse -Force
foreach ($name in @(
    'BUILD_INFO.txt',
    'ClipperLauncher.build.json',
    'build_desktop.log',
    'build_installer.log',
    'pytest.xml',
    'pytest.log',
    'pip-freeze.txt',
    'compact-stage.json',
    'compact-verify.json'
)) {
    $source = if ($name -ceq 'BUILD_INFO.txt') { $buildInfoSource } else { Join-Path $EvidenceDir $name }
    if (Test-Path -LiteralPath $source -PathType Leaf) {
        Copy-Item -LiteralPath $source -Destination (Join-Path $outEvidence $name) -Force
    }
}
Copy-Item -LiteralPath $launcherMeta -Destination (Join-Path $outEvidence 'ClipperLauncher.build.json') -Force
Copy-Item -LiteralPath $PlanPath -Destination (Join-Path $outEvidence 'release-plan.json') -Force

$report = [ordered]@{
    schema                  = 1
    kind                    = 'clipper-unsigned-build'
    repository              = 'hatermedia/clipper'
    source_commit           = $SourceCommit
    version                 = $Version
    mode                    = $Mode
    base_version            = if ($Mode -ceq 'compact') { $BaseVersion } else { $null }
    public_key              = $expectedKey
    plan_sha256             = $PlanSha256
    signed                  = $false
    artifacts               = $artifactRecords
    checksum_files          = $checksumFiles
    build_info              = [ordered]@{ clipper = $Version; commit = $SourceCommit }
    launcher                = [ordered]@{
        entry              = [string]$launcher.entry
        pinned_public_keys = $launcherKeys
        file_count         = @($launcher.files).Count
    }
    compact_stage           = $compactStage
    built_at_utc            = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
}
$reportPath = Join-Path $outEvidence 'build-report.json'
Write-JsonFile $reportPath $report

# The evidence directory must never contain the signing secret. This build job
# has no access to it; the check also catches a leaked key file.
foreach ($file in @(Get-ChildItem -LiteralPath $outRoot -Recurse -File)) {
    Assert-True ($file.Name -notmatch '\.(key|pem|pfx)$') "A private-key-like file was placed in the build upload: $($file.FullName)"
}

Write-Host "Collected $($expectedNames.Count) release files for Clipper $Version ($Mode)."
Write-Host "Build report: $reportPath (sha256 $(Get-Sha256 $reportPath))"
exit 0
