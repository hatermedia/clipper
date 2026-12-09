#requires -Version 7.0
<#
  FETCH-ONLY job step. Downloads the draft release assets and verifies them
  against pins.json. It NEVER starts an executable: HTTP reads + SHA-256 only.

  Draft visibility: a read-only token usually cannot see a DRAFT, so this job is
  granted `contents: write` at the JOB level only.

  Baseline sourcing: the candidate (0.9.10) MUST come from the draft and fails
  closed if absent. The 0.9.9 baseline is taken from the draft when the manager
  staged it there, and otherwise from the public v0.9.9 release. Either way the
  bytes are gated by the exact pins.json SHA-256, so the source cannot change
  what is accepted.

  Redirect handling: Invoke-WebRequest follows the redirect and (by default)
  strips Authorization on a cross-host redirect, so the token is never sent to
  the object-storage host. We do NOT use -MaximumRedirection 0 (it throws
  InvalidOperationException on 3xx in PowerShell 7).
#>
[CmdletBinding()]
param(
    [string]$PinsPath = (Join-Path $PSScriptRoot 'pins.json'),
    [string]$OutDir = (Join-Path $env:RUNNER_TEMP 'clipper-assets'),
    [string]$ExpectedRepo = 'hatermedia/clipper',
    [string]$ExpectedRef = 'refs/heads/qa/accept-0.9.10-309de5d'
)

$ErrorActionPreference = 'Stop'
$script:Fail = 0
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$script:Log = Join-Path $OutDir 'fetch.log'

function Write-Log { param([string]$M)
    $line = "$((Get-Date).ToString('HH:mm:ss.fff')) $M"
    Add-Content -LiteralPath $script:Log -Value $line -Encoding utf8
    Write-Host $line
}
function Check { param([string]$Name, [bool]$Ok, [string]$Detail = '')
    if (-not $Ok) { $script:Fail++ }
    Write-Log ("CHECK {0} = {1}{2}" -f $Name, $(if ($Ok) { 'PASS' } else { 'FAIL' }), $(if ($Detail) { " :: $Detail" } else { '' }))
}
function Sha256 { param([string]$Path) (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }

$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json

Write-Log "fetch start os=$env:RUNNER_OS repo=$env:GITHUB_REPOSITORY ref=$env:GITHUB_REF"

Check 'F_github_actions' ($env:GITHUB_ACTIONS -eq 'true') "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
Check 'F_runner_environment' ($env:RUNNER_ENVIRONMENT -eq 'github-hosted') "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
Check 'F_repository' ($env:GITHUB_REPOSITORY -eq $ExpectedRepo) "GITHUB_REPOSITORY=$env:GITHUB_REPOSITORY"
Check 'F_ref' ($env:GITHUB_REF -eq $ExpectedRef) "GITHUB_REF=$env:GITHUB_REF"
Check 'F_runner_temp' (-not [string]::IsNullOrWhiteSpace($env:RUNNER_TEMP)) "RUNNER_TEMP=$env:RUNNER_TEMP"
Check 'F_token_present' (-not [string]::IsNullOrWhiteSpace($env:GITHUB_TOKEN)) 'token is never printed'
Check 'F_release_tag' (-not [string]::IsNullOrWhiteSpace($env:ACCEPT_RELEASE_TAG)) "tag=$env:ACCEPT_RELEASE_TAG"
$outFull = [IO.Path]::GetFullPath($OutDir)
$tmpFull = ''
try { $tmpFull = [IO.Path]::GetFullPath([string]$env:RUNNER_TEMP) } catch { }
Check 'F_out_under_temp' ($tmpFull -ne '' -and $outFull.StartsWith($tmpFull, [StringComparison]::OrdinalIgnoreCase)) "out=$outFull"

if ($script:Fail -gt 0) {
    Write-Log 'REFUSED: fetch guard failed; nothing downloaded.'
    [ordered]@{ ok = $false; refused = $true; stage = 'fetch-guard' } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $OutDir 'input-assets.json') -Encoding utf8
    exit 1
}

