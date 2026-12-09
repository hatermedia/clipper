# fetch-public.ps1 - fetch-only public 0.9.10 bytes for the loopback preflight.
# No draft, no token in the Windows job. Downloads + pin-verifies + verifies the
# detached signature with the checkout's 0.9.10 source. Starts nothing.

param(
    [Parameter(Mandatory = $true)][string]$PinsPath,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [Parameter(Mandatory = $true)][string]$RepoRoot,
    [string]$ExpectedRepo = 'hatermedia/clipper',
    [string]$ExpectedRef = 'refs/heads/qa/preflight-0.9.11-loopback'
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

$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
Write-Log "fetch start os=$env:RUNNER_OS repo=$env:GITHUB_REPOSITORY ref=$env:GITHUB_REF"
Check 'F_github_actions' ($env:GITHUB_ACTIONS -eq 'true') "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
Check 'F_runner_environment' ($env:RUNNER_ENVIRONMENT -eq 'github-hosted') "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
Check 'F_repository' ($env:GITHUB_REPOSITORY -eq $ExpectedRepo) "GITHUB_REPOSITORY=$env:GITHUB_REPOSITORY"
Check 'F_ref' ($env:GITHUB_REF -eq $ExpectedRef) "GITHUB_REF=$env:GITHUB_REF"
Check 'F_no_token_required' $true 'public release only'
$outFull = [IO.Path]::GetFullPath($OutDir)
$tmpFull = [IO.Path]::GetFullPath([string]$env:RUNNER_TEMP)
Check 'F_out_under_temp' ($outFull.StartsWith($tmpFull, [StringComparison]::OrdinalIgnoreCase)) "out=$outFull"
if ($script:Fail -gt 0) { Write-Log 'REFUSED: fetch guard failed.'; exit 1 }

$api = 'https://api.github.com'
$apiVersion = '2022-11-28'
$headers = @{ Accept = 'application/vnd.github+json'; 'X-GitHub-Api-Version' = $apiVersion }
$binHeaders = @{ Accept = 'application/octet-stream'; 'X-GitHub-Api-Version' = $apiVersion }
$release = $null
try {
    $release = Invoke-RestMethod -Uri "$api/repos/$ExpectedRepo/releases/tags/v$($pins.baseline.version)" -Headers $headers -Method Get
    Check 'F_public_release' ($release.tag_name -eq "v$($pins.baseline.version)" -and $release.draft -ne $true -and $release.prerelease -ne $true) "tag=$($release.tag_name)"
} catch {
    Check 'F_public_release' $false $_.Exception.Message
    exit 1
}

$names = @(
    [string]$pins.baseline.installer.name,
    [string]$pins.baseline.manifest.name,
    [string]$pins.baseline.checksums.name,
    [string]$pins.baseline.signature.name
)
foreach ($name in $names) {
    try {
        $asset = @($release.assets) | Where-Object { $_.name -eq $name } | Select-Object -First 1
        if (-not $asset) { throw "asset '$name' is not present in the public release" }
        Invoke-WebRequest -Uri "$api/repos/$ExpectedRepo/releases/assets/$($asset.id)" `
            -Headers $binHeaders -OutFile (Join-Path $OutDir $name) -MaximumRedirection 5 `
            -PreserveAuthorizationOnRedirect:$false
        Check "F_download_$name" $true "$((Get-Item (Join-Path $OutDir $name)).Length) B"
    } catch {
        Check "F_download_$name" $false $_.Exception.Message
    }
}

$pairs = @(
    @{ key = 'installer'; name = $pins.baseline.installer.name; sha = $pins.baseline.installer.sha256; bytes = [int64]$pins.baseline.installer.bytes },
    @{ key = 'manifest'; name = $pins.baseline.manifest.name; sha = $pins.baseline.manifest.sha256; bytes = [int64]$pins.baseline.manifest.bytes },
    @{ key = 'checksums'; name = $pins.baseline.checksums.name; sha = $pins.baseline.checksums.sha256; bytes = [int64]$pins.baseline.checksums.bytes },
    @{ key = 'signature'; name = $pins.baseline.signature.name; sha = $pins.baseline.signature.sha256; bytes = [int64]$pins.baseline.signature.bytes }
)
foreach ($p in $pairs) {
    $path = Join-Path $OutDir ([string]$p.name)
    if (-not (Test-Path -LiteralPath $path)) { Check ("F_pin_" + $p.key) $false 'missing'; continue }
    $ok = ((Get-Item $path).Length -eq [int64]$p.bytes) -and ((Sha256 $path) -eq ([string]$p.sha).ToLowerInvariant())
    Check ("F_pin_" + $p.key) $ok ([string]$p.name)
}

$sumPath = Join-Path $OutDir ([string]$pins.baseline.checksums.name)
if (Test-Path -LiteralPath $sumPath) {
    $sums = Get-Content -LiteralPath $sumPath -Raw
    Check 'F_sums_list_installer' ($sums -match [regex]::Escape([string]$pins.baseline.installer.sha256))
    Check 'F_sums_list_manifest' ($sums -match [regex]::Escape([string]$pins.baseline.manifest.sha256))
}
$py = (Get-Command python3 -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python -ErrorAction SilentlyContinue).Source }
if ($py -and (Test-Path $sumPath)) {
    $out = & $py (Join-Path $PSScriptRoot 'verify_signature.py') $sumPath (Join-Path $OutDir ([string]$pins.baseline.signature.name)) $RepoRoot 2>&1
    Write-Log (($out | Out-String).Trim())
    Check 'F_signature_verified' ($LASTEXITCODE -eq 0) 'Ed25519 over the public 0.9.10 checksums'
} else {
    Check 'F_signature_verified' $false 'python or checksums missing'
}

$handoff = [ordered]@{
    ok = ($script:Fail -eq 0)
    repository = $ExpectedRepo
    ref = $ExpectedRef
    release_tag = [string]$release.tag_name
    files = @(Get-ChildItem -LiteralPath $OutDir -File | Sort-Object Name | ForEach-Object { [ordered]@{ name = $_.Name; bytes = $_.Length; sha256 = (Sha256 $_.FullName) } })
    generated_at = (Get-Date).ToString('o')
}
$handoff | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path (Split-Path -Parent $OutDir) 'input.json') -Encoding utf8
Write-Log "fetch summary ok=$($handoff.ok) failures=$($script:Fail)"
if ($script:Fail -eq 0) { exit 0 } else { exit 1 }
