#requires -Version 7.0
<#
  Download and pin-verify the exact public Clipper 0.9.8 and 0.9.10 release
  assets used by the launcher-refusal acceptance.

  * No GitHub token, no API call: public release download URLs only.
  * Refuses any file that does not match pins.json (name, size, SHA-256).
  * 0.9.8 is checksum-pinned only (the public release has no manifest and no
    Ed25519 .sig asset). 0.9.10 additionally has its checksums signed and the
    detached Ed25519 signature is verified with the checkout's own stdlib code.
  * Records Authenticode status as evidence and refuses an unexpected status.
  * Never starts an executable.
#>
[CmdletBinding()]
param(
    [string]$PinsPath = (Join-Path $PSScriptRoot 'pins.json'),
    [string]$OutDir = (Join-Path $env:RUNNER_TEMP 'clipper-refusal-assets'),
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
)

$ErrorActionPreference = 'Stop'

function Write-Log {
    param([string]$Message)
    Write-Host "$((Get-Date).ToString('HH:mm:ss.fff')) $Message"
}

function Get-Sha256 {
    param([string]$Path)
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-FileSize {
    param([string]$Path)
    (Get-Item -LiteralPath $Path).Length
}

function Assert-Asset {
    param(
        [string]$Name,
        [string]$Path,
        [string]$Sha256,
        [int64]$Bytes
    )
    if (-not (Test-Path -LiteralPath $Path)) { throw "missing asset: $Name" }
    $actualBytes = Get-FileSize $Path
    if ($actualBytes -ne $Bytes) { throw "size mismatch for $Name : $actualBytes != $Bytes" }
    $actualSha = Get-Sha256 $Path
    if ($actualSha -ne $Sha256.ToLowerInvariant()) {
        throw "SHA-256 mismatch for $Name : $actualSha != $Sha256"
    }
    Write-Log "PIN OK $Name bytes=$actualBytes sha256=$actualSha"
}

function Invoke-Download {
    param([string]$Uri, [string]$OutFile)
    $attempts = 3
    for ($i = 1; $i -le $attempts; $i++) {
        try {
            Invoke-WebRequest -UseBasicParsing -MaximumRedirection 5 -Uri $Uri -OutFile $OutFile
            return
        } catch {
            if ($i -eq $attempts) { throw }
            Write-Log "download attempt $i failed for $Uri : $($_.Exception.Message); retrying"
            Start-Sleep -Seconds (5 * $i)
        }
    }
}

# ---------------------------------------------------------------------
# Guards: no credentials, expected repo/ref when running in Actions
# ---------------------------------------------------------------------
foreach ($name in 'GITHUB_TOKEN', 'GH_TOKEN') {
    if (-not [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name))) {
        throw "refusing to run with $name in the environment"
    }
}

