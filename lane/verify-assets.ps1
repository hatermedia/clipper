# verify-assets.ps1 - fail-closed pin, checksum, signature and envelope check.
# Runs in both the fetch and accept jobs. It never starts an executable.

param(
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [string]$PinsPath = (Join-Path $PSScriptRoot '..\pins.json'),
    [string]$ReportPath = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\common.ps1')
. (Join-Path $PSScriptRoot 'lib\verify.ps1')

$dir = [IO.Path]::GetFullPath($AssetsDir).TrimEnd('\')
$fail = New-Object System.Collections.ArrayList
$detail = [ordered]@{}

function Add-Fail { param([string]$M) [void]$fail.Add($M); Write-Host ('FAIL ' + $M) }
function Find-Python {
    foreach ($name in @('python', 'python3', 'py')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

$pins = Read-Json $PinsPath
if (-not $pins) {
    Add-Fail ('pins unreadable: ' + $PinsPath)
    [ordered]@{ ok = $false; failures = @($fail) } | ConvertTo-Json -Depth 6
    exit 1
}

$ph = Test-PinsPlaceholders $pins
if (-not $ph.ok) {
    foreach ($p in $ph.problems) { Add-Fail ('pins placeholder: ' + $p) }
    [ordered]@{ ok = $false; failures = @($fail) } | ConvertTo-Json -Depth 6
    exit 1
}

# Exact expected names (baseline manifest and base manifest can be the same file).
$expected = [ordered]@{
    baseline_installer = [string]$pins.baseline.installer.name
    baseline_manifest  = [string]$pins.baseline.manifest.name
    baseline_sums      = [string]$pins.baseline.checksums.name
    baseline_sig       = [string]$pins.baseline.signature.name
    payload            = [string]$pins.candidate.payload.name
    envelope           = [string]$pins.candidate.envelope.name
    base_manifest      = [string]$pins.candidate.base_manifest.name
    target_sums        = [string]$pins.candidate.checksums.name
    target_sig         = [string]$pins.candidate.signature.name
    fallback_installer = [string]$pins.candidate.installer.name
    fallback_manifest  = [string]$pins.candidate.manifest.name
}
$allowed = @{}
foreach ($k in $expected.Keys) { $allowed[$expected[$k].ToLowerInvariant()] = $true }

foreach ($item in @(Get-ChildItem -LiteralPath $dir -File -Force)) {
    if ($allowed.ContainsKey($item.Name.ToLowerInvariant())) { continue }
    if ($item.Name -match '(?i)(seed|\.key$|private|secret)') {
        Add-Fail ('forbidden secret-like file: ' + $item.Name)
    } else {
        Add-Fail ('unexpected asset: ' + $item.Name)
    }
}

$pinPairs = @(
    @{ key = 'baseline_installer'; name = $pins.baseline.installer.name; sha = $pins.baseline.installer.sha256; bytes = [int64]$pins.baseline.installer.bytes },
    @{ key = 'baseline_manifest';  name = $pins.baseline.manifest.name;  sha = $pins.baseline.manifest.sha256;  bytes = [int64]$pins.baseline.manifest.bytes },
    @{ key = 'baseline_sums';      name = $pins.baseline.checksums.name; sha = $pins.baseline.checksums.sha256; bytes = [int64]$pins.baseline.checksums.bytes },
    @{ key = 'baseline_sig';       name = $pins.baseline.signature.name; sha = $pins.baseline.signature.sha256; bytes = [int64]$pins.baseline.signature.bytes },
    @{ key = 'payload';            name = $pins.candidate.payload.name;  sha = $pins.candidate.payload.sha256;  bytes = [int64]$pins.candidate.payload.bytes },
    @{ key = 'envelope';           name = $pins.candidate.envelope.name; sha = $pins.candidate.envelope.sha256; bytes = [int64]$pins.candidate.envelope.bytes },
    @{ key = 'base_manifest';      name = $pins.candidate.base_manifest.name; sha = $pins.candidate.base_manifest.sha256; bytes = [int64]$pins.candidate.base_manifest.bytes },
    @{ key = 'target_sums';        name = $pins.candidate.checksums.name; sha = $pins.candidate.checksums.sha256; bytes = [int64]$pins.candidate.checksums.bytes },
    @{ key = 'target_sig';         name = $pins.candidate.signature.name; sha = $pins.candidate.signature.sha256; bytes = [int64]$pins.candidate.signature.bytes },
    @{ key = 'fallback_installer'; name = $pins.candidate.installer.name; sha = $pins.candidate.installer.sha256; bytes = [int64]$pins.candidate.installer.bytes },
    @{ key = 'fallback_manifest';  name = $pins.candidate.manifest.name;  sha = $pins.candidate.manifest.sha256;  bytes = [int64]$pins.candidate.manifest.bytes }
)

$hashes = [ordered]@{}
foreach ($p in $pinPairs) {
    $path = Join-Path $dir ([string]$p.name)
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Add-Fail ('missing: ' + $p.name); continue }
    $item = Get-Item -LiteralPath $path
    if ([int64]$item.Length -ne [int64]$p.bytes) {
        Add-Fail ('size mismatch: ' + $p.name + ' expected=' + $p.bytes + ' actual=' + $item.Length)
    }
    $actual = Get-Sha256 $path
    $hashes[$p.key] = $actual
    if ($actual -ne ([string]$p.sha).ToLowerInvariant()) {
        Add-Fail ('hash mismatch: ' + $p.name + ' expected=' + $p.sha + ' actual=' + $actual)
    }
}

$py = Find-Python
if (-not $py) { Add-Fail 'python not found (signature and envelope checks need it)' }

# Baseline checksums sign the exact published installer + manifest.
$baseSumsPath = Join-Path $dir ([string]$pins.baseline.checksums.name)
if (Test-Path -LiteralPath $baseSumsPath) {
    $bs = Get-SumsMap $baseSumsPath
    foreach ($name in @([string]$pins.baseline.installer.name, [string]$pins.baseline.manifest.name)) {
        if (-not $bs.ContainsKey($name.ToLowerInvariant())) { Add-Fail ('baseline sums do not list ' + $name) }
    }
}

# Target checksums must cover the compact trio and the fallback pair.
$targetSumsPath = Join-Path $dir ([string]$pins.candidate.checksums.name)
if (Test-Path -LiteralPath $targetSumsPath) {
    $ts = Get-SumsMap $targetSumsPath
    $cov = Test-TargetSumsCoverage -Sums $ts -Pins $pins
    foreach ($p in $cov.problems) { Add-Fail $p }
    foreach ($p in $pinPairs) {
        if ($p.key -in @('baseline_installer', 'baseline_manifest', 'baseline_sums', 'baseline_sig')) { continue }
        $key = [string]$p.name
        if ($ts.ContainsKey($key.ToLowerInvariant()) -and $ts[$key.ToLowerInvariant()] -ne ([string]$p.sha).ToLowerInvariant()) {
            Add-Fail ('target sums digest differs from pin: ' + $key)
        }
    }
}

if ($py) {
    $tool = Join-Path $PSScriptRoot 'tools\verify-signature.py'
    foreach ($pair in @(
        @{ label = 'baseline'; sums = $pins.baseline.checksums.name; sig = $pins.baseline.signature.name },
        @{ label = 'target';   sums = $pins.candidate.checksums.name; sig = $pins.candidate.signature.name }
    )) {
        $sums = Join-Path $dir ([string]$pair.sums)
        $sig = Join-Path $dir ([string]$pair.sig)
        if (-not (Test-Path -LiteralPath $sums) -or -not (Test-Path -LiteralPath $sig)) { Add-Fail ($pair.label + ' sums/sig missing'); continue }
        $out = & $py $tool $sums $sig ([string]$pins.pinned_public_key) 2>&1
        Write-Host (($out | Out-String).Trim())
        if ($LASTEXITCODE -ne 0) { Add-Fail ($pair.label + ' signature verification failed') }
    }

    $envTool = Join-Path $PSScriptRoot 'tools\verify-envelope.py'
    $envOut = & $py $envTool `
        --envelope (Join-Path $dir ([string]$pins.candidate.envelope.name)) `
        --base-manifest (Join-Path $dir ([string]$pins.candidate.base_manifest.name)) `
        --target-sums $targetSumsPath `
        --base-version ([string]$pins.baseline.version) `
        --target-version ([string]$pins.candidate.version) 2>&1
    $envText = ($envOut | Out-String).Trim()
    Write-Host $envText
    if ($LASTEXITCODE -ne 0) { Add-Fail 'signed envelope/base/target-sums binding failed' }
    try { $detail['envelope'] = ($envText | ConvertFrom-Json) } catch { }
}

$detail['hashes'] = $hashes
$result = [ordered]@{
    ok = ($fail.Count -eq 0)
    assets_dir = $dir
    pins_path = $PinsPath
    failures = @($fail)
    evidence = $detail
}
$json = $result | ConvertTo-Json -Depth 10
if ($ReportPath) {
    try { [IO.File]::WriteAllText($ReportPath, $json, (New-Object System.Text.UTF8Encoding($false))) } catch { }
}
$json
if ($fail.Count -gt 0) { exit 1 }
exit 0
