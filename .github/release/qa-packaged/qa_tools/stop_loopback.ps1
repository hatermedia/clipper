# stop_loopback.ps1 - stop the fixture and restore the disposable runner state.
# Idempotent; restores the hosts backup taken by start_loopback.ps1 and removes
# the temporary certificate/key. Never touches a certificate trust store.

param(
    [Parameter(Mandatory = $true)][string]$StateDir
)

$ErrorActionPreference = 'Continue'
$statePath = Join-Path $StateDir 'loopback-state.json'
if (-not (Test-Path -LiteralPath $statePath)) { exit 0 }
$state = $null
try { $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json } catch { }
if (-not $state) { exit 0 }

if ([int]$state.pid -gt 0) {
    try {
        $proc = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
        if ($proc) { Stop-Process -Id ([int]$state.pid) -Force -ErrorAction SilentlyContinue }
    }
    catch { }
}

try {
    if ($state.hosts -and $state.hosts_backup -and (Test-Path -LiteralPath $state.hosts_backup)) {
        Copy-Item -LiteralPath $state.hosts_backup -Destination $state.hosts -Force
        try { & ipconfig /flushdns | Out-Null } catch { }
    }
}
catch { }

foreach ($name in @('key_pem', 'cert_pem', 'ca_pem')) {
    $path = [string]$state.$name
    if ($path -and (Test-Path -LiteralPath $path)) {
        try { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue } catch { }
    }
}

$done = [ordered]@{
    stopped = $true
    pid = [int]$state.pid
    hosts_restored = [bool]($state.hosts_backup -and (Test-Path -LiteralPath $state.hosts_backup))
    stopped_at = ([DateTime]::UtcNow.ToString('o'))
}
$done | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $StateDir 'loopback-stop.json') -Encoding utf8
Write-Host ('loopback stopped; hosts restored=' + $done.hosts_restored)
exit 0