$api = 'https://api.github.com'
$apiVersion = '2022-11-28'
$token = $env:GITHUB_TOKEN
$jsonHeaders = @{ Authorization = "Bearer $token"; Accept = 'application/vnd.github+json'; 'X-GitHub-Api-Version' = $apiVersion }
$binHeaders  = @{ Authorization = "Bearer $token"; Accept = 'application/octet-stream'; 'X-GitHub-Api-Version' = $apiVersion }

# ---------------------------------------------------------------- resolve draft
$release = $null
try {
    $all = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases?per_page=100" -Headers $jsonHeaders -Method Get
    $release = $all | Where-Object { $_.tag_name -eq $env:ACCEPT_RELEASE_TAG } | Select-Object -First 1
    if (-not $release) { throw "tag '$env:ACCEPT_RELEASE_TAG' not visible; a read-only token cannot see drafts (this job runs with contents: write)" }
    if ($release.draft -ne $true) { throw "release is not a draft (draft=$($release.draft)); refusing" }
    Check 'F_release_draft_found' $true "id=$($release.id) tag=$($release.tag_name) assets=$(@($release.assets).Count)"
} catch {
    Check 'F_release_draft_found' $false $_.Exception.Message
    [ordered]@{ ok = $false; refused = $true; stage = 'fetch-release'; error = "$($_.Exception.Message)" } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $OutDir 'input-assets.json') -Encoding utf8
    exit 1
}

# ---------------------------------------------------------------- baseline source
# Candidate assets MUST be in the draft. Baseline may be in the draft, else the
# public tag for that exact version. Bytes are always gated by pins.json.
$draftNames = @($release.assets | ForEach-Object { $_.name })
$baselineWanted = @($pins.baseline.installer.name, $pins.baseline.manifest.name)
$baselineInDraft = $true
foreach ($n in $baselineWanted) { if ($draftNames -notcontains $n) { $baselineInDraft = $false } }

$baselineAssets = $release.assets
$baselineSource = 'draft'
if (-not $baselineInDraft) {
    $baseTag = "v$($pins.baseline.version)"
    try {
        $pub = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases/tags/$baseTag" -Headers $jsonHeaders -Method Get
        $baselineAssets = $pub.assets
        $baselineSource = "public:$baseTag"
        Check 'F_baseline_fallback' $true "draft lacks $($baselineWanted -join ', '); using public $baseTag (pins still enforced)"
    } catch {
        Check 'F_baseline_fallback' $false "draft lacks baseline and public $baseTag lookup failed: $($_.Exception.Message)"
    }
}
$draftNames | ForEach-Object { Write-Log "draft asset: $_" }

# ---------------------------------------------------------------- download
function Save-Asset {
    param($Assets, [string]$Name, [string]$OutFile, [string]$Source)
    $asset = @($Assets) | Where-Object { $_.name -eq $Name } | Select-Object -First 1
    if (-not $asset) { throw "asset '$Name' not present in $Source" }
    # Follow the redirect normally. PowerShell strips Authorization on a
    # cross-host redirect unless told otherwise, so the storage URL is fetched
    # without the token.
    Invoke-WebRequest -Uri "$api/repos/$ExpectedRepo/releases/assets/$($asset.id)" `
        -Headers $binHeaders -OutFile $OutFile -MaximumRedirection 5 `
        -PreserveAuthorizationOnRedirect:$false
    if (-not (Test-Path -LiteralPath $OutFile)) { throw "asset '$Name' did not land on disk" }
}

$plan = @(
    @{ name = $pins.baseline.installer.name;  assets = $baselineAssets; source = $baselineSource },
    @{ name = $pins.baseline.manifest.name;   assets = $baselineAssets; source = $baselineSource },
    @{ name = $pins.candidate.installer.name; assets = $release.assets; source = 'draft' },
    @{ name = $pins.candidate.manifest.name;  assets = $release.assets; source = 'draft' },
    @{ name = $pins.candidate.checksums.name; assets = $release.assets; source = 'draft' },
    @{ name = $pins.candidate.signature.name; assets = $release.assets; source = 'draft' }
)
foreach ($p in $plan) {
    $dest = Join-Path $OutDir $p.name
    try {
        Save-Asset -Assets $p.assets -Name $p.name -OutFile $dest -Source $p.source
        Check "F_download_$($p.name)" $true "$((Get-Item $dest).Length) B from $($p.source)"
    } catch {
        Check "F_download_$($p.name)" $false $_.Exception.Message
    }
}

