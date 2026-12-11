# stop-loopback.ps1 - revert the runner-only loopback fixture.
# Stops the server, removes the disposable certificate/keys, restores the hosts
# file and flushes DNS. It never touches the runner trust store (the fixture is
# per-process trust only). Idempotent; safe after a failed phase.

param(
    [Parameter(Mandatory = $true)][string]$StateDir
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

if ($state.hosts -and $state.hosts_backup -and (Test-Path -LiteralPath $state.hosts_backup)) {
    try { Copy-Item -LiteralPath $state.hosts_backup -Destination $state.hosts -Force } catch { }
}
foreach ($p in @([string]$state.key_pem, [string]$state.cert_pem, [string]$state.ca_pem, [string]$state.cer_path)) {
    if ($p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue }
}
& ipconfig /flushdns | Out-Null
Write-Host 'loopback fixture stopped; hosts restored; no trust-store change'
return $true
