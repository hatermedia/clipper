# run-fallback-live.ps1 - narrow live full-installer fallback proof.
#
# Installed exact public 0.9.10; damage one managed file; present the SAME
# signed v0.9.11 release (compact trio present) via the runner-only loopback;
# run the exact 0.9.10 updater logic. Compact must be ineligible, the normal
# trusted download_installer path must fetch exactly the 403,836,327-byte
# installer, and the compact payload archive must never be GET'd. Then execute
# the downloaded installer and verify 0.9.11 + sentinels.
#
# No GUI consent click is observed; the normal download function is invoked
# after the eligibility decision. Branch = damaged base; partial = compact trio
# present but not used.

param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][string]$LaneRoot,
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [Parameter(Mandatory = $true)][string]$ExpectedSha,
    [Parameter(Mandatory = $true)][string]$ExpectedBase,
    [string]$PinsPath = (Join-Path $PSScriptRoot '..\pins.json')
)

$ErrorActionPreference = 'Stop'
$lane = [IO.Path]::GetFullPath($LaneRoot).TrimEnd('\')
$assets = [IO.Path]::GetFullPath($AssetsDir).TrimEnd('\')
$detail = Join-Path $lane 'detail-fallback'
New-Item -ItemType Directory -Force -Path $detail | Out-Null
$log = Join-Path $detail 'fallback.log'
$results = New-Object System.Collections.ArrayList
$failures = New-Object System.Collections.ArrayList
$loopbackState = Join-Path $detail 'loopback'
$install = Join-Path $env:LOCALAPPDATA 'Programs\Clipper'
$txn = Join-Path $env:LOCALAPPDATA 'Clipper'
$oldPlatform = [string]$env:QT_QPA_PLATFORM
$savedEnv = @(
    @{ name = 'NO_PROXY'; value = [string]$env:NO_PROXY },
    @{ name = 'HTTPS_PROXY'; value = [string]$env:HTTPS_PROXY },
    @{ name = 'HTTP_PROXY'; value = [string]$env:HTTP_PROXY },
    @{ name = 'ALL_PROXY'; value = [string]$env:ALL_PROXY },
    @{ name = 'SSL_CERT_FILE'; value = [string]$env:SSL_CERT_FILE },
    @{ name = 'REQUESTS_CA_BUNDLE'; value = [string]$env:REQUESTS_CA_BUNDLE }
)

function Now { return ([DateTime]::UtcNow.ToString('o')) }
function Write-Log { param([string]$M) $line = "$(Now) $M"; Add-Content -LiteralPath $log -Value $line -Encoding utf8; Write-Host $line }
function Add-Check { param([string]$Name, [bool]$Ok, [string]$Detail = '')
    [void]$results.Add([ordered]@{ time = (Now); name = $Name; status = $(if ($Ok) { 'PASS' } else { 'FAIL' }); detail = $Detail })
    if (-not $Ok) { [void]$failures.Add($Name + ' ' + $Detail) }
    Write-Log ("CHECK {0} = {1} :: {2}" -f $Name, $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Detail)
}
function Read-Json { param([string]$Path) if (-not (Test-Path -LiteralPath $Path)) { return $null }; try { return (Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json) } catch { return $null } }
function Sha256 { param([string]$Path) (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Stop-Clipper {
    $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Clipper' })
    foreach ($p in $procs) { try { $p.CloseMainWindow() | Out-Null } catch { } }
    Start-Sleep -Milliseconds 800
    $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Clipper' })
    foreach ($p in $procs) { try { Stop-Process -Id $p.Id -Force } catch { } }
}
function Get-Access {
    $path = Join-Path $loopbackState 'loopback-access.jsonl'
    $items = @()
    if (Test-Path -LiteralPath $path) {
        foreach ($line in @(Get-Content -LiteralPath $path)) { $t = $line.Trim(); if ($t) { try { $items += ($t | ConvertFrom-Json) } catch { } } }
    }
    return $items
}

$pins = Read-Json $PinsPath
if (-not $pins) { Write-Log 'pins missing'; exit 3 }
$installerPath = [IO.Path]::GetFullPath($Installer)
$version = $null
$damagePath = Join-Path $install '_internal\clipper\__init__.py'
$damageBackup = Join-Path $detail 'saved-init.py'
$damaged = $false
$driver = $null
$offer = $null
$decision = $null
$installerEntries = @()
$payloadEntries = @()
$metadataBytes = [int64]0
$downloadedPath = ''
$downloadedSha = ''
$downloadedBytes = 0
$started = $false
$sentinelRel = @('keep-me.txt', 'userdata/notes.txt')
$txnRel = @('user-state/library-probe.json', 'user-state/clips/sample.bin')
$sentinels = @{}
$txnSentinels = @{}

try {
    # ---------------------------------------------------------------- gate
    Add-Check 'gate_actions' ($env:GITHUB_ACTIONS -eq 'true') "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
    Add-Check 'gate_runner' ($env:RUNNER_ENVIRONMENT -eq 'github-hosted') "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
    Add-Check 'gate_os' ($env:RUNNER_OS -eq 'Windows' -and $env:RUNNER_ARCH -eq 'X64') "os=$env:RUNNER_OS arch=$env:RUNNER_ARCH"
    Add-Check 'gate_repo' ($env:GITHUB_REPOSITORY -eq 'hatermedia/clipper') "repo=$env:GITHUB_REPOSITORY"
    Add-Check 'gate_ref' ($env:GITHUB_REF -eq 'refs/heads/qa/0.9.11-production-compact-20261210') "ref=$env:GITHUB_REF"
    Add-Check 'gate_event' ($env:GITHUB_EVENT_NAME -eq 'push' -or $env:GITHUB_EVENT_NAME -eq 'workflow_dispatch') "event=$env:GITHUB_EVENT_NAME"
    Add-Check 'gate_sha' ($env:GITHUB_SHA -eq $ExpectedSha) "sha=$env:GITHUB_SHA expected=$ExpectedSha"
    Add-Check 'gate_base' ($ExpectedBase -eq '309de5d655b2f286d57aca9c5f71a85a5069f78b') "base=$ExpectedBase"
    Add-Check 'gate_lane_under_temp' ($lane.StartsWith(([IO.Path]::GetFullPath([string]$env:RUNNER_TEMP).TrimEnd('\') + '\'), [StringComparison]::OrdinalIgnoreCase)) "lane=$lane"
    foreach ($key in @('HKCU:\Software\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe')) {
        Add-Check ('gate_clean_' + $key) (-not (Test-Path -LiteralPath $key)) $key
    }
    Add-Check 'gate_clean_install' (-not (Test-Path -LiteralPath $install)) 'no pre-existing install'
    Add-Check 'gate_clean_process' (@(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Clipper' }).Count -eq 0) 'no pre-existing process'
    $installerOk = (Test-Path -LiteralPath $installerPath) -and ((Sha256 $installerPath) -eq ([string]$pins.baseline.installer.sha256).ToLowerInvariant()) -and ((Get-Item $installerPath).Length -eq [int64]$pins.baseline.installer.bytes)
    Add-Check 'baseline_installer_pin' $installerOk $installerPath
    if ($failures.Count -gt 0) { throw 'gate refused' }

    # ---------------------------------------------------------------- install
    $p = Start-Process -FilePath $installerPath -ArgumentList '/S' -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $detail 'baseline-install.out.txt') -RedirectStandardError (Join-Path $detail 'baseline-install.err.txt')
    $exited = $p.WaitForExit(900000)
    Add-Check 'baseline_install_exit' ($exited -and $p.ExitCode -eq 0) "exit=$($p.ExitCode) timed_out=$(-not $exited)"
    Stop-Clipper
    $bi = Join-Path $install 'BUILD_INFO.txt'
    if (Test-Path -LiteralPath $bi) { $first = Get-Content -LiteralPath $bi -TotalCount 1; if ($first -match '^Clipper\s+(\S+)') { $version = $matches[1] } }
    $reg = ''
    try { $reg = [string](Get-ItemProperty -LiteralPath 'HKCU:\Software\Clipper' -Name 'Version' -ErrorAction Stop).Version } catch { }
    Add-Check 'baseline_version' ($version -eq '0.9.10' -and $reg -eq '0.9.10') "BUILD_INFO=$version registry=$reg"

    # ---------------------------------------------------------------- sentinels
    New-Item -ItemType Directory -Force -Path $install | Out-Null
    $enc = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText((Join-Path $install 'keep-me.txt'), ('fallback sentinel ' + (Now) + "`n"), $enc)
    $notes = Join-Path $install 'userdata\notes.txt'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $notes) | Out-Null
    [IO.File]::WriteAllText($notes, ('fallback notes ' + (Now) + "`n"), $enc)
    New-Item -ItemType Directory -Force -Path $txn | Out-Null
    foreach ($r in $txnRel) {
        $dest = Join-Path $txn ($r -replace '/', '\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        if ($r.EndsWith('.json')) { [IO.File]::WriteAllText($dest, ('{"probe":"fallback-live"}' + "`n"), $enc) } else { [IO.File]::WriteAllBytes($dest, [byte[]](1..64)) }
    }
    foreach ($r in $sentinelRel) { $sentinels[$r] = Sha256 (Join-Path $install ($r -replace '/', '\')) }
    foreach ($r in $txnRel) { $txnSentinels[$r] = Sha256 (Join-Path $txn ($r -replace '/', '\')) }
    Add-Check 'sentinels_planted' (($sentinels.Values -notcontains $null) -and ($txnSentinels.Values -notcontains $null)) ("install={0} txn={1}" -f $sentinels.Count, $txnSentinels.Count)

    # ---------------------------------------------------------------- damage base
    if (-not (Test-Path -LiteralPath $damagePath)) { throw ('managed file missing: ' + $damagePath) }
    Copy-Item -LiteralPath $damagePath -Destination $damageBackup -Force
    $beforeDamage = Sha256 $damagePath
    [IO.File]::AppendAllText($damagePath, "`n# fallback-live managed-file damage`n", $enc)
    $afterDamage = Sha256 $damagePath
    $damaged = ($beforeDamage -ne $afterDamage)
    Add-Check 'base_damaged' $damaged ("before=$beforeDamage after=$afterDamage")

    # ---------------------------------------------------------------- loopback + live updater
    $startScript = Join-Path $PSScriptRoot 'tools\start-loopback.ps1'
    & $startScript -PinsPath $PinsPath -AssetsDir $assets -StateDir $loopbackState
    $state = Read-Json (Join-Path $loopbackState 'loopback-state.json')
    $started = ($state -and [int]$state.pid -gt 0 -and (Test-Path ([string]$state.ready_file)))
    Add-Check 'loopback_start' $started ("trust=" + $(if ($state) { $state.trust_mode } else { 'n/a' }) + " pid=" + $(if ($state) { $state.pid } else { 'n/a' }))
    Add-Check 'loopback_per_process_trust' ($state -and [string]$state.trust_mode -eq 'per_process') 'no runner trust-store mutation'
    if (-not $started) { throw 'loopback not ready' }

    $env:NO_PROXY = 'api.github.com,github.com'
    foreach ($name in @('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY')) { Remove-Item ('Env:' + $name) -ErrorAction SilentlyContinue }
    if ($state.ca_pem) { $env:SSL_CERT_FILE = [string]$state.ca_pem; $env:REQUESTS_CA_BUNDLE = [string]$state.ca_pem }
    $beforeCount = @(Get-Access).Count

    $python = (Get-Command python -ErrorAction Stop).Source
    $driverScript = Join-Path $PSScriptRoot 'py\lane_live.py'
    $arg = '"{0}" --pins "{1}" --install-root "{2}" --transaction-root "{3}" --mode fallback-live' -f $driverScript, $PinsPath, $install, $txn
    $dOut = Join-Path $detail 'live-driver.out.txt'
    $dErr = Join-Path $detail 'live-driver.err.txt'
    $dp = Start-Process -FilePath $python -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $dOut -RedirectStandardError $dErr
    $dExited = $dp.WaitForExit(600000)
    if (-not $dExited) { try { & taskkill.exe /PID $dp.Id /T /F | Out-Null } catch { } }
    $dText = ''
    if (Test-Path -LiteralPath $dOut) { $dText = Get-Content -LiteralPath $dOut -Raw }
    try { $driver = ($dText | ConvertFrom-Json) } catch { $driver = $null }
    Add-Check 'live_driver_exit' ($dExited -and $dp.ExitCode -eq 0 -and $driver -and [bool]$driver.ok) ("exit=$($dp.ExitCode) " + ($dText -replace "`r?`n", ' '))
    if (-not $driver) { throw 'live driver produced no JSON' }

    $offer = $driver.offer
    $decision = $driver.compact_decision
    $downloadedPath = [string]$driver.installer_path
    $downloadedSha = [string]$driver.installer_sha256
    $downloadedBytes = [int64]$driver.installer_bytes
    Add-Check 'same_release_has_compact_trio' ([bool]$decision.release_has_compact_trio) ('release_has_compact_trio=' + $decision.release_has_compact_trio)
    Add-Check 'compact_ineligible' ((-not [bool]$decision.eligible) -and ([string]$decision.reason -in @('base_corrupted', 'base_missing', 'no_runner', 'no_assets'))) ('eligible=' + $decision.eligible + ' reason=' + $decision.reason)
    Add-Check 'full_installer_chosen' ([bool]$decision.release_has_installer -and (-not [bool]$decision.eligible)) 'full installer is the only usable path'
    Add-Check 'downloaded_installer_bytes' ($downloadedBytes -eq 403836327) ('bytes=' + $downloadedBytes + ' expected=403836327')
    Add-Check 'downloaded_installer_sha' ($downloadedSha.ToLowerInvariant() -eq 'e78d3295b0fb9ce7a1e0443c28ea45a6a348a6f300093338ad95a6fd75ce4313') ('sha=' + $downloadedSha)
    Add-Check 'downloaded_installer_exists' (Test-Path -LiteralPath $downloadedPath) $downloadedPath

    # ---------------------------------------------------------------- access decision
    $all = Get-Access
    $new = @($all | Select-Object -Skip $beforeCount)
    $installerEntries = @($new | Where-Object { $_.asset -eq 'ClipperSetup-0.9.11.exe' -and [int]$_.status -eq 200 })
    $payloadEntries = @($new | Where-Object { $_.asset -eq 'ClipperPayload-0.9.11.zip' })
    $metaNames = @('ClipperPayload-0.9.11.json', 'ClipperManifest-0.9.10.json', 'SHA256SUMS-0.9.11.txt', 'SHA256SUMS-0.9.11.txt.sig')
    foreach ($e in $new) { if ($e.asset -and $metaNames -contains [string]$e.asset -and [int]$e.status -eq 200) { $metadataBytes += [int64]$e.bytes_sent } }
    $installerBytes = [int64]0; foreach ($e in $installerEntries) { $installerBytes += [int64]$e.bytes_sent }
    Add-Check 'installer_get_bytes' ($installerBytes -eq 403836327 -and $installerEntries.Count -ge 1) ("count={0} bytes={1}" -f $installerEntries.Count, $installerBytes)
    Add-Check 'zero_payload_get' ($payloadEntries.Count -eq 0) ("payload_gets={0}" -f $payloadEntries.Count)
    Add-Check 'metadata_gets_present' ($metadataBytes -gt 0) ("metadata_bytes={0}" -f $metadataBytes)

    # ---------------------------------------------------------------- execute downloaded installer
    $r = Start-Process -FilePath $downloadedPath -ArgumentList '/S' -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $detail 'fallback-install.out.txt') -RedirectStandardError (Join-Path $detail 'fallback-install.err.txt')
    $rExited = $r.WaitForExit(900000)
    Add-Check 'downloaded_installer_exit' ($rExited -and $r.ExitCode -eq 0) "exit=$($r.ExitCode) timed_out=$(-not $rExited)"
    Stop-Clipper
    $ver2 = $null
    if (Test-Path -LiteralPath $bi) { $first = Get-Content -LiteralPath $bi -TotalCount 1; if ($first -match '^Clipper\s+(\S+)') { $ver2 = $matches[1] } }
    $reg2 = ''
    try { $reg2 = [string](Get-ItemProperty -LiteralPath 'HKCU:\Software\Clipper' -Name 'Version' -ErrorAction Stop).Version } catch { }
    Add-Check 'upgraded_version' ($ver2 -eq '0.9.11' -and $reg2 -eq '0.9.11') "BUILD_INFO=$ver2 registry=$reg2"
    $sentOk = $true
    foreach ($r2 in $sentinels.Keys) { if ((Sha256 (Join-Path $install ($r2 -replace '/', '\'))) -ne $sentinels[$r2]) { $sentOk = $false } }
    $txnOk = $true
    foreach ($r2 in $txnSentinels.Keys) { if ((Sha256 (Join-Path $txn ($r2 -replace '/', '\'))) -ne $txnSentinels[$r2]) { $txnOk = $false } }
    Add-Check 'sentinels_preserved' ($sentOk -and $txnOk) ("install={0} txn={1}" -f $sentOk, $txnOk)
    $targetManifest = Read-Json (Join-Path $assets 'ClipperManifest-0.9.11.json')
    if ($targetManifest) {
        $missing = 0; $corrupt = 0
        foreach ($f in @($targetManifest.files)) {
            $fp = Join-Path $install ([string]$f.path -replace '/', '\')
            if (-not (Test-Path -LiteralPath $fp)) { $missing++; continue }
            if ((Get-Item $fp).Length -ne [int64]$f.size -or (Sha256 $fp) -ne ([string]$f.sha256).ToLowerInvariant()) { $corrupt++ }
        }
        Add-Check 'fallback_tree' ($missing -eq 0 -and $corrupt -eq 0) ("files={0} missing={1} corrupt={2}" -f @($targetManifest.files).Count, $missing, $corrupt)
    } else {
        Add-Check 'fallback_tree' $false 'target manifest missing'
    }
} catch {
    Add-Check 'unhandled' $false $_.Exception.Message
} finally {
    Stop-Clipper
    if (Test-Path -LiteralPath (Join-Path $loopbackState 'loopback-state.json')) {
        $stopScript = Join-Path $PSScriptRoot 'tools\stop-loopback.ps1'
        try { $null = & $stopScript -StateDir $loopbackState } catch { }
    }
    if ($oldPlatform) { $env:QT_QPA_PLATFORM = $oldPlatform } else { Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue }
    foreach ($entry in $savedEnv) { if ($entry.value) { Set-Item -Path ('Env:' + $entry.name) -Value $entry.value } else { Remove-Item ('Env:' + $entry.name) -ErrorAction SilentlyContinue } }
}

$ok = ($failures.Count -eq 0)
$summary = [ordered]@{
    run_id = 'clipper-0.9.11-fallback-live'
    hosted = $true
    repository = $env:GITHUB_REPOSITORY
    ref = $env:GITHUB_REF
    sha = $env:GITHUB_SHA
    base_commit = $ExpectedBase
    ok = $ok
    failures = @($failures)
    checks = @($results)
    branch = 'damaged_base_with_compact_trio_present'
    partial = 'compact_trio_present_but_payload_not_fetched'
    decision = $decision
    offer = $offer
    gui_consent_observed = $false
    source_mode = $(if ($driver) { $driver.source_mode } else { '' })
    installed_module_identity = $(if ($driver) { $driver.installed_module_identity } else { $false })
    installed_update_sha256 = $(if ($driver) { $driver.installed_update_sha256 } else { '' })
    vendored_update_sha256 = $(if ($driver) { $driver.vendored_update_sha256 } else { '' })
    installer_path = $downloadedPath
    installer_sha256 = $downloadedSha
    installer_bytes = $downloadedBytes
    installer_get_count = @($installerEntries).Count
    installer_get_bytes = [int64]0
    payload_get_count = @($payloadEntries).Count
    metadata_get_bytes = [int64]$metadataBytes
    installed_version = $version
    upgraded_version = $(if (Test-Path -LiteralPath $bi) { (Get-Content -LiteralPath $bi -TotalCount 1) } else { '' })
    access_log = (Join-Path $loopbackState 'loopback-access.jsonl')
    finished = (Now)
}
foreach ($e in $installerEntries) { $summary.installer_get_bytes += [int64]$e.bytes_sent }
$summary | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $detail 'summary.json') -Encoding utf8
Write-Log ("done ok=$ok failures=$($failures.Count)")
if ($env:GITHUB_STEP_SUMMARY) {
    $lines = @('### Clipper 0.9.11 live fallback', '', ('- ok: **' + $ok + '**'), ('- installer GET bytes: ' + $summary.installer_get_bytes), ('- payload GETs: ' + $summary.payload_get_count), ('- failures: ' + $failures.Count))
    Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value ($lines -join "`n")
}
if ($ok) { exit 0 } else { exit 1 }