$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
$exp = $pins.expected
if ($env:GITHUB_ACTIONS -eq 'true') {
    if ($env:GITHUB_REPOSITORY -ne $exp.repository) { throw "wrong repository: $env:GITHUB_REPOSITORY" }
    if ($env:GITHUB_REF -ne $exp.ref) { throw "wrong ref: $env:GITHUB_REF" }
}
if ($env:RUNNER_TEMP) {
    $t = [IO.Path]::GetFullPath($env:RUNNER_TEMP)
    $o = [IO.Path]::GetFullPath($OutDir)
    if (-not $o.StartsWith($t, [StringComparison]::OrdinalIgnoreCase)) {
        throw "OutDir must live under RUNNER_TEMP: $OutDir"
    }
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# ---------------------------------------------------------------------
# Download both releases
# ---------------------------------------------------------------------
$root = [string]$pins.release_url_root
$assets = [System.Collections.Generic.List[object]]::new()

foreach ($release in @(
        [pscustomobject]@{ slot = 'baseline'; tag = $pins.baseline.tag
            items = @($pins.baseline.installer, $pins.baseline.checksums) },
        [pscustomobject]@{ slot = 'candidate'; tag = $pins.candidate.tag
            items = @($pins.candidate.installer, $pins.candidate.manifest, $pins.candidate.checksums, $pins.candidate.signature) }
    )) {
    foreach ($item in $release.items) {
        $name = [string]$item.name
        $uri = "$root/$($release.tag)/$name"
        $path = Join-Path $OutDir $name
        Write-Log "downloading $uri"
        Invoke-Download -Uri $uri -OutFile $path
        Assert-Asset -Name $name -Path $path -Sha256 ([string]$item.sha256) -Bytes ([int64]$item.bytes)
        $assets.Add([ordered]@{
            slot = $release.slot
            tag = $release.tag
            name = $name
            url = $uri
            sha256 = (Get-Sha256 $path)
            bytes = (Get-FileSize $path)
        })
    }
}

# ---------------------------------------------------------------------
# Checksums cross-check
# ---------------------------------------------------------------------
$baseSum = Join-Path $OutDir $pins.baseline.checksums.name
$candSum = Join-Path $OutDir $pins.candidate.checksums.name
$baseSumText = Get-Content -LiteralPath $baseSum -Raw
$candSumText = Get-Content -LiteralPath $candSum -Raw

if ($baseSumText -notmatch [regex]::Escape($pins.baseline.installer.sha256)) {
    throw "0.9.8 SHA256SUMS does not list the pinned installer digest"
}
if ($candSumText -notmatch [regex]::Escape($pins.candidate.installer.sha256)) {
    throw "0.9.10 SHA256SUMS does not list the pinned installer digest"
}
if ($candSumText -notmatch [regex]::Escape($pins.candidate.manifest.sha256)) {
    throw "0.9.10 SHA256SUMS does not list the pinned manifest digest"
}
Write-Log 'checksum files list the pinned installer/manifest digests'

# ---------------------------------------------------------------------
# Ed25519 signature over the 0.9.10 checksums (checkout's stdlib verifier)
# ---------------------------------------------------------------------
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
$pyArgs = @()
if (-not $py) {
    $pyLauncher = (Get-Command py -ErrorAction SilentlyContinue).Source
    if ($pyLauncher) { $py = $pyLauncher; $pyArgs = @('-3') }
}
if (-not $py) { throw 'no Python interpreter found for the Ed25519 verifier' }

$verifier = Join-Path $PSScriptRoot 'verify-signature.py'
$sigPath = Join-Path $OutDir $pins.candidate.signature.name
$sigOutput = & $py @pyArgs $verifier $candSum $sigPath $RepoRoot 2>&1
$sigExit = $LASTEXITCODE
Write-Log "signature verifier exit=$sigExit output=$($sigOutput -join ' | ')"
if ($sigExit -ne 0) { throw 'detached Ed25519 signature over SHA256SUMS-0.9.10.txt did not verify' }
if (($sigOutput -join "`n") -notmatch 'signature_ok=True') { throw 'signature verifier did not report success' }

$declaredKeys = (($sigOutput -join "`n") | Select-String -Pattern ' keys=([0-9a-f,]+)' -AllMatches).Matches
if (-not $declaredKeys -or $declaredKeys[0].Groups[1].Value -ne [string]$pins.pinned_public_key) {
    throw "checkout public keys do not equal the pinned key: $($declaredKeys[0].Groups[1].Value)"
}
Write-Log "Ed25519 OK pinned_key=$($pins.pinned_public_key)"

# ---------------------------------------------------------------------
# Authenticode: exact published artifact status is pinned as evidence
# ---------------------------------------------------------------------
$auth = [ordered]@{}
foreach ($slot in 'baseline', 'candidate') {
    $installer = Join-Path $OutDir ([string]$pins.$slot.installer.name)
    $status = (Get-AuthenticodeSignature -LiteralPath $installer).Status.ToString()
    $auth[$slot] = $status
    Write-Log "Authenticode $slot=$status"
    if ($status -ne [string]$pins.$slot.authenticode) {
        throw "$slot installer Authenticode status $status != pinned $($pins.$slot.authenticode)"
    }
}

# ---------------------------------------------------------------------
# Handoff manifest
# ---------------------------------------------------------------------
$gitHead = ''
try { $gitHead = (& git -C $RepoRoot rev-parse HEAD 2>$null).Trim() } catch { }

$handoff = [ordered]@{
    schema = 1
    fetched_at = (Get-Date).ToUniversalTime().ToString('o')
    runner_os = $env:RUNNER_OS
    runner_arch = $env:RUNNER_ARCH
    qa_checkout_head = $gitHead
    expected = [ordered]@{
        repository = $exp.repository
        ref = $exp.ref
        source_tag = $exp.source_tag
        source_commit = $exp.source_commit
    }
    pinned_public_key = $pins.pinned_public_key
    authenticode = $auth
    assets = $assets
}
$handoffPath = Join-Path $OutDir 'input-assets.json'
$handoff | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $handoffPath -Encoding utf8
Write-Log "handoff written: $handoffPath"
