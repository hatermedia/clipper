# stop-loopback.ps1 - revert the runner-only loopback fixture.
# Stops the server, removes the disposable certificate, restores the hosts file
# and flushes DNS. Idempotent; safe after a failed phase.

param(
    [string]$StateDir = (Join-Path $env:RUNNER_TEMP 'clipper-0911\loopback')
)

$ErrorActionPreference = 'Continue'
$statePath = Join-Path $StateDir 'loopback-state.json'
if (-not (Test-Path -LiteralPath $statePath)) {
    Write-Host 'no loopback state; nothing to stop'
    return $true
}
$state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json

if ($state.pid) {
    try {
        $p = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
        if ($p) { Stop-Process -Id ([int]$state.pid) -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 500 }
    } catch { }
}

foreach ($thumb in @([string]$state.ca_thumbprint, [string]$state.leaf_thumbprint)) {
    if (-not $thumb) { continue }
    if ([string]$state.trust_mode -eq 'per_process') { continue }
    foreach ($storeName in @('Root', 'My')) {
        try {
            $store = New-Object System.Security.Cryptography.X509Certificates.X509Store($storeName, 'CurrentUser')
            $store.Open('ReadWrite')
            try {
                $found = @($store.Certificates | Where-Object { $_.Thumbprint -eq $thumb })
                foreach ($c in $found) { $store.Remove($c) }
            } finally { $store.Close() }
        } catch { }
    }
}

if ($state.hosts -and $state.hosts_backup -and (Test-Path -LiteralPath $state.hosts_backup)) {
    try { Copy-Item -LiteralPath $state.hosts_backup -Destination $state.hosts -Force } catch { }
}
foreach ($p in @([string]$state.key_pem, [string]$state.cert_pem, [string]$state.ca_pem, [string]$state.cer_path)) {
    if ($p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue }
}
& ipconfig /flushdns | Out-Null
Write-Host 'loopback fixture stopped and runner trust restored'
return $true