$token = $null; $jsonHeaders = $null; $binHeaders = $null
Remove-Item Env:GITHUB_TOKEN -ErrorAction SilentlyContinue
Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue

# ---------------------------------------------------------------- pins
$pairs = @(
    @{ key = 'baseline_installer';  name = $pins.baseline.installer.name;  sha = $pins.baseline.installer.sha256 },
    @{ key = 'baseline_manifest';   name = $pins.baseline.manifest.name;   sha = $pins.baseline.manifest.sha256 },
    @{ key = 'candidate_installer'; name = $pins.candidate.installer.name; sha = $pins.candidate.installer.sha256 },
    @{ key = 'candidate_manifest';  name = $pins.candidate.manifest.name;  sha = $pins.candidate.manifest.sha256 },
    @{ key = 'candidate_checksums'; name = $pins.candidate.checksums.name; sha = $pins.candidate.checksums.sha256 }
)
$manifestFiles = @()
foreach ($p in $pairs) {
    $f = Join-Path $OutDir $p.name
    $ok = (Test-Path -LiteralPath $f) -and ((Sha256 $f) -eq ([string]$p.sha).ToLowerInvariant())
    Check "F_pin_$($p.key)" $ok $p.name
    if (Test-Path -LiteralPath $f) {
        $manifestFiles += [ordered]@{ name = $p.name; bytes = (Get-Item $f).Length; sha256 = (Sha256 $f) }
    }
}

$sumPath = Join-Path $OutDir $pins.candidate.checksums.name
if (Test-Path -LiteralPath $sumPath) {
    $sums = Get-Content -LiteralPath $sumPath -Raw
    Check 'F_checksums_list_installer' ($sums -match [regex]::Escape($pins.candidate.installer.sha256))
    Check 'F_checksums_list_manifest' ($sums -match [regex]::Escape($pins.candidate.manifest.sha256))
} else {
    Check 'F_checksums_list_installer' $false 'checksums file missing'
    Check 'F_checksums_list_manifest' $false 'checksums file missing'
}

# ---------------------------------------------------------------- signature
$sigPath = Join-Path $OutDir $pins.candidate.signature.name
$verifier = Join-Path $PSScriptRoot 'verify-signature.py'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$py = (Get-Command python3 -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python -ErrorAction SilentlyContinue).Source }
$sigOk = $false
if ($py -and (Test-Path $sigPath) -and (Test-Path $sumPath)) {
    $out = & $py $verifier $sumPath $sigPath $repoRoot 2>&1
    Write-Log "signature verifier: $($out -join ' | ')"
    $sigOk = ($LASTEXITCODE -eq 0)
}
Check 'F_signature_verified' $sigOk 'Ed25519 over SHA256SUMS-0.9.10.txt'

$candMan = Join-Path $OutDir $pins.candidate.manifest.name
if (Test-Path -LiteralPath $candMan) {
    $m = Get-Content -LiteralPath $candMan -Raw | ConvertFrom-Json
    Check 'F_manifest_shape' ($m.version -eq $pins.candidate.version -and @($m.files).Count -gt 1000 -and [int64]$m.total_bytes -gt 0) "files=$(@($m.files).Count) bytes=$($m.total_bytes)"
} else { Check 'F_manifest_shape' $false 'manifest missing' }

$handoff = [ordered]@{
    ok = ($script:Fail -eq 0)
    release_tag = $env:ACCEPT_RELEASE_TAG
    release_id = $release.id
    baseline_source = $baselineSource
    repository = $env:GITHUB_REPOSITORY
    ref = $env:GITHUB_REF
    candidate_commit = $pins.candidate.commit
    files = $manifestFiles
    generated_at = (Get-Date).ToString('o')
}
$handoff | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $OutDir 'input-assets.json') -Encoding utf8
Write-Log "fetch summary ok=$($handoff.ok) failures=$($script:Fail)"
if ($script:Fail -eq 0) { exit 0 } else { exit 1 }
