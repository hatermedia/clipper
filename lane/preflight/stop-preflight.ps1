# stop-preflight.ps1 - stop the probe and prove runner-local cleanup.
# Writes cleanup.json with booleans; the caller fails closed if any is false.

param(
    [string]$StateDir = (Join-Path $env:RUNNER_TEMP 'clipper-preflight\loopback')
)

$ErrorActionPreference = 'Continue'
$statePath = Join-Path $StateDir 'loopback-state.json'
$cleanupPath = Join-Path $StateDir 'cleanup.json'
if (-not (Test-Path -LiteralPath $statePath)) {
    [ordered]@{ ok = $true; reason = 'no state'; stopped = $true; hosts_restored = $true; ca_removed = $true; leaf_removed = $true } |
        ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $cleanupPath -Encoding utf8
    Write-Host 'no loopback state; cleanup no-op'
    exit 0
}
$state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json

$stopped = $true
if ($state.pid) {
    try {
        $p = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
        if ($p) { Stop-Process -Id ([int]$state.pid) -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 500 }
        $stopped = -not [bool](Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue)
    } catch { $stopped = $true }
}

$caRemoved = $true
$leafRemoved = $true
foreach ($thumb in @([string]$state.ca_thumbprint, [string]$state.leaf_thumbprint)) {
    if (-not $thumb) { continue }
    $still = $false
    foreach ($storeName in @('Root', 'My')) {
        try {
            $store = New-Object System.Security.Cryptography.X509Certificates.X509Store($storeName, 'CurrentUser')
            $store.Open('ReadWrite')
            try {
                $found = @($store.Certificates | Where-Object { $_.Thumbprint -eq $thumb })
                foreach ($c in $found) { $store.Remove($c) }
            } finally { $store.Close() }
            $check = New-Object System.Security.Cryptography.X509Certificates.X509Store($storeName, 'CurrentUser')
            $check.Open('ReadOnly')
            try { if (@($check.Certificates | Where-Object { $_.Thumbprint -eq $thumb }).Count -gt 0) { $still = $true } } finally { $check.Close() }
        } catch { $still = $true }
    }
    if ($thumb -eq [string]$state.ca_thumbprint) { $caRemoved = -not $still } else { $leafRemoved = -not $still }
}

$hostsRestored = $true
if ($state.hosts -and $state.hosts_backup -and (Test-Path -LiteralPath $state.hosts_backup)) {
    try {
        Copy-Item -LiteralPath $state.hosts_backup -Destination $state.hosts -Force
        $hostsRestored = ((Get-FileHash -LiteralPath $state.hosts -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $state.hosts_backup -Algorithm SHA256).Hash)
    } catch { $hostsRestored = $false }
} else {
    $hostsRestored = $false
}
& ipconfig /flushdns | Out-Null

foreach ($p in @([string]$state.key_pem, [string]$state.cert_pem, [string]$state.ca_pem)) {
    if ($p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue }
}

$cleanup = [ordered]@{
    ok = ($stopped -and $hostsRestored -and $caRemoved -and $leafRemoved)
    stopped = $stopped
    hosts_restored = $hostsRestored
    ca_removed = $caRemoved
    leaf_removed = $leafRemoved
    time = ([DateTime]::UtcNow.ToString('o'))
}
$cleanup | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $cleanupPath -Encoding utf8
$cleanup | ConvertTo-Json -Depth 4
if ($cleanup.ok) { exit 0 } else { exit 1 }
