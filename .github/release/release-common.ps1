# Shared, read-only checks for the future manual release pipeline.
#
# This file is part of the reviewed automation source at the exact commit a
# workflow checks out. It never reads a signing key, never writes a release
# asset, and never contacts the network.
#
# Environment names alone are not a GitHub protection boundary: GitHub creates
# a referenced environment without protection rules when it does not exist. The
# workflows therefore require admin-controlled repository variables before the
# signing or publication jobs may even reference their environment. Those
# variables are an explicit provisioning gate, not proof of protection; see
# docs/RELEASE_AUTOMATION.md.

$script:ExpectedRepository = 'hatermedia/clipper'

function Fail([string]$Message) {
    Write-Host "::error::$Message"
    throw $Message
}

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { Fail $Message }
}

function Get-EnvValue([string]$Name) {
    $value = [Environment]::GetEnvironmentVariable($Name)
    if ($null -eq $value) { return '' }
    return $value.Trim()
}

function Assert-Hex64([string]$Value, [string]$Label) {
    Assert-True ($Value -cmatch '^[0-9a-f]{64}$') "$Label must be 64 lowercase hex characters."
}

function Assert-FullCommit([string]$Value, [string]$Label) {
    Assert-True ($Value -cmatch '^[0-9a-f]{40}$') "$Label must be a full 40-character lowercase commit SHA."
}

