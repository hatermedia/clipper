# verify-assets.ps1 - fail-closed pin, bytes, checksum-binding and signature gate.
# Runs in the accept job before anything is installed. It never starts an executable.
# Two signed stages are verified separately and reported separately.

param(
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [Parameter(Mandatory = $true)][string]$PinsPath,
    [string]$ReportPath = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\lib\common.ps1')
. (Join-Path $PSScriptRoot '..\lib\verify.ps1')

$dir = [IO.Path]::GetFullPath($AssetsDir).TrimEnd('\')
$pins = Read-Json $PinsPath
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

if (-not $pins) {
    Add-Fail ('pins unreadable: ' + $PinsPath)
    [ordered]@{ ok = $false; failures = @($fail) } | ConvertTo-Json -Depth 6
    exit 1
}
$ph = Test-PinsPlaceholders $pins
if (-not $ph.ok) {
    foreach ($p in $ph.problems) { Add-Fail ('pins placeholder: ' + $p) }
}

# Exact asset set. ClipperManifest-0.9.12.json is shared by stage A and stage B.
$allowed = @{}
$pairs = New-Object System.Collections.ArrayList
function Add-Pair([string]$label, $node) {
    $name = [string]$node.name
    if ([string]::IsNullOrWhiteSpace($name)) { return }
    [void]$pairs.Add([pscustomobject]@{ label = $label; name = $name; sha = ([string]$node.sha256).ToLowerInvariant(); bytes = [int64]$node.bytes })
    $allowed[$name.ToLowerInvariant()] = $true
}
Add-Pair 'baseline_installer' $pins.baseline.installer
Add-Pair 'baseline_manifest' $pins.baseline.manifest
Add-Pair 'baseline_sums' $pins.baseline.checksums
Add-Pair 'baseline_sig' $pins.baseline.signature
Add-Pair 'stage_a_installer' $pins.stage_a.installer
Add-Pair 'stage_a_manifest' $pins.stage_a.manifest
Add-Pair 'stage_a_sums' $pins.stage_a.checksums
Add-Pair 'stage_a_sig' $pins.stage_a.signature
Add-Pair 'stage_b_installer' $pins.stage_b.installer
Add-Pair 'stage_b_manifest' $pins.stage_b.manifest
Add-Pair 'stage_b_base_manifest' $pins.stage_b.base_manifest
Add-Pair 'stage_b_payload' $pins.stage_b.payload
Add-Pair 'stage_b_envelope' $pins.stage_b.envelope
Add-Pair 'stage_b_sums' $pins.stage_b.checksums
Add-Pair 'stage_b_sig' $pins.stage_b.signature

foreach ($item in @(Get-ChildItem -LiteralPath $dir -File -Force)) {
    if ($allowed.ContainsKey($item.Name.ToLowerInvariant())) { continue }
    if ($item.Name -match '(?i)(seed|\.key$|private|secret)') {
        Add-Fail ('forbidden secret-like file: ' + $item.Name)
    } else {
        Add-Fail ('unexpected asset: ' + $item.Name)
    }
}

$hashes = [ordered]@{}
foreach ($p in $pairs) {
    $path = Join-Path $dir $p.name
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Add-Fail ('missing: ' + $p.name); continue }
    $item = Get-Item -LiteralPath $path
    if ([int64]$item.Length -ne [int64]$p.bytes) {
        Add-Fail ('size mismatch: ' + $p.name + ' expected=' + $p.bytes + ' actual=' + $item.Length)
    }
    $actual = Get-Sha256 $path
    $hashes[$p.label] = $actual
    if ($actual -ne $p.sha) {
        Add-Fail ('hash mismatch: ' + $p.name + ' expected=' + $p.sha + ' actual=' + $actual)
    }
}

$py = Find-Python
if (-not $py) { Add-Fail 'python not found (signature and envelope checks need it)' }

function Check-SumsCoverage([string]$label, [string]$sumsName, [string[]]$required) {
    $path = Join-Path $dir $sumsName
    if (-not (Test-Path -LiteralPath $path)) { Add-Fail ($label + ' checksums missing'); return $null }
    $map = Get-SumsMap $path
    foreach ($name in $required) {
        if (-not $map.ContainsKey($name.ToLowerInvariant())) { Add-Fail ($label + ' sums do not list ' + $name) }
    }
    return $map
}
$baselineSums = Check-SumsCoverage 'baseline' ([string]$pins.baseline.checksums.name) @([string]$pins.baseline.installer.name, [string]$pins.baseline.manifest.name)
$stageASums = Check-SumsCoverage 'stage_a' ([string]$pins.stage_a.checksums.name) @([string]$pins.stage_a.installer.name, [string]$pins.stage_a.manifest.name)
$stageBSums = Check-SumsCoverage 'stage_b' ([string]$pins.stage_b.checksums.name) @(
    [string]$pins.stage_b.installer.name,
    [string]$pins.stage_b.manifest.name,
    [string]$pins.stage_b.base_manifest.name,
    [string]$pins.stage_b.payload.name,
    [string]$pins.stage_b.envelope.name
)

# The signed checksum file and its detached .sig authenticate the artifact set;
# they are metadata, never entries in their own coverage map. A self-reference
# or .sig entry is unverifiable and must fail closed.
function Test-SumsMetadataExcluded([string]$label, [string]$sumsName, $map) {
    if (-not $map) { return }
    foreach ($key in @($map.Keys)) {
        if ($key -like 'sha256sums*') { Add-Fail ($label + ' sums (' + $sumsName + ') must not list checksum metadata: ' + $key) }
        elseif ($key -like '*.sig') { Add-Fail ($label + ' sums (' + $sumsName + ') must not list any .sig metadata: ' + $key) }
    }
}
Test-SumsMetadataExcluded 'baseline' ([string]$pins.baseline.checksums.name) $baselineSums
Test-SumsMetadataExcluded 'stage_a' ([string]$pins.stage_a.checksums.name) $stageASums
Test-SumsMetadataExcluded 'stage_b' ([string]$pins.stage_b.checksums.name) $stageBSums

# Full-only bridge shape: the 0.9.12 set must not carry a compact trio. The
# public 0.9.11 baseline manifest is a legitimate fetched asset and is allowed.
foreach ($name in @('ClipperPayload-0.9.12.zip', 'ClipperPayload-0.9.12.json')) {
    if (Test-Path -LiteralPath (Join-Path $dir $name)) { Add-Fail ('full-only bridge must not contain ' + $name) }
}
if ($stageASums) {
    foreach ($key in $stageASums.Keys) {
        if ($key -like 'clipperpayload-*') { Add-Fail ('stage_a sums must not list a payload: ' + $key) }
    }
}
if ($stageBSums) {
    # Every stage_b pin digest must equal the signed sums line.
    foreach ($node in @($pins.stage_b.installer, $pins.stage_b.manifest, $pins.stage_b.base_manifest, $pins.stage_b.payload, $pins.stage_b.envelope)) {
        $name = ([string]$node.name).ToLowerInvariant()
        if ($stageBSums.ContainsKey($name) -and $stageBSums[$name] -ne ([string]$node.sha256).ToLowerInvariant()) {
            Add-Fail ('stage_b sums digest differs from pin: ' + $name)
        }
    }
}

if ($py) {
    $tool = Join-Path $PSScriptRoot 'verify-signature.py'
    foreach ($set in @(
        @{ label = 'baseline'; sums = $pins.baseline.checksums.name; sig = $pins.baseline.signature.name },
        @{ label = 'stage_a'; sums = $pins.stage_a.checksums.name; sig = $pins.stage_a.signature.name },
        @{ label = 'stage_b'; sums = $pins.stage_b.checksums.name; sig = $pins.stage_b.signature.name }
    )) {
        $sums = Join-Path $dir ([string]$set.sums)
        $sig = Join-Path $dir ([string]$set.sig)
        if (-not (Test-Path -LiteralPath $sums) -or -not (Test-Path -LiteralPath $sig)) { Add-Fail ($set.label + ' sums/sig missing'); continue }
        $out = & $py $tool $sums $sig ([string]$pins.expected.public_key) 2>&1
        Write-Host (($out | Out-String).Trim())
        if ($LASTEXITCODE -ne 0) { Add-Fail ($set.label + ' signature verification failed') }
    }

    $envTool = Join-Path $PSScriptRoot 'verify-envelope.py'
    $envOut = & $py $envTool `
        --envelope (Join-Path $dir ([string]$pins.stage_b.envelope.name)) `
        --base-manifest (Join-Path $dir ([string]$pins.stage_b.base_manifest.name)) `
        --target-sums (Join-Path $dir ([string]$pins.stage_b.checksums.name)) `
        --base-version ([string]$pins.stage_b.base_version) `
        --target-version ([string]$pins.stage_b.version) 2>&1
    $envText = ($envOut | Out-String).Trim()
    Write-Host $envText
    if ($LASTEXITCODE -ne 0) { Add-Fail 'stage_b signed envelope/base/target-sums binding failed' }
    try { $detail['envelope'] = ($envText | ConvertFrom-Json) } catch { }
}

# Declared protocol and digests are part of the signed stage_b pin set.
$envelope = Read-Json (Join-Path $dir ([string]$pins.stage_b.envelope.name))
if ($envelope) {
    if ([int]$envelope.setup_interlock_protocol -ne 1) { Add-Fail 'stage_b envelope setup_interlock_protocol != 1' }
    if ([string]$envelope.target_manifest_sha256 -ne [string]$pins.stage_b.envelope.target_manifest_sha256) { Add-Fail 'envelope target_manifest_sha256 differs from pin' }
    if ([string]$envelope.base_manifest_sha256 -ne [string]$pins.stage_b.base_manifest.sha256) { Add-Fail 'envelope base_manifest_sha256 differs from base pin' }
    # The envelope has no installer digest field. The exact installer is bound by
    # the signed SHA256SUMS file, not by the envelope; prove it there.
    if ($stageBSums) {
        $installerKey = ([string]$pins.stage_b.installer.name).ToLowerInvariant()
        if (-not $stageBSums.ContainsKey($installerKey) -or $stageBSums[$installerKey] -ne ([string]$pins.stage_b.installer.sha256).ToLowerInvariant()) {
            Add-Fail 'stage_b signed sums do not bind the pinned installer digest'
        }
    }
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
