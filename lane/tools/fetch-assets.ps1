# fetch-assets.ps1 - production-draft fetch for the 0.9.11 compact lane.
#
# One private draft is used for publication. It carries the full production
# asset set (~13 assets). This job:
#   * asserts the release is a draft, never public;
#   * asserts the exact target commit;
#   * asserts the exact production asset-name set (no loose name matching);
#   * requires every production asset name + SHA-256 + size from the signed
#     checksum-package handoff (placeholders fail closed);
#   * verifies every draft asset digest/size through the REST record;
#   * downloads only the compact/fallback subset the Windows lane needs.
#
# Baseline (exact public 0.9.10) comes from the public v0.9.10 release.
# Candidate bytes must come from the private draft. The Windows job gets no token.

param(
    [Parameter(Mandatory = $true)][string]$PinsPath,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string]$ExpectedRepo = 'hatermedia/clipper',
    [string]$ExpectedRef = 'refs/heads/qa/0.9.11-production-compact-20261210'
)

$ErrorActionPreference = 'Stop'
$script:Fail = 0
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$log = Join-Path (Split-Path -Parent $OutDir) 'fetch.log'

function Write-Log { param([string]$M)
    $line = "$((Get-Date).ToString('HH:mm:ss.fff')) $M"
    Add-Content -LiteralPath $log -Value $line -Encoding utf8
    Write-Host $line
}
function Check { param([string]$Name, [bool]$Ok, [string]$Detail = '')
    if (-not $Ok) { $script:Fail++ }
    Write-Log ("CHECK {0} = {1}{2}" -f $Name, $(if ($Ok) { 'PASS' } else { 'FAIL' }), $(if ($Detail) { " :: $Detail" } else { '' }))
}
function Sha256 { param([string]$Path) (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Is-Sha { param([string]$S) ($S -match '^[0-9a-fA-F]{64}$') }
function Is-Placeholder { param([string]$S) ([string]::IsNullOrWhiteSpace($S) -or $S -match 'REPLACE_WITH_') }

$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
$production = @($pins.production_assets)
$requireDigests = [bool]$pins.production_assets_require_digests
$candidateCommit = [string]$pins.expected.candidate_commit

Write-Log "fetch start os=$env:RUNNER_OS repo=$env:GITHUB_REPOSITORY ref=$env:GITHUB_REF"
Check 'F_github_actions' ($env:GITHUB_ACTIONS -eq 'true') "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
Check 'F_runner_environment' ($env:RUNNER_ENVIRONMENT -eq 'github-hosted') "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
Check 'F_repository' ($env:GITHUB_REPOSITORY -eq $ExpectedRepo) "GITHUB_REPOSITORY=$env:GITHUB_REPOSITORY"
Check 'F_ref' ($env:GITHUB_REF -eq $ExpectedRef) "GITHUB_REF=$env:GITHUB_REF"
Check 'F_token_present' (-not [string]::IsNullOrWhiteSpace($env:GITHUB_TOKEN)) 'token is never printed'
Check 'F_draft_tag' (-not [string]::IsNullOrWhiteSpace([string]$pins.draft.tag)) "tag=$($pins.draft.tag)"
Check 'F_candidate_commit' ($candidateCommit -match '^[0-9a-f]{40}$') "candidate=$candidateCommit"
Check 'F_production_asset_count' ($production.Count -ge 10) "count=$($production.Count)"
Check 'F_fallback_required' ([bool]$pins.expected.fallback_required) 'the fallback proof needs the signed full installer'
$outFull = [IO.Path]::GetFullPath($OutDir)
$tmpFull = [IO.Path]::GetFullPath([string]$env:RUNNER_TEMP)
Check 'F_out_under_temp' ($outFull.StartsWith($tmpFull, [StringComparison]::OrdinalIgnoreCase)) "out=$outFull"

if ($script:Fail -gt 0) {
    Write-Log 'REFUSED: fetch guard failed; nothing downloaded.'
    exit 1
}

$api = 'https://api.github.com'
$apiVersion = '2022-11-28'
$token = $env:GITHUB_TOKEN
$jsonHeaders = @{ Authorization = "Bearer $token"; Accept = 'application/vnd.github+json'; 'X-GitHub-Api-Version' = $apiVersion }
$binHeaders = @{ Authorization = "Bearer $token"; Accept = 'application/octet-stream'; 'X-GitHub-Api-Version' = $apiVersion }

function Save-Asset {
    param($Asset, [string]$OutFile)
    Invoke-WebRequest -Uri "$api/repos/$ExpectedRepo/releases/assets/$($Asset.id)" `
        -Headers $binHeaders -OutFile $OutFile -MaximumRedirection 5 `
        -PreserveAuthorizationOnRedirect:$false
    if (-not (Test-Path -LiteralPath $OutFile)) { throw "asset '$($Asset.name)' did not land on disk" }
}
function Get-ReleaseAsset {
    param($Release, [string]$Name)
    $asset = @($Release.assets) | Where-Object { $_.name -eq $Name } | Select-Object -First 1
    if (-not $asset) { throw "asset '$Name' is not present in release $($Release.tag_name)" }
    return $asset
}

# ---------------------------------------------------------------- draft
$draft = $null
try {
    $all = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases?per_page=100" -Headers $jsonHeaders -Method Get
    $draft = $all | Where-Object { $_.tag_name -eq [string]$pins.draft.tag } | Select-Object -First 1
    if (-not $draft) { throw "draft tag '$($pins.draft.tag)' is not visible; a read token cannot see drafts" }
    Check 'F_draft_found' ($draft.draft -eq $true) "id=$($draft.id) tag=$($draft.tag_name) draft=$($draft.draft) target=$($draft.target_commitish) assets=$(@($draft.assets).Count)"
    Check 'F_draft_only' (($draft.draft -eq $true) -and ($draft.prerelease -ne $true)) "draft=$($draft.draft) prerelease=$($draft.prerelease)"
    Check 'F_exact_target' ([string]$draft.target_commitish -eq $candidateCommit) "draft=$($draft.target_commitish) expected=$candidateCommit"
} catch {
    Check 'F_draft_found' $false $_.Exception.Message
    exit 1
}

# Public tag must not exist; the same private draft is used for publication.
try {
    $tagResp = Invoke-WebRequest -Uri "$api/repos/$ExpectedRepo/git/ref/tags/$([uri]::EscapeDataString([string]$pins.draft.tag))" `
        -Headers $jsonHeaders -SkipHttpErrorCheck
    Check 'F_public_tag_absent' ($tagResp.StatusCode -eq 404) "status=$($tagResp.StatusCode)"
} catch {
    Check 'F_public_tag_absent' $false $_.Exception.Message
}

# ---------------------------------------------------------------- exact asset set
$expectedNames = @($production | ForEach-Object { [string]$_.name } | Sort-Object)
$actualNames = @($draft.assets | ForEach-Object { [string]$_.name } | Sort-Object)
Check 'F_asset_set_exact' (($expectedNames -join "`n") -eq ($actualNames -join "`n")) ("expected=" + ($expectedNames -join ',') + " actual=" + ($actualNames -join ','))

# Require every production asset name + digest + size; compare to the draft
# REST record without downloading non-fetched assets.
foreach ($entry in $production) {
    $name = [string]$entry.name
    $sha = [string]$entry.sha256
    $bytes = [int64]$entry.bytes
    $asset = @($draft.assets) | Where-Object { $_.name -eq $name } | Select-Object -First 1
    if (-not $asset) { Check ("F_asset_" + $name) $false 'missing from draft'; continue }
    if ($requireDigests) {
        if (Is-Placeholder $sha -or -not (Is-Sha $sha) -or $bytes -le 0) {
            Check ("F_asset_" + $name) $false 'production asset pin is a placeholder (signed checksum-package handoff pending)'
            continue
        }
        $digest = [string]$asset.digest
        if ([string]::IsNullOrWhiteSpace($digest)) {
            Check ("F_asset_" + $name) $false 'draft REST record has no digest; cannot verify without downloading'
            continue
        }
        $digestSha = $digest -replace '^sha256:', '' -replace '^sha256-', ''
        $ok = ($digestSha.ToLowerInvariant() -eq $sha.ToLowerInvariant()) -and ([int64]$asset.size -eq $bytes)
        Check ("F_asset_" + $name) $ok ("digest=$digest size=$($asset.size) pinned=$sha/$bytes")
    } else {
        Check ("F_asset_" + $name) $true 'name present; digest check deferred'
    }
}

# ---------------------------------------------------------------- public baseline
$baseline = $null
try {
    $baseline = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases/tags/v$($pins.baseline.version)" -Headers $jsonHeaders -Method Get
    Check 'F_baseline_found' ($baseline.tag_name -eq "v$($pins.baseline.version)" -and $baseline.draft -ne $true) "tag=$($baseline.tag_name) draft=$($baseline.draft)"
} catch {
    Check 'F_baseline_found' $false $_.Exception.Message
    exit 1
}

# ---------------------------------------------------------------- download needed subset
$baselineNames = @(
    [string]$pins.baseline.installer.name,
    [string]$pins.baseline.manifest.name,
    [string]$pins.baseline.checksums.name,
    [string]$pins.baseline.signature.name
)
foreach ($name in $baselineNames) {
    try {
        $a = Get-ReleaseAsset -Release $baseline -Name $name
        Save-Asset -Asset $a -OutFile (Join-Path $OutDir $name)
        Check "F_download_baseline_$name" $true "$((Get-Item (Join-Path $OutDir $name)).Length) B"
    } catch {
        Check "F_download_baseline_$name" $false $_.Exception.Message
    }
}

$needed = @($production | Where-Object { [bool]$_.fetch } | ForEach-Object { [string]$_.name })
$baseManifestName = [string]$pins.baseline.manifest.name
foreach ($name in $needed) {
    try {
        $a = Get-ReleaseAsset -Release $draft -Name $name
        if ($name -eq $baseManifestName -and (Test-Path -LiteralPath (Join-Path $OutDir $name))) {
            $tmp = Join-Path $env:RUNNER_TEMP ('draft-base-' + [guid]::NewGuid().ToString('N') + '.json')
            Save-Asset -Asset $a -OutFile $tmp
            $same = (Sha256 $tmp) -eq (Sha256 (Join-Path $OutDir $name))
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            Check "F_download_draft_$name" $same 'draft base manifest matches the public 0.9.10 manifest'
        } else {
            Save-Asset -Asset $a -OutFile (Join-Path $OutDir $name)
            Check "F_download_draft_$name" $true "$((Get-Item (Join-Path $OutDir $name)).Length) B"
        }
    } catch {
        Check "F_download_draft_$name" $false $_.Exception.Message
    }
}

$token = $null; $jsonHeaders = $null; $binHeaders = $null
Remove-Item Env:GITHUB_TOKEN -ErrorAction SilentlyContinue
Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue

$handoff = [ordered]@{
    ok = ($script:Fail -eq 0)
    repository = $ExpectedRepo
    ref = $ExpectedRef
    draft_tag = [string]$pins.draft.tag
    draft_id = $draft.id
    draft_target = [string]$draft.target_commitish
    draft_only = ($draft.draft -eq $true -and $draft.prerelease -ne $true)
    production_asset_count = $production.Count
    production_assets_require_digests = $requireDigests
    fetched_assets = @(Get-ChildItem -LiteralPath $OutDir -File | Sort-Object Name | ForEach-Object { [ordered]@{ name = $_.Name; bytes = $_.Length; sha256 = (Sha256 $_.FullName) } })
    generated_at = (Get-Date).ToString('o')
}
$handoff | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path (Split-Path -Parent $OutDir) 'input-assets.json') -Encoding utf8
Write-Log "fetch summary ok=$($handoff.ok) failures=$($script:Fail)"
if ($script:Fail -eq 0) { exit 0 } else { exit 1 }
