# fetch-assets.ps1 - the only job with a token.
#
# Fetches:
#   * the exact public v0.9.11 baseline set (installer, manifest, sums, sig);
#   * the signed 0.9.12 full-only staging set from its private draft;
#   * the signed 0.9.13 full+compact staging set from its private draft.
#
# Every fetched file must match the frozen pin byte count and SHA-256, and every
# draft REST record must agree before a byte is downloaded. Drafts must be
# drafts; the matching public tags must be absent. Nothing is executed.
# The accept job never receives this token.

param(
    [Parameter(Mandatory = $true)][string]$PinsPath,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string]$ExpectedRepo = 'hatermedia/clipper',
    [Parameter(Mandatory = $true)][string]$ExpectedRef
)

$ErrorActionPreference = 'Stop'
$script:Fail = 0
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$log = Join-Path (Split-Path -Parent $OutDir) 'fetch.log'

function Write-Log {
    param([string]$M)
    $line = "$((Get-Date).ToUniversalTime().ToString('o')) $M"
    Add-Content -LiteralPath $log -Value $line -Encoding utf8
    Write-Host $line
}
function Check {
    param([string]$Name, [bool]$Ok, [string]$Detail = '')
    if (-not $Ok) { $script:Fail++ }
    Write-Log ("CHECK {0} = {1}{2}" -f $Name, $(if ($Ok) { 'PASS' } else { 'FAIL' }), $(if ($Detail) { " :: $Detail" } else { '' }))
}
function Sha256 { param([string]$Path) (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Is-Sha { param([string]$S) ($S -match '^[0-9a-fA-F]{64}$') }
function Is-Blank { param($S) ([string]::IsNullOrWhiteSpace([string]$S)) }

$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
Write-Log "fetch start os=$env:RUNNER_OS repo=$env:GITHUB_REPOSITORY ref=$env:GITHUB_REF"
Check 'F_github_actions' ($env:GITHUB_ACTIONS -eq 'true') "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
Check 'F_runner_environment' ($env:RUNNER_ENVIRONMENT -eq 'github-hosted') "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
Check 'F_repository' ($env:GITHUB_REPOSITORY -eq $ExpectedRepo) "GITHUB_REPOSITORY=$env:GITHUB_REPOSITORY"
Check 'F_ref' ($env:GITHUB_REF -eq $ExpectedRef) "GITHUB_REF=$env:GITHUB_REF"
Check 'F_token_present' (-not (Is-Blank $env:GITHUB_TOKEN)) 'token is never printed'
$outFull = [IO.Path]::GetFullPath($OutDir)
$tmpFull = [IO.Path]::GetFullPath([string]$env:RUNNER_TEMP)
Check 'F_out_under_temp' ($outFull.StartsWith($tmpFull, [StringComparison]::OrdinalIgnoreCase)) "out=$outFull"

# Fail closed on every unresolved pin before touching the network.
foreach ($stageName in @('stage_a', 'stage_b')) {
    $stagePins = $pins.$stageName
    $draft = $pins.draft.$stageName
    Check ("F_pin_{0}_draft_tag" -f $stageName) (-not (Is-Blank $draft.tag)) "tag=$($draft.tag)"
    Check ("F_pin_{0}_draft_target" -f $stageName) (-not (Is-Blank $draft.target_commitish)) "target=$($draft.target_commitish)"
    Check ("F_pin_{0}_sig_sha" -f $stageName) (Is-Sha ([string]$stagePins.signature.sha256)) 'signature pin must be supplied by the custodian'
    Check ("F_pin_{0}_sig_bytes" -f $stageName) ([int64]$stagePins.signature.bytes -gt 0) "bytes=$($stagePins.signature.bytes)"
    Check ("F_pin_{0}_installer_sha" -f $stageName) (Is-Sha ([string]$stagePins.installer.sha256)) "installer=$($stagePins.installer.sha256)"
    Check ("F_pin_{0}_sums_sha" -f $stageName) (Is-Sha ([string]$stagePins.checksums.sha256)) "sums=$($stagePins.checksums.sha256)"
}
Check 'F_baseline_sig_pin' (Is-Sha ([string]$pins.baseline.signature.sha256)) 'public 0.9.11 signature is pre-verified'
if ($script:Fail -gt 0) {
    Write-Log 'REFUSED: unresolved or blank pins; nothing downloaded.'
    exit 3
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
function Get-Draft {
    param([string]$Tag)
    $all = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases?per_page=100" -Headers $jsonHeaders -Method Get
    return $all | Where-Object { $_.tag_name -eq $Tag } | Select-Object -First 1
}
function Download-Pinned {
    param($Release, [string]$Name, [int64]$Bytes, [string]$Sha, [string]$Label, [int64]$Id = 0)
    try {
        $asset = Get-ReleaseAsset -Release $Release -Name $Name
        if ($Id -gt 0 -and [int64]$asset.id -ne $Id) {
            throw "asset '$Name' id $($asset.id) is not the frozen id $Id"
        }
        $dest = Join-Path $OutDir $Name
        if (Test-Path -LiteralPath $dest) {
            $same = ((Sha256 $dest) -eq $Sha.ToLowerInvariant()) -and ((Get-Item $dest).Length -eq $Bytes)
            Check ("F_download_{0}_{1}" -f $Label, $Name) $same 'already present with pinned bytes'
            return
        }
        Save-Asset -Asset $asset -OutFile $dest
        $actualBytes = [int64](Get-Item -LiteralPath $dest).Length
        $actualSha = Sha256 $dest
        Check ("F_download_{0}_{1}" -f $Label, $Name) (($actualBytes -eq $Bytes) -and ($actualSha -eq $Sha.ToLowerInvariant())) "bytes=$actualBytes sha=$actualSha"
    } catch {
        Check ("F_download_{0}_{1}" -f $Label, $Name) $false $_.Exception.Message
    }
}

# ---------------------------------------------------------------- baseline
$baseline = $null
try {
    $baseline = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases/tags/v$($pins.baseline.version)" -Headers $jsonHeaders -Method Get
    Check 'F_baseline_found' ($baseline.tag_name -eq "v$($pins.baseline.version)" -and $baseline.draft -ne $true) "tag=$($baseline.tag_name) draft=$($baseline.draft)"
} catch {
    Check 'F_baseline_found' $false $_.Exception.Message
    exit 1
}
foreach ($entry in @(
    @{ node = $pins.baseline.installer; label = 'baseline_installer' },
    @{ node = $pins.baseline.manifest; label = 'baseline_manifest' },
    @{ node = $pins.baseline.checksums; label = 'baseline_sums' },
    @{ node = $pins.baseline.signature; label = 'baseline_sig' }
)) {
    Download-Pinned -Release $baseline -Name ([string]$entry.node.name) -Bytes ([int64]$entry.node.bytes) -Sha ([string]$entry.node.sha256) -Label $entry.label
}

# ---------------------------------------------------------------- drafts
$draftInfo = [ordered]@{}
foreach ($stageName in @('stage_a', 'stage_b')) {
    $stagePins = $pins.$stageName
    $draftPins = $pins.draft.$stageName
    $tag = [string]$draftPins.tag
    $target = [string]$draftPins.target_commitish
    $buildCommit = if ($stageName -eq 'stage_a') { [string]$pins.expected.stage_a.product_commit } else { [string]$pins.expected.stage_b.product_commit }
    try {
        $draft = Get-Draft -Tag $tag
        if (-not $draft) { throw "draft '$tag' is not visible to a read token" }
        Check ("F_{0}_draft_only" -f $stageName) (($draft.draft -eq $true) -and ($draft.prerelease -ne $true)) "draft=$($draft.draft) prerelease=$($draft.prerelease)"
        Check ("F_{0}_release_id" -f $stageName) ([int64]$draft.id -eq [int64]$draftPins.release_id) "id=$($draft.id) pinned=$($draftPins.release_id)"
        Check ("F_{0}_asset_count" -f $stageName) (@($draft.assets).Count -eq [int]$draftPins.asset_count) "count=$(@($draft.assets).Count) pinned=$($draftPins.asset_count)"
        Check ("F_{0}_target" -f $stageName) ([string]$draft.target_commitish -eq $target) "draft=$($draft.target_commitish) pinned=$target"
        Check ("F_{0}_target_is_product_commit" -f $stageName) ($target -eq $buildCommit) "pinned target=$target product=$buildCommit"
        $tagProbe = Invoke-WebRequest -Uri "$api/repos/$ExpectedRepo/git/ref/tags/$([uri]::EscapeDataString($tag))" -Headers $jsonHeaders -SkipHttpErrorCheck
        Check ("F_{0}_public_tag_absent" -f $stageName) ($tagProbe.StatusCode -eq 404) "status=$($tagProbe.StatusCode)"
        $draftInfo[$stageName] = [ordered]@{
            tag = $tag
            id = $draft.id
            target_commitish = [string]$draft.target_commitish
            draft = [bool]$draft.draft
            assets = @($draft.assets | ForEach-Object { $_.name })
        }
    } catch {
        Check ("F_{0}_draft" -f $stageName) $false $_.Exception.Message
        continue
    }

    $entries = @(
        @{ node = $stagePins.installer; label = ('{0}_installer' -f $stageName) },
        @{ node = $stagePins.manifest; label = ('{0}_manifest' -f $stageName) },
        @{ node = $stagePins.checksums; label = ('{0}_sums' -f $stageName) },
        @{ node = $stagePins.signature; label = ('{0}_sig' -f $stageName) }
    )
    if ($stageName -eq 'stage_b') {
        $entries += @(
            @{ node = $stagePins.base_manifest; label = 'stage_b_base_manifest' },
            @{ node = $stagePins.payload; label = 'stage_b_payload' },
            @{ node = $stagePins.envelope; label = 'stage_b_envelope' }
        )
    }
    foreach ($entry in $entries) {
        Download-Pinned -Release $draft -Name ([string]$entry.node.name) -Bytes ([int64]$entry.node.bytes) -Sha ([string]$entry.node.sha256) -Label $entry.label -Id ([int64]$entry.node.id)
    }

    # REST digest/size must agree with the frozen pin before download.
    foreach ($entry in $entries) {
        $name = [string]$entry.node.name
        $asset = @($draft.assets) | Where-Object { $_.name -eq $name } | Select-Object -First 1
        if (-not $asset) { Check ("F_{0}_rest_{1}" -f $stageName, $name) $false 'missing from draft'; continue }
        $digest = ([string]$asset.digest) -replace '^sha256:', '' -replace '^sha256-', ''
        $ok = ($digest.ToLowerInvariant() -eq ([string]$entry.node.sha256).ToLowerInvariant()) -and ([int64]$asset.size -eq [int64]$entry.node.bytes) -and ([int64]$asset.id -eq [int64]$entry.node.id)
        Check ("F_{0}_rest_{1}" -f $stageName, $name) $ok "id=$($asset.id) digest=$digest size=$($asset.size)"
    }
}

# Full-only bridge: no payload/envelope in the 0.9.12 draft, and no stale 0.9.11 base manifest.
$stageADraft = Get-Draft -Tag ([string]$pins.draft.stage_a.tag)
if ($stageADraft) {
    $names = @($stageADraft.assets | ForEach-Object { [string]$_.name })
    Check 'F_bridge_no_payload' (-not (@($names | Where-Object { $_ -match '^ClipperPayload-' }).Count -gt 0)) ('found=' + (@($names | Where-Object { $_ -match '^ClipperPayload-' }) -join ','))
    Check 'F_bridge_no_stale_base' (-not ($names -contains 'ClipperManifest-0.9.11.json')) 'no stale 0.9.11 base manifest'
}

$token = $null
$jsonHeaders = $null
$binHeaders = $null
Remove-Item Env:GITHUB_TOKEN -ErrorAction SilentlyContinue
Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue

$handoff = [ordered]@{
    ok = ($script:Fail -eq 0)
    repository = $ExpectedRepo
    ref = $ExpectedRef
    baseline_tag = [string]$pins.baseline.tag
    drafts = $draftInfo
    fetched_assets = @(Get-ChildItem -LiteralPath $OutDir -File | Sort-Object Name | ForEach-Object {
        [ordered]@{ name = $_.Name; bytes = $_.Length; sha256 = (Sha256 $_.FullName) }
    })
    generated_at = (Get-Date).ToUniversalTime().ToString('o')
}
$handoff | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path (Split-Path -Parent $OutDir) 'input-assets.json') -Encoding utf8NoBOM
Write-Log "fetch summary ok=$($handoff.ok) failures=$($script:Fail)"
if ($script:Fail -eq 0) { exit 0 } else { exit 1 }
