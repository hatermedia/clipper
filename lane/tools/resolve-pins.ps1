# resolve-pins.ps1 - manager-side helper: turn verified signed bytes into pins.
#
# Run this on the trusted release workstation after the custodial signature and
# after fetch-assets.ps1 has downloaded the exact draft/public assets. It reads
# only local files, computes sizes and SHA-256, verifies the Ed25519 signature
# and the signed envelope, then writes pins.json.
#
# It never downloads, publishes, installs, or reads a private key.

param(
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [string]$PinsPath = (Join-Path $PSScriptRoot '..\..\pins.json'),
    [string]$CandidateCommit = '',
    [string]$DraftTag = '',
    [string]$ProductionAssetsPath = '',
    [string]$ReportPath = ''
)

$ErrorActionPreference = 'Stop'
$dir = [IO.Path]::GetFullPath($AssetsDir).TrimEnd('\')
$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
$fail = New-Object System.Collections.ArrayList

function Add-Fail { param([string]$M) [void]$fail.Add($M); Write-Host ('FAIL ' + $M) }
function Find-Python {
    foreach ($name in @('python', 'python3', 'py')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}
function Get-FilePin {
    param([string]$Name)
    $p = Join-Path $dir $Name
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { Add-Fail ('missing: ' + $Name); return $null }
    $i = Get-Item -LiteralPath $p
    return [ordered]@{ name = $Name; sha256 = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant(); bytes = [int64]$i.Length }
}

$commit = $CandidateCommit
if (-not $commit) { $commit = [string]$pins.expected.candidate_commit }
if ([string]::IsNullOrWhiteSpace($commit) -or $commit -match 'REPLACE_WITH_') { Add-Fail 'candidate commit is not set' }

$names = [ordered]@{
    payload        = [string]$pins.candidate.payload.name
    envelope       = [string]$pins.candidate.envelope.name
    base_manifest  = [string]$pins.candidate.base_manifest.name
    checksums      = [string]$pins.candidate.checksums.name
    signature      = [string]$pins.candidate.signature.name
    installer      = [string]$pins.candidate.installer.name
    manifest       = [string]$pins.candidate.manifest.name
}
foreach ($key in $names.Keys) {
    $pin = Get-FilePin $names[$key]
    if ($pin) {
        $pins.candidate.$key.sha256 = $pin.sha256
        $pins.candidate.$key.bytes = $pin.bytes
        foreach ($entry in @($pins.production_assets)) {
            if ([string]$entry.name -eq [string]$pin.name) {
                $entry.sha256 = $pin.sha256
                $entry.bytes = $pin.bytes
            }
        }
    }
}

if ($ProductionAssetsPath) {
    if (-not (Test-Path -LiteralPath $ProductionAssetsPath)) {
        Add-Fail ('production asset handoff missing: ' + $ProductionAssetsPath)
    } else {
        $handoff = Get-Content -LiteralPath $ProductionAssetsPath -Raw | ConvertFrom-Json
        foreach ($item in @($handoff)) {
            $name = [string]$item.name
            $sha = [string]$item.sha256
            $bytes = [int64]$item.bytes
            if (-not $name -or -not ($sha -match '^[0-9a-fA-F]{64}$') -or $bytes -le 0) {
                Add-Fail ('bad production asset handoff entry: ' + $name)
                continue
            }
            $hit = $false
            foreach ($entry in @($pins.production_assets)) {
                if ([string]$entry.name -eq $name) { $entry.sha256 = $sha.ToLowerInvariant(); $entry.bytes = $bytes; $hit = $true }
            }
            if (-not $hit) { Add-Fail ('handoff names an asset outside the production set: ' + $name) }
        }
    }
}

if ($pins.candidate.base_manifest.sha256 -ne $pins.baseline.manifest.sha256 -or [int64]$pins.candidate.base_manifest.bytes -ne [int64]$pins.baseline.manifest.bytes) {
    Add-Fail 'candidate base manifest is not the exact published 0.9.10 manifest'
}

$py = Find-Python
if (-not $py) { Add-Fail 'python not found' }
if ($py -and $fail.Count -eq 0) {
    $sums = Join-Path $dir $names.checksums
    $sig = Join-Path $dir $names.signature
    $sigOut = & $py (Join-Path $PSScriptRoot 'verify-signature.py') $sums $sig ([string]$pins.pinned_public_key) 2>&1
    Write-Host (($sigOut | Out-String).Trim())
    if ($LASTEXITCODE -ne 0) { Add-Fail 'signature verification failed' }

    $envOut = & $py (Join-Path $PSScriptRoot 'verify-envelope.py') `
        --envelope (Join-Path $dir $names.envelope) `
        --base-manifest (Join-Path $dir $names.base_manifest) `
        --target-sums $sums `
        --base-version ([string]$pins.baseline.version) `
        --target-version ([string]$pins.candidate.version) 2>&1
    Write-Host (($envOut | Out-String).Trim())
    if ($LASTEXITCODE -ne 0) { Add-Fail 'signed envelope/base/target-sums binding failed' }
}

if ($commit -and $commit -notmatch 'REPLACE_WITH_') {
    $pins.candidate.commit = $commit
    $pins.draft.target_commitish = $commit
    $pins.expected.candidate_commit = $commit
}
if ($DraftTag) { $pins.draft.tag = $DraftTag }

$result = [ordered]@{
    ok = ($fail.Count -eq 0)
    assets_dir = $dir
    pins_path = $PinsPath
    failures = @($fail)
    candidate_commit = [string]$pins.candidate.commit
    draft_tag = [string]$pins.draft.tag
}
$json = $result | ConvertTo-Json -Depth 8
if ($ReportPath) {
    try { [IO.File]::WriteAllText($ReportPath, $json, (New-Object System.Text.UTF8Encoding($false))) } catch { }
}
$json
if ($fail.Count -gt 0) { exit 1 }

$pins | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $PinsPath -Encoding utf8
Write-Host ('wrote ' + $PinsPath)
exit 0
