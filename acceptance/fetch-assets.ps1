#requires -Version 7.0
<#
  FETCH-ONLY job step. Downloads the private Draft release assets and verifies
  them against pins.json. It NEVER starts an executable: it only performs HTTP
  reads and SHA-256 hashing. Runs on ubuntu-latest (pwsh is preinstalled).

  GitHub draft visibility: a read-only token frequently cannot see draft
  releases, so this job is granted `contents: write` at the JOB level only. The
  token is used solely for the GitHub API; asset downloads follow the redirect
  and the storage URL is fetched WITHOUT the token. No secret is introduced.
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
$script:Log = Join-Path $OutDir 'fetch.log'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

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
$exp = $pins.expected

Write-Log "fetch start os=$env:RUNNER_OS repo=$env:GITHUB_REPOSITORY ref=$env:GITHUB_REF"

# --- route guards (fetch side)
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

# --- resolve the draft
$api = 'https://api.github.com'
$apiVersion = '2022-11-28'
$token = $env:GITHUB_TOKEN
$headers = @{ Authorization = "Bearer $token"; Accept = 'application/vnd.github+json'; 'X-GitHub-Api-Version' = $apiVersion }

$release = $null
try {
    $all = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases?per_page=100" -Headers $headers -Method Get
    $release = $all | Where-Object { $_.tag_name -eq $env:ACCEPT_RELEASE_TAG } | Select-Object -First 1
    if (-not $release) { throw "tag '$env:ACCEPT_RELEASE_TAG' not visible; a read-only token cannot see drafts (this job is meant to run with contents: write)" }
    if ($release.draft -ne $true) { throw "release is not a draft (draft=$($release.draft)); refusing" }
    Check 'F_release_draft_found' $true "tag=$($release.tag_name) assets=$(@($release.assets).Count)"
} catch {
    Check 'F_release_draft_found' $false $_.Exception.Message
    [ordered]@{ ok = $false; refused = $true; stage = 'fetch-release'; error = "$($_.Exception.Message)" } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $OutDir 'input-assets.json') -Encoding utf8
    exit 1
}

# --- download (no execution)
function Save-Asset {
    param([string]$Name, [string]$OutFile)
    $asset = @($release.assets) | Where-Object { $_.name -eq $Name } | Select-Object -First 1
    if (-not $asset) { throw "asset '$Name' not present in draft" }
    $r = Invoke-WebRequest -Uri "$api/repos/$ExpectedRepo/releases/assets/$($asset.id)" -Headers @{
        Authorization = "Bearer $token"; Accept = 'application/octet-stream'; 'X-GitHub-Api-Version' = $apiVersion
    } -MaximumRedirection 0 -SkipHttpErrorCheck
    if ($r.StatusCode -ge 300 -and $r.StatusCode -lt 400) {
        $loc = [string]$r.Headers.Location
        if ([string]::IsNullOrWhiteSpace($loc)) { throw "no redirect Location for '$Name'" }
        Invoke-WebRequest -Uri $loc -OutFile $OutFile   # storage URL, no token
    } elseif ($r.StatusCode -eq 200) {
        Invoke-WebRequest -Uri "$api/repos/$ExpectedRepo/releases/assets/$($asset.id)" -Headers @{
            Authorization = "Bearer $token"; Accept = 'application/octet-stream'; 'X-GitHub-Api-Version' = $apiVersion
        } -OutFile $OutFile
    } else {
        throw "download '$Name' failed HTTP $($r.StatusCode)"
    }
    if (-not (Test-Path -LiteralPath $OutFile)) { throw "asset '$Name' did not land on disk" }
}

$names = @(
    $pins.baseline.installer.name, $pins.baseline.manifest.name,
    $pins.candidate.installer.name, $pins.candidate.manifest.name,
    $pins.candidate.checksums.name, $pins.candidate.signature.name
)
foreach ($n in $names) {
    $dest = Join-Path $OutDir $n
    try { Save-Asset $n $dest; Check "F_download_$n" $true "$((Get-Item $dest).Length) B" }
    catch { Check "F_download_$n" $false $_.Exception.Message }
}

# token no longer needed anywhere
$token = $null; $headers = $null
Remove-Item Env:GITHUB_TOKEN -ErrorAction SilentlyContinue
Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue

# --- independent pin verification
$pairs = @(
    @{ key = 'baseline_installer'; name = $pins.baseline.installer.name; sha = $pins.baseline.installer.sha256 },
    @{ key = 'baseline_manifest'; name = $pins.baseline.manifest.name; sha = $pins.baseline.manifest.sha256 },
    @{ key = 'candidate_installer'; name = $pins.candidate.installer.name; sha = $pins.candidate.installer.sha256 },
    @{ key = 'candidate_manifest'; name = $pins.candidate.manifest.name; sha = $pins.candidate.manifest.sha256 },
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

# --- detached signature via the checkout's pure-stdlib verifier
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

# --- manifest shape
$candMan = Join-Path $OutDir $pins.candidate.manifest.name
if (Test-Path -LiteralPath $candMan) {
    $m = Get-Content -LiteralPath $candMan -Raw | ConvertFrom-Json
    Check 'F_manifest_shape' ($m.version -eq $pins.candidate.version -and @($m.files).Count -gt 1000 -and [int64]$m.total_bytes -gt 0) "files=$(@($m.files).Count) bytes=$($m.total_bytes)"
} else { Check 'F_manifest_shape' $false 'manifest missing' }

# --- handoff manifest (evidence; the test job re-verifies every byte)
$handoff = [ordered]@{
    ok = ($script:Fail -eq 0)
    release_tag = $env:ACCEPT_RELEASE_TAG
    repository = $env:GITHUB_REPOSITORY
    ref = $env:GITHUB_REF
    candidate_commit = $pins.candidate.commit
    files = $manifestFiles
    generated_at = (Get-Date).ToString('o')
}
$handoff | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $OutDir 'input-assets.json') -Encoding utf8
Write-Log "fetch summary ok=$($handoff.ok) failures=$($script:Fail)"
if ($script:Fail -eq 0) { exit 0 } else { exit 1 }