function Get-Sha256([string]$Path) {
    Assert-True (Test-Path -LiteralPath $Path -PathType Leaf) "File is missing: $Path"
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Read-JsonFile([string]$Path) {
    Assert-True (Test-Path -LiteralPath $Path -PathType Leaf) "JSON file is missing: $Path"
    try {
        return (Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json)
    }
    catch {
        Fail "JSON file is not readable: $Path"
    }
}

function Write-JsonFile([string]$Path, $Value) {
    $parent = Split-Path -Parent $Path
    if ($parent) { New-Item -ItemType Directory -Force $parent | Out-Null }
    $json = $Value | ConvertTo-Json -Depth 12
    [System.IO.File]::WriteAllText(
        $Path,
        $json + "`n",
        (New-Object System.Text.UTF8Encoding($false))
    )
}

function Assert-ReleaseContext {
    param(
        [switch]$ForbidSigningKey,
        [switch]$RequireSigningKey
    )

    Assert-True ($env:GITHUB_EVENT_NAME -ceq 'workflow_dispatch') "This pipeline is manual-dispatch only, not '$env:GITHUB_EVENT_NAME'."
    Assert-True ($env:GITHUB_REPOSITORY -ceq $script:ExpectedRepository) "Unexpected repository '$env:GITHUB_REPOSITORY'."
    Assert-True ($env:GITHUB_REF -ceq 'refs/heads/main') "This pipeline must run from refs/heads/main, not '$env:GITHUB_REF'."
    Assert-True ($env:RUNNER_ENVIRONMENT -ceq 'github-hosted') "RUNNER_ENVIRONMENT is '$env:RUNNER_ENVIRONMENT', not github-hosted."
    Assert-True ($env:RUNNER_OS -ceq 'Windows') "This pipeline must run on a Windows runner, not '$env:RUNNER_OS'."

    $signingKey = Get-EnvValue 'CLIPPER_SIGNING_KEY'
    if ($ForbidSigningKey) {
        Assert-True (-not $signingKey) "CLIPPER_SIGNING_KEY is set outside the protected signing job."
    }
    if ($RequireSigningKey) {
        Assert-True ([bool]$signingKey) "CLIPPER_SIGNING_KEY is not provisioned in the protected signing environment. Refusing to sign."
    }
}

function Assert-SourceTree {
    param(
        [Parameter(Mandatory = $true)][string]$SourceRoot,
        [Parameter(Mandatory = $true)][string]$SourceCommit,
        [Parameter(Mandatory = $true)][string]$Version,
        [Parameter(Mandatory = $true)][string]$Mode,
        [Parameter(Mandatory = $true)][string]$ExpectedPublicKey
    )

    Assert-FullCommit $SourceCommit 'source_commit'
    Assert-Hex64 $ExpectedPublicKey 'EXPECTED_PUBLIC_KEY'
    Assert-True ($Mode -cin @('full-only', 'compact')) "mode must be full-only or compact, not '$Mode'."

    Push-Location $SourceRoot
    try {
        $head = (& git rev-parse HEAD | Out-String).Trim()
        Assert-True ($LASTEXITCODE -eq 0 -and $head -ceq $SourceCommit) "Checked-out HEAD '$head' is not source_commit '$SourceCommit'."

        # The dispatch commit is main's tip because the workflow is restricted
        # to refs/heads/main. The source commit must be an ancestor of it.
        $mainTip = (Get-EnvValue 'GITHUB_SHA').ToLowerInvariant()
        Assert-FullCommit $mainTip 'GITHUB_SHA'
        & git cat-file -e "$mainTip^{commit}" 2>$null
        if ($LASTEXITCODE -ne 0) {
            & git fetch --no-tags origin $mainTip 2>$null
            Assert-True ($LASTEXITCODE -eq 0) "Could not fetch the dispatch commit $mainTip to prove main ancestry."
        }
        & git merge-base --is-ancestor $SourceCommit $mainTip
        Assert-True ($LASTEXITCODE -eq 0) "source_commit $SourceCommit is not an ancestor of the main dispatch commit $mainTip."

        $dirty = @(& git status --porcelain)
        Assert-True ($LASTEXITCODE -eq 0) "git status failed."
        Assert-True ($dirty.Count -eq 0) ("Working tree is not clean: " + ($dirty -join '; '))

        $initPath = Join-Path $SourceRoot 'src\clipper\__init__.py'
        $initText = Get-Content -LiteralPath $initPath -Raw
        $initMatch = [regex]::Match($initText, '(?m)^__version__ = "([^"]+)"\s*$')
        Assert-True ($initMatch.Success) "Cannot read __version__ from src\clipper\__init__.py."
        Assert-True ($initMatch.Groups[1].Value -ceq $Version) "src\clipper\__init__.py reports $($initMatch.Groups[1].Value), not $Version."

        $pyprojectText = Get-Content -LiteralPath (Join-Path $SourceRoot 'pyproject.toml') -Raw
        $pyprojectMatch = [regex]::Match($pyprojectText, '(?m)^version = "([^"]+)"\s*$')
        Assert-True ($pyprojectMatch.Success) "Cannot read version from pyproject.toml."
        Assert-True ($pyprojectMatch.Groups[1].Value -ceq $Version) "pyproject.toml reports $($pyprojectMatch.Groups[1].Value), not $Version."

        $notes = Join-Path $SourceRoot "docs\RELEASE_NOTES_v$Version.md"
        if (-not (Test-Path -LiteralPath $notes -PathType Leaf)) {
            $notes = Join-Path $SourceRoot "docs\RELEASE_NOTES_$Version.md"
        }
        Assert-True (Test-Path -LiteralPath $notes -PathType Leaf) "Release notes are missing for $Version."

        $updateText = Get-Content -LiteralPath (Join-Path $SourceRoot 'src\clipper\update.py') -Raw
        $keyBlock = [regex]::Match(
            $updateText,
            '(?s)UPDATE_PUBLIC_KEYS[^=]*=\s*\((.*?)\)\s*\r?\n'
        )
        Assert-True ($keyBlock.Success) "Cannot read UPDATE_PUBLIC_KEYS from src\clipper\update.py."
        $keys = @(
            [regex]::Matches($keyBlock.Groups[1].Value, '"([0-9a-fA-F]{64})"') |
                ForEach-Object { $_.Groups[1].Value.ToLowerInvariant() }
        )
        Assert-True ($keys.Count -eq 1) "This pipeline requires exactly one pinned release key; found $($keys.Count)."
        Assert-True ($keys[0] -ceq $ExpectedPublicKey.ToLowerInvariant()) "The source pins $($keys[0]), but this pipeline pins $ExpectedPublicKey."

        if ($Mode -ceq 'compact') {
            Assert-True ($updateText -match '(?m)^COMPACT_UPDATES = True\s*$') "compact mode requires COMPACT_UPDATES = True in this source."
        }

        # The signing and QA scripts must be part of the exact reviewed source
        # that the protected job runs; a release commit cannot borrow them from
        # a mutable branch.
        foreach ($relative in @(
            '.github\release\release-common.ps1',
            '.github\release\resolve-release-plan.ps1',
            '.github\release\assert-release-plan.ps1',
            '.github\release\collect-build-bundle.ps1',
            '.github\release\sign-checksums.ps1',
            '.github\release\verify-signed-release.ps1',
            '.github\release\publish-release.ps1',
            '.github\workflows\release-future.yml',
            '.github\workflows\release-publish.yml'
        )) {
            Assert-True (Test-Path -LiteralPath (Join-Path $SourceRoot $relative) -PathType Leaf) "Reviewed automation source is missing $relative."
        }
    }
    finally {
        Pop-Location
    }
}

function Get-PinnedTarballNames([string]$SourceRoot) {
    $manifestText = Get-Content -LiteralPath (Join-Path $SourceRoot 'packaging\FFMPEG_SOURCE_MANIFEST.txt') -Raw
    $names = @(
        [regex]::Matches($manifestText, '(?m)^\s*release\\ffmpeg-source\\([A-Za-z0-9._-]+\.tar\.gz)\s*$') |
            ForEach-Object { $_.Groups[1].Value }
    )
    Assert-True ($names.Count -eq 3) "Expected 3 pinned GPL tarballs, found $($names.Count)."
    return $names
}

function Get-ExpectedArtifactNames {
    param(
        [Parameter(Mandatory = $true)][string]$Version,
        [Parameter(Mandatory = $true)][string]$Mode,
        [string]$BaseVersion = '',
        [Parameter(Mandatory = $true)][string[]]$TarballNames
    )
    $names = [System.Collections.Generic.List[string]]::new()
    $names.Add("ClipperSetup-$Version.exe")
    $names.Add("clipper-$Version-windows-x64-native.zip")
    $names.Add("ClipperManifest-$Version.json")
    $names.Add('FFMPEG_SOURCE_MANIFEST.txt')
    foreach ($name in $TarballNames) { $names.Add($name) }
    if ($Mode -ceq 'compact') {
        Assert-True ($BaseVersion -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "compact mode needs BaseVersion."
        $names.Add("ClipperPayload-$Version.zip")
        $names.Add("ClipperPayload-$Version.json")
        $names.Add("ClipperManifest-$BaseVersion.json")
    }
    return $names.ToArray()
}

function Read-ChecksumMap([string]$Path) {
    Assert-True (Test-Path -LiteralPath $Path -PathType Leaf) "Checksum file is missing: $Path"
    $map = @{}
    foreach ($line in ([System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::ASCII)).Split("`n")) {
        $trimmed = $line.TrimEnd("`r")
        if (-not $trimmed) { continue }
        $match = [regex]::Match($trimmed, '^([0-9a-f]{64})  ([^\\/]+)$')
        Assert-True ($match.Success) "Unparseable checksum line in $(Split-Path -Leaf $Path): $trimmed"
        $name = $match.Groups[2].Value
        Assert-True (-not $map.ContainsKey($name)) "Duplicate checksum entry for $name in $(Split-Path -Leaf $Path)."
        $map[$name] = $match.Groups[1].Value
    }
    return $map
}

function Assert-ReleaseChecksumSet {
    param(
        [Parameter(Mandatory = $true)][string]$ReleaseDir,
        [Parameter(Mandatory = $true)][string]$Version,
        [Parameter(Mandatory = $true)][string]$Mode,
        [string]$BaseVersion = '',
        [Parameter(Mandatory = $true)][string[]]$TarballNames
    )
    $versioned = Join-Path $ReleaseDir "SHA256SUMS-$Version.txt"
    $generic = Join-Path $ReleaseDir 'SHA256SUMS.txt'
    Assert-True ((Get-Sha256 $versioned) -ceq (Get-Sha256 $generic)) "SHA256SUMS.txt and the versioned checksum file are not identical."

    $map = Read-ChecksumMap $versioned
    $expected = @(
        Get-ExpectedArtifactNames -Version $Version -Mode $Mode -BaseVersion $BaseVersion -TarballNames $TarballNames
    ) | Sort-Object
    $actual = @($map.Keys | Sort-Object)
    Assert-True (($expected -join "`n") -ceq ($actual -join "`n")) "The checksum set is not the expected artifact set.`nExpected: $($expected -join ', ')`nActual: $($actual -join ', ')"

    $records = [ordered]@{}
    foreach ($name in $expected) {
        $path = if ($TarballNames -contains $name) {
            Join-Path (Join-Path $ReleaseDir 'ffmpeg-source') $name
        } else {
            Join-Path $ReleaseDir $name
        }
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Release artifact is missing: $name"
        $actualHash = Get-Sha256 $path
        Assert-True ($actualHash -ceq $map[$name]) "Checksum mismatch for ${name}: signed file says $($map[$name]), artifact is $actualHash."
        $records[$name] = [ordered]@{
            sha256 = $actualHash
            bytes  = (Get-Item -LiteralPath $path).Length
        }
    }
    return $records
}

function Assert-PlanMatchesInputs {
    param(
        [Parameter(Mandatory = $true)]$Plan,
        [switch]$ForbidSigningKey
    )

    Assert-True ([int]$Plan.schema -eq 1) "Unsupported release plan schema."
    Assert-True ([string]$Plan.kind -ceq 'clipper-release-plan') "Not a Clipper release plan."
    Assert-True ([string]$Plan.repository -ceq $script:ExpectedRepository) "Plan repository does not match."

    $sourceCommit = (Get-EnvValue 'INPUT_SOURCE_COMMIT').ToLowerInvariant()
    $version = Get-EnvValue 'INPUT_VERSION'
    $mode = Get-EnvValue 'INPUT_MODE'
    $releaseTag = Get-EnvValue 'INPUT_RELEASE_TAG'
    $baseVersion = Get-EnvValue 'INPUT_BASE_VERSION'
    $baseTag = Get-EnvValue 'INPUT_BASE_RELEASE_TAG'
    $baseManifest = (Get-EnvValue 'INPUT_BASE_MANIFEST_SHA256').ToLowerInvariant()
    $baseChecksums = (Get-EnvValue 'INPUT_BASE_CHECKSUMS_SHA256').ToLowerInvariant()
    $baseSignature = (Get-EnvValue 'INPUT_BASE_SIGNATURE_SHA256').ToLowerInvariant()
    $basePortable = (Get-EnvValue 'INPUT_BASE_PORTABLE_SHA256').ToLowerInvariant()

    Assert-FullCommit $sourceCommit 'INPUT_SOURCE_COMMIT'
    Assert-True ($version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "INPUT_VERSION must be MAJOR.MINOR.PATCH."
    Assert-True ($mode -cin @('full-only', 'compact')) "INPUT_MODE must be full-only or compact."
    Assert-True ($releaseTag -ceq "v$version") "INPUT_RELEASE_TAG must be v$version."

    Assert-True ([string]$Plan.source_commit -ceq $sourceCommit) "Plan source_commit does not match the dispatch input."
    Assert-True ([string]$Plan.version -ceq $version) "Plan version does not match the dispatch input."
    Assert-True ([string]$Plan.mode -ceq $mode) "Plan mode does not match the dispatch input."
    Assert-True ([string]$Plan.release_tag -ceq $releaseTag) "Plan release_tag does not match the dispatch input."
    Assert-True ([string]$Plan.public_key -ceq (Get-EnvValue 'EXPECTED_PUBLIC_KEY').ToLowerInvariant()) "Plan public key does not match this pipeline's pinned key."

    if ($mode -ceq 'compact') {
        Assert-True ($baseVersion -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "compact mode requires INPUT_BASE_VERSION."
        Assert-True ($baseTag -ceq "v$baseVersion") "INPUT_BASE_RELEASE_TAG must be v$baseVersion."
        Assert-Hex64 $baseManifest 'INPUT_BASE_MANIFEST_SHA256'
        Assert-Hex64 $baseChecksums 'INPUT_BASE_CHECKSUMS_SHA256'
        Assert-Hex64 $baseSignature 'INPUT_BASE_SIGNATURE_SHA256'
        Assert-Hex64 $basePortable 'INPUT_BASE_PORTABLE_SHA256'
        Assert-True ($null -ne $Plan.base) "compact plan is missing its base pins."
        Assert-True ([string]$Plan.base.version -ceq $baseVersion) "Plan base version does not match."
        Assert-True ([string]$Plan.base.release_tag -ceq $baseTag) "Plan base release tag does not match."
        Assert-True ([string]$Plan.base.manifest_sha256 -ceq $baseManifest) "Plan base manifest pin does not match."
        Assert-True ([string]$Plan.base.checksums_sha256 -ceq $baseChecksums) "Plan base checksums pin does not match."
        Assert-True ([string]$Plan.base.signature_sha256 -ceq $baseSignature) "Plan base signature pin does not match."
        Assert-True ([string]$Plan.base.portable_sha256 -ceq $basePortable) "Plan base portable pin does not match."
    }
    else {
        Assert-True ($null -eq $Plan.base) "full-only plan must not carry base pins."
        foreach ($value in @($baseVersion, $baseTag, $baseManifest, $baseChecksums, $baseSignature, $basePortable)) {
            Assert-True (-not $value) "full-only mode must leave every base input empty."
        }
    }
}
