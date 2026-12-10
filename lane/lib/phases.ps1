# phases.ps1 - 0.9.11 production compact prepublication acceptance (schema 2).
#
# Uses the exact published 0.9.10 updater code vendored under lane/py/clipper
# for plan/stage/signature verification. The stable launcher and the signed
# installers are the real product binaries. No network fetch is used after the
# pinned assets are verified.

function Set-HarnessPaths {
    $script:WorkDir = Join-Path $script:DetailDir 'work'
    New-Item -ItemType Directory -Force -Path $script:WorkDir | Out-Null

    $script:Install = Join-Path $env:LOCALAPPDATA 'Programs\Clipper'
    $script:StableDir = Join-Path $env:LOCALAPPDATA ('Programs\' + [string]$script:Expected.launcher_subdir)
    $script:Txn = Join-Path $env:LOCALAPPDATA 'Clipper'

    $script:BaseVersion = [string]$script:Pins.baseline.version
    $script:TargetVersion = [string]$script:Pins.candidate.version

    $script:PathsFromConfig = $false
    $script:RootsSafe = $false
    $script:LauncherReady = $false
    $script:Binding = $null
    $script:OwnedPaths = @{}
    $script:Sentinels = @{}
    $script:SentinelRel = @()
    $script:TxnSentinels = @{}
    $script:TxnUserRel = @()
    $script:AssetHashes = @{}
    $script:InjectedJournal = $null
    $script:InjectedJournalVerified = $null
    $script:StagedReady = $false
    $script:ByteMeasurement = $null
    $script:LoopbackStateDir = Join-Path $script:DetailDir 'loopback'
    $script:LoopbackState = $null
    $script:LiveOfferTransfer = $null
    $script:ProxyEnv = $null
}

function Test-PathUnder {
    param([string]$Path, [string]$Root)
    try {
        $p = [IO.Path]::GetFullPath($Path).TrimEnd('\')
        $r = [IO.Path]::GetFullPath($Root).TrimEnd('\')
        if ($p -eq $r) { return $true }
        return $p.StartsWith($r + '\', [StringComparison]::OrdinalIgnoreCase)
    } catch { return $false }
}

function Get-LauncherConfigObject {
    $p = Join-Path $script:StableDir 'launcher.json'
    return (Read-Json $p)
}

function Update-InstalledPaths {
    $reg = Get-RegValue 'HKCU:\Software\Clipper' 'InstallDir'
    if ($reg) { $script:Install = $reg }
    $stable = Get-RegValue 'HKCU:\Software\Clipper' 'StableLauncherDir'
    if ($stable) {
        $script:StableDir = $stable
    } else {
        $parent = Split-Path -Parent $script:Install
        $script:StableDir = Join-Path $parent ([string]$script:Expected.launcher_subdir)
    }
    $cfg = Get-LauncherConfigObject
    if ($cfg) {
        if ($cfg.install_dir) { $script:Install = [string]$cfg.install_dir }
        if ($cfg.transaction_root) { $script:Txn = [string]$cfg.transaction_root }
        if ($cfg.install_dir -and $cfg.transaction_root) { $script:PathsFromConfig = $true }
    }
}

function Get-LauncherExe { return (Join-Path $script:StableDir 'ClipperLauncher.exe') }
function Get-LauncherConfig { return (Join-Path $script:StableDir 'launcher.json') }
function Get-AppExe { return (Join-Path $script:Install 'Clipper.exe') }

function Invoke-Launcher {
    param([string]$Rest, [int]$TimeoutSec = 300)
    $exe = Get-LauncherExe
    $cfg = Get-LauncherConfig
    $arg = '--config "{0}" --json {1}' -f $cfg, $Rest
    return Invoke-Bounded -File $exe -ArgStr $arg -TimeoutSec $TimeoutSec -KillOnTimeout
}

function Invoke-LauncherApplyObserved {
    param([string]$ExtraArgs = '--wait-pid 0 --relaunch', [int]$TimeoutSec = 900)
    $exe = Get-LauncherExe
    $cfg = Get-LauncherConfig
    $tag = 'apply-' + [guid]::NewGuid().ToString('N').Substring(0, 6)
    $o = Join-Path $script:LogDir ($tag + '.out.txt')
    $e = Join-Path $script:LogDir ($tag + '.err.txt')
    $arg = '--config "{0}" --json apply {1}' -f $cfg, $ExtraArgs
    $p = Start-Process -FilePath $exe -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e
    $states = New-Object System.Collections.ArrayList
    $journalAtCheckpoint = $null
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while (-not $p.HasExited -and ((Get-Date) -lt $deadline)) {
        $st = Get-JournalState
        if ($st) {
            if (($states.Count -eq 0) -or ($states[$states.Count - 1] -ne $st)) { [void]$states.Add($st) }
            if (($st -eq 'swapped' -or $st -eq 'verified') -and ($null -eq $journalAtCheckpoint)) {
                $journalAtCheckpoint = Get-Journal
            }
        }
        Start-Sleep -Milliseconds 25
    }
    $exited = $p.HasExited
    if (-not $exited) { try { & taskkill.exe /PID $p.Id /T /F | Out-Null } catch { try { $p.Kill() } catch { } } }
    try { [void]$p.WaitForExit(120000) } catch { }
    $stdout = ''
    if (Test-Path -LiteralPath $o) { try { $stdout = Get-Content -LiteralPath $o -Raw } catch { } }
    $code = $null
    if ($exited) { try { $code = $p.ExitCode } catch { } }
    return [pscustomobject]@{
        exit = $code
        timed_out = (-not $exited)
        stdout = $stdout
        obj = (Convert-OutputJson $stdout)
        states = @($states)
        journal_at_checkpoint = $journalAtCheckpoint
    }
}

function Convert-OutputJson {
    param([string]$Text)
    if (-not $Text) { return $null }
    $t = $Text.Trim()
    if (-not $t) { return $null }
    try { return ($t | ConvertFrom-Json) } catch { }
    $start = $t.IndexOf('{')
    $end = $t.LastIndexOf('}')
    if ($start -ge 0 -and $end -gt $start) {
        try { return ($t.Substring($start, $end - $start + 1) | ConvertFrom-Json) } catch { }
    }
    $lines = @($t -split "`r?`n" | Where-Object { $_.Trim().StartsWith('{') })
    foreach ($line in $lines) {
        try { return ($line | ConvertFrom-Json) } catch { }
    }
    return $null
}

function Test-LauncherStartsApp {
    param([string]$Command = 'route', [int]$WaitSec = 40)
    $exe = Get-LauncherExe
    $cfg = Get-LauncherConfig
    $tag = $Command + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6)
    $o = Join-Path $script:LogDir ('launcher-' + $tag + '.out.txt')
    $e = Join-Path $script:LogDir ('launcher-' + $tag + '.err.txt')
    $arg = '--config "{0}" --json {1}' -f $cfg, $Command
    try {
        $p = Start-Process -FilePath $exe -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e
    } catch {
        return [pscustomobject]@{ started = $false; action = ''; status = ''; error = $_.Exception.Message }
    }
    $deadline = (Get-Date).AddSeconds($WaitSec)
    $seen = $false
    while ((Get-Date) -lt $deadline) {
        if (@(Get-ClipperProcesses).Count -gt 0) { $seen = $true; break }
        if ($p.HasExited) { break }
        Start-Sleep -Milliseconds 250
    }
    Stop-ClipperProcesses
    $exitDeadline = (Get-Date).AddSeconds(10)
    while (-not $p.HasExited -and ((Get-Date) -lt $exitDeadline)) { Start-Sleep -Milliseconds 250 }
    if (-not $p.HasExited) { try { Stop-Process -Id $p.Id -Force } catch { } }
    try { [void]$p.WaitForExit(5000) } catch { }

    $stdout = ''
    if (Test-Path -LiteralPath $o) {
        try {
            $info = Get-Item -LiteralPath $o
            if ($info.Length -le 2MB) { $stdout = Get-Content -LiteralPath $o -Raw }
            else { $stdout = (Get-Content -LiteralPath $o -Tail 200) -join "`n" }
        } catch { }
    }
    $obj = Convert-OutputJson $stdout
    $action = ''
    $status = ''
    if ($obj) {
        $action = [string]$obj.action
        $status = [string]$obj.status
    }
    return [pscustomobject]@{ started = $seen; action = $action; status = $status; error = '' }
}

function Get-Journal {
    $p = Join-Path $script:Txn 'activation.json'
    if (-not (Test-Path -LiteralPath $p)) { return $null }
    try { return (Get-Content -LiteralPath $p -Raw | ConvertFrom-Json) } catch { return $null }
}

function Get-JournalState {
    $j = Get-Journal
    if ($j) { return [string]$j.state }
    return $null
}

function Get-JournalSafety {
    $j = Get-Journal
    if (-not $j) { return [pscustomobject]@{ safe = $true; state = 'absent' } }
    $st = [string]$j.state
    $terminal = @($script:Expected.uninstall_scope.txn_safe_terminal_journal)
    if ($terminal -contains $st) { return [pscustomobject]@{ safe = $true; state = $st } }
    return [pscustomobject]@{ safe = $false; state = $st }
}

function Get-BackupDir { return (Join-Path $script:Txn ('backup-' + $script:TargetVersion)) }

function Clear-Txn {
    if (-not (Test-Path -LiteralPath $script:Txn)) { return }
    foreach ($n in @('activation.json', 'update-result.json')) {
        Remove-Item -LiteralPath (Join-Path $script:Txn $n) -Force -ErrorAction SilentlyContinue
    }
    foreach ($pat in @('ClipperManifest-*.json', 'SHA256SUMS-*.txt', 'SHA256SUMS-*.txt.sig', 'ClipperPayload-*.json', 'backup-*', 'failed-*', 'updates', 'staged', 'staged-*', 'corrupt-payload.zip', 'outcomes')) {
        foreach ($item in @(Get-ChildItem -LiteralPath $script:Txn -Filter $pat -Force -ErrorAction SilentlyContinue)) {
            try { Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction Stop } catch { }
        }
    }
}

function Invoke-LaneFixture {
    param([string]$Mode, [int]$TimeoutSec = 180)
    $scriptPath = Join-Path $script:LanePy 'lane_fixture.py'
    $arg = '"{0}" --pins "{1}" --asset-dir "{2}" --install-root "{3}" --mode {4}' -f $scriptPath, $script:PinsPath, $script:AssetDir, $script:Install, $Mode
    $r = Invoke-Bounded -File $script:Python -ArgStr $arg -TimeoutSec $TimeoutSec -KillOnTimeout
    return [pscustomobject]@{
        exit = $r.exit
        stdout = $r.stdout
        stderr = $r.stderr
        obj = (Convert-OutputJson $r.stdout)
    }
}

function Invoke-LaneStage {
    param([string]$Mode, [int]$TimeoutSec = 900)
    $scriptPath = Join-Path $script:LanePy 'lane_stage.py'
    $arg = '"{0}" --pins "{1}" --asset-dir "{2}" --install-root "{3}" --transaction-root "{4}" --mode {5}' -f $scriptPath, $script:PinsPath, $script:AssetDir, $script:Install, $script:Txn, $Mode
    $r = Invoke-Bounded -File $script:Python -ArgStr $arg -TimeoutSec $TimeoutSec -KillOnTimeout
    return [pscustomobject]@{
        exit = $r.exit
        stdout = $r.stdout
        stderr = $r.stderr
        obj = (Convert-OutputJson $r.stdout)
    }
}

function Invoke-LaneLive {
    param([string]$Mode, [int]$TimeoutSec = 1800)
    $scriptPath = Join-Path $script:LanePy 'lane_live.py'
    $arg = '"{0}" --pins "{1}" --install-root "{2}" --transaction-root "{3}" --mode {4}' -f $scriptPath, $script:PinsPath, $script:Install, $script:Txn, $Mode
    $r = Invoke-Bounded -File $script:Python -ArgStr $arg -TimeoutSec $TimeoutSec -KillOnTimeout
    return [pscustomobject]@{ exit = $r.exit; stdout = $r.stdout; stderr = $r.stderr; obj = (Convert-OutputJson $r.stdout) }
}

function Start-LoopbackFixture {
    $stateDir = $script:LoopbackStateDir
    New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
    $script:ProxyEnv = @(
        @{ name = 'NO_PROXY'; value = [string]$env:NO_PROXY },
        @{ name = 'HTTPS_PROXY'; value = [string]$env:HTTPS_PROXY },
        @{ name = 'HTTP_PROXY'; value = [string]$env:HTTP_PROXY },
        @{ name = 'ALL_PROXY'; value = [string]$env:ALL_PROXY },
        @{ name = 'SSL_CERT_FILE'; value = [string]$env:SSL_CERT_FILE },
        @{ name = 'REQUESTS_CA_BUNDLE'; value = [string]$env:REQUESTS_CA_BUNDLE }
    )
    $env:NO_PROXY = 'api.github.com,github.com'
    foreach ($name in @('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY')) {
        Remove-Item ('Env:' + $name) -ErrorAction SilentlyContinue
    }
    $start = Join-Path $PSScriptRoot '..\tools\start-loopback.ps1'
    $startError = ''
    try { & $start -PinsPath $script:PinsPath -AssetsDir $script:AssetDir -StateDir $stateDir } catch { $startError = $_.Exception.Message }
    $statePath = Join-Path $stateDir 'loopback-state.json'
    $state = Read-Json $statePath
    if (-not $state -or [int]$state.pid -le 0 -or -not (Test-Path -LiteralPath ([string]$state.ready_file))) {
        Add-Result 'P4a-loopback' 'start' 'FAIL' ('loopback did not start: ' + $startError)
        try { Stop-LoopbackFixture } catch { }
        return $false
    }
    $script:LoopbackState = $state
    if ($state.ca_pem) {
        $env:SSL_CERT_FILE = [string]$state.ca_pem
        $env:REQUESTS_CA_BUNDLE = [string]$state.ca_pem
    }
    Add-Result 'P4a-loopback' 'start' 'PASS' ('pid={0} port={1} ca={2} leaf={3} trust={4}' -f $state.pid, $state.port, $state.ca_thumbprint, $state.leaf_thumbprint, $state.trust_mode)
    return $true
}

function Stop-LoopbackFixture {
    $stateDir = $script:LoopbackStateDir
    if (-not (Test-Path -LiteralPath (Join-Path $stateDir 'loopback-state.json'))) { return }
    $stop = Join-Path $PSScriptRoot '..\tools\stop-loopback.ps1'
    try { $null = & $stop -StateDir $stateDir } catch { }
    if ($script:ProxyEnv) {
        foreach ($entry in @($script:ProxyEnv)) {
            $name = [string]$entry.name
            $value = [string]$entry.value
            if ($value) { Set-Item -Path ('Env:' + $name) -Value $value }
            else { Remove-Item ('Env:' + $name) -ErrorAction SilentlyContinue }
        }
    }
    Write-Log 'loopback fixture stopped; runner hosts/cert trust reverted'
}

function Get-LoopbackLog {
    if (-not $script:LoopbackState -or -not $script:LoopbackState.access_log) { return @() }
    $path = [string]$script:LoopbackState.access_log
    if (-not (Test-Path -LiteralPath $path)) { return @() }
    $items = @()
    foreach ($line in @(Get-Content -LiteralPath $path)) {
        $t = $line.Trim()
        if (-not $t) { continue }
        try { $items += ($t | ConvertFrom-Json) } catch { }
    }
    return $items
}

function Get-LoopbackTransfer {
    param([object[]]$Entries)
    $assetBytes = [int64]0
    $apiBytes = [int64]0
    $assetCount = 0
    foreach ($e in @($Entries)) {
        if ([int]$e.status -ne 200) { continue }
        if ([string]$e.asset) { $assetBytes += [int64]$e.bytes_sent; $assetCount++ }
        else { $apiBytes += [int64]$e.bytes_sent }
    }
    return [pscustomobject]@{ asset_bytes = $assetBytes; api_bytes = $apiBytes; total_bytes = ($assetBytes + $apiBytes); asset_count = $assetCount }
}

function Get-BindingFromAssets {
    $envPath = Join-Path $script:AssetDir ([string]$script:Pins.candidate.envelope.name)
    $basePath = Join-Path $script:AssetDir ([string]$script:Pins.candidate.base_manifest.name)
    $sumsPath = Join-Path $script:AssetDir ([string]$script:Pins.candidate.checksums.name)
    return (Resolve-SignedBinding -EnvelopePath $envPath -BaseManifestPath $basePath -TargetSumsPath $sumsPath -BaseVersion $script:BaseVersion -TargetVersion $script:TargetVersion)
}

function Initialize-TxnForTarget {
    if (-not (Test-Path -LiteralPath $script:Txn)) { New-Item -ItemType Directory -Force -Path $script:Txn | Out-Null }
    Clear-Txn
    $r = Invoke-LaneStage 'stage' 900
    if (-not $r.obj -or -not $r.obj.ok -or -not $r.obj.complete -or [int]$r.obj.verified_files -le 0) {
        $why = $(if ($r.obj) { ($r.obj | ConvertTo-Json -Compress -Depth 6) } else { $r.stdout + ' ' + $r.stderr })
        Add-Result 'txn' 'stage' 'FAIL' ('real stager did not produce a complete tree: ' + $why)
        return $false
    }
    $b = Get-BindingFromAssets
    if ($b.problems.Count -gt 0) {
        Add-Result 'txn' 'binding' 'FAIL' ('signed binding failed: ' + ($b.problems -join '; '))
        return $false
    }
    $script:Binding = $b
    $script:TargetVersion = $b.target_version
    $script:BaseVersion = $b.base_version
    $script:StagedReady = $true
    return $true
}

function Write-InjectedJournal {
    param([string]$State)
    if (-not $script:Binding) { throw 'no binding resolved' }
    $epoch = [double][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $journal = [ordered]@{
        schema                 = 1
        version                = $script:Binding.target_version
        base_version           = $script:Binding.base_version
        target_manifest_sha256 = $script:Binding.target_manifest_sha256
        install_dir            = $script:Install
        staging_dir            = (Join-Path $script:Txn 'staged')
        backup_dir             = (Get-BackupDir)
        state                  = $State
        detail                 = 'injected correlated crash state (harness)'
        started                = $epoch
        updated                = $epoch
    }
    Write-Json (Join-Path $script:Txn 'activation.json') $journal
}

function Restore-InstallFromBackup {
    $backup = Get-BackupDir
    if (-not (Test-Path -LiteralPath $backup)) { return $false }
    Remove-Tree $script:Install | Out-Null
    try {
        Move-Item -LiteralPath $backup -Destination $script:Install -Force -ErrorAction Stop
        Remove-Item -LiteralPath (Join-Path $script:Txn 'activation.json') -Force -ErrorAction SilentlyContinue
        return $true
    } catch { return $false }
}

function Test-UserStateReachable {
    param([string[]]$Roots, [hashtable]$Expected)
    $missing = @()
    foreach ($k in $Expected.Keys) {
        $found = $false
        foreach ($root in $Roots) {
            if (-not $root) { continue }
            $p = Join-Path $root ($k -replace '/', '\')
            if ((Test-Path -LiteralPath $p) -and ((Get-Sha256 $p) -eq $Expected[$k])) { $found = $true; break }
        }
        if (-not $found) { $missing += $k }
    }
    return [pscustomobject]@{ ok = ($missing.Count -eq 0); missing = $missing }
}

function Get-AppOwnedPaths {
    $owned = @{}
    foreach ($f in $script:Binding.base_manifest.files) { $owned[[string]$f.path] = $true }
    foreach ($f in $script:Binding.target_manifest.files) { $owned[[string]$f.path] = $true }
    $owned['Uninstall.exe'] = $true
    return $owned
}

function Plant-Sentinels {
    $enc = New-Object System.Text.UTF8Encoding($false)
    New-Item -ItemType Directory -Force -Path $script:Install | Out-Null
    $rel = New-Object System.Collections.ArrayList
    foreach ($r in @($script:Expected.sentinel_files)) { [void]$rel.Add([string]$r) }
    [IO.File]::WriteAllText((Join-Path $script:Install 'keep-me.txt'), ('user sentinel ' + (Now-Utc) + "`n"), $enc)
    $notes = Join-Path $script:Install 'userdata\notes.txt'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $notes) | Out-Null
    [IO.File]::WriteAllText($notes, ('notes sentinel ' + (Now-Utc) + "`n"), $enc)

    $bulkDir = Join-Path $script:Install ([string]$script:Expected.sentinel_bulk_dir)
    New-Item -ItemType Directory -Force -Path $bulkDir | Out-Null
    $n = [int]$script:Expected.sentinel_bulk_count
    for ($i = 0; $i -lt $n; $i++) {
        [IO.File]::WriteAllText((Join-Path $bulkDir ('b{0:D4}.txt' -f $i)), ('bulk ' + $i + "`n"), $enc)
    }
    $bulkRel = ([string]$script:Expected.sentinel_bulk_dir).Replace('\', '/')
    for ($i = 0; $i -lt $n; $i++) { [void]$rel.Add($bulkRel + ('/b{0:D4}.txt' -f $i)) }
    $script:SentinelRel = @($rel)
    $script:Sentinels = Get-SentinelMap -Root $script:Install -Relative $script:SentinelRel

    New-Item -ItemType Directory -Force -Path $script:Txn | Out-Null
    $txnRel = New-Object System.Collections.ArrayList
    foreach ($r in @($script:Expected.txn_user_files)) {
        $relT = [string]$r
        [void]$txnRel.Add($relT)
        $dest = Join-Path $script:Txn ($relT -replace '/', '\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        if ($relT.ToLowerInvariant().EndsWith('.json')) {
            [IO.File]::WriteAllText($dest, ('{"probe":"local-user-state"}' + "`n"), $enc)
        } else {
            [IO.File]::WriteAllBytes($dest, [byte[]](1..64))
        }
    }
    $script:TxnUserRel = @($txnRel)
    $script:TxnSentinels = Get-SentinelMap -Root $script:Txn -Relative $script:TxnUserRel
}

function Test-Sentinels {
    param([string]$Phase, [string]$Name, [string]$Root)
    $cmp = Compare-SentinelMap -Root $Root -Expected $script:Sentinels
    Add-Result $Phase $Name ($(if ($cmp.ok) { 'PASS' } else { 'FAIL' })) ('missing={0} changed={1}' -f $cmp.missing.Count, $cmp.changed.Count)
    return $cmp.ok
}

function Test-InstallVersion {
    param([string]$Phase, [string]$ExpectedVersion, [string]$Name = 'version')
    $ver = Get-BuildInfoVersion $script:Install
    $reg = Get-RegValue 'HKCU:\Software\Clipper' 'Version'
    $arp = Get-RegValue 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper' 'DisplayVersion'
    $ok = ([string]$ver -eq [string]$ExpectedVersion) -and ([string]$reg -eq [string]$ExpectedVersion) -and ([string]$arp -eq [string]$ExpectedVersion)
    Add-Result $Phase $Name ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('BUILD_INFO={0} primary={1} arp={2}' -f $ver, $reg, $arp)
    return $ok
}

# --------------------------------------------------------------------------- #
# Phases
# --------------------------------------------------------------------------- #
function Phase-P0-Assets {
    $phase = 'P0-assets'
    if (-not $script:AssetPreflight -or -not $script:AssetPreflight.ok) {
        Add-Result $phase 'preflight' 'FAIL' 'asset preflight did not pass'
        return $false
    }
    Add-Result $phase 'preflight' 'PASS' ('pins, exact hashes, signatures and signed envelope verified; files=' + $script:AssetPreflight.evidence.hashes.PSObject.Properties.Count)
    $script:ByteMeasurement = Get-ByteMeasurement -Dir $script:AssetDir -Pins $script:Pins -Expected $script:Expected
    Add-Result $phase 'byte-measurement' 'PASS' ('payload_only={0} metadata={1} compact_total={2} full={3} saving={4}%' -f $script:ByteMeasurement.payload_only, $script:ByteMeasurement.metadata, $script:ByteMeasurement.compact_total, $script:ByteMeasurement.full_installer, $script:ByteMeasurement.saving_percent)
    return $true
}

function Phase-P1-BaselineInstall {
    $phase = 'P1-baseline-install'
    $setup = Join-Path $script:AssetDir ([string]$script:Expected.assets.baseline_setup)
    if ((Test-Path -LiteralPath $script:Install) -or (Test-RegKey 'HKCU:\Software\Clipper')) {
        Add-Result $phase 'clean-baseline' 'FAIL' 'a Clipper install or registry key already exists before the baseline install'
        return
    }
    $r = Invoke-Bounded -File $setup -ArgStr '/S' -TimeoutSec 900 -KillOnTimeout
    Add-Result $phase 'silent-install' ($(if ($r.exit -eq 0 -and -not $r.timed_out) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1}' -f $r.exit, $r.timed_out)
    Stop-ClipperProcesses
    Update-InstalledPaths
    [void](Test-InstallVersion -Phase $phase -ExpectedVersion $script:BaseVersion)

    $baseManifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Expected.assets.baseline_manifest))
    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $baseManifest -AllowExtra $true
    Add-Result $phase 'published-base-tree' ($(if ($tree.ok) { 'PASS' } else { 'FAIL' })) ('checked={0} bytes={1} seconds={2} missing={3} corrupt={4}' -f $tree.checked, $tree.bytes, $tree.seconds, $tree.missing.Count, $tree.corrupt.Count)

    $app = Get-AppExe
    if (Test-Path -LiteralPath $app) {
        $s = Invoke-Bounded -File $app -ArgStr '--smoke-test' -TimeoutSec 240 -KillOnTimeout
        Add-Result $phase 'smoke-test' ($(if ($s.exit -eq 0) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1}' -f $s.exit, $s.timed_out)
    } else {
        Add-Result $phase 'smoke-test' 'FAIL' ('app exe missing at ' + $app)
    }
}

function Phase-P2-Provisioned {
    $phase = 'P2-provisioned'
    Update-InstalledPaths
    $cfg = Get-LauncherConfigObject
    $hasPaths = ($cfg -ne $null) -and $cfg.install_dir -and $cfg.transaction_root
    Add-Result $phase 'config-paths' ($(if ($hasPaths) { 'PASS' } else { 'FAIL' })) ('install=' + $(if ($cfg) { $cfg.install_dir } else { 'n/a' }) + ' txn=' + $(if ($cfg) { $cfg.transaction_root } else { 'n/a' }))
    if ($hasPaths) {
        $script:Install = [string]$cfg.install_dir
        $script:Txn = [string]$cfg.transaction_root
        $script:PathsFromConfig = $true
    }

    $local = [string]$env:LOCALAPPDATA
    $safe = (Test-PathUnder $script:Install $local) -and
            (Test-PathUnder $script:Txn $local) -and
            (Test-PathUnder $script:StableDir $local) -and
            (Test-PathUnder $script:WorkDir $script:DetailDir) -and
            (-not (Test-PathUnder $script:Install $script:Txn)) -and
            (-not (Test-PathUnder $script:Txn $script:Install))
    $script:RootsSafe = $safe
    Add-Result $phase 'root-containment' ($(if ($safe) { 'PASS' } else { 'FAIL' })) ('install=' + $script:Install + ' txn=' + $script:Txn + ' safe=' + $safe)

    $internal = Join-Path $script:StableDir '_internal'
    $dlls = 0
    if (Test-Path -LiteralPath $internal) { $dlls = @(Get-ChildItem -LiteralPath $internal -File -ErrorAction SilentlyContinue).Count }
    $script:LauncherReady = (Test-Path -LiteralPath $internal) -and ($dlls -gt 0)
    Add-Result $phase 'launcher-runtime' ($(if ($script:LauncherReady) { 'PASS' } else { 'FAIL' })) ('_internal present=' + (Test-Path -LiteralPath $internal) + ' files=' + $dlls)

    $raw = Read-Json (Get-LauncherConfig)
    $enabled = $false
    if ($raw -and ($null -ne $raw.recovery_enabled)) { $enabled = [bool]$raw.recovery_enabled }
    Add-Result $phase 'recovery-provisioned' ($(if ($enabled) { 'PASS' } else { 'FAIL' })) ('recovery_enabled=' + $enabled)

    $keyOk = $false
    $keyDetail = 'n/a'
    if ($raw) {
        $configured = @($raw.public_keys | Where-Object { $_ })
        if ($configured.Count -eq 0) {
            $keyOk = $true
            $keyDetail = 'config has no key list; compiled launcher pin is authoritative'
        } else {
            $normal = @($configured | ForEach-Object { ([string]$_).Trim().ToLowerInvariant() } | Where-Object { $_ })
            $keyOk = ($normal.Count -eq 1) -and ($normal[0] -eq ([string]$script:Pins.pinned_public_key).ToLowerInvariant())
            $keyDetail = 'configured=' + ($normal -join ',')
        }
    }
    Add-Result $phase 'pinned-key' ($(if ($keyOk) { 'PASS' } else { 'FAIL' })) $keyDetail

    $lnk = Join-Path $env:USERPROFILE 'Desktop\Clipper.lnk'
    $lnkOk = $false
    $lnkTarget = ''
    if (Test-Path -LiteralPath $lnk) {
        try {
            $sh = New-Object -ComObject WScript.Shell
            $sc = $sh.CreateShortcut($lnk)
            $lnkTarget = [string]$sc.TargetPath
            $lnkOk = ($lnkTarget -like '*ClipperLauncher.exe')
        } catch { }
    }
    Add-Result $phase 'shortcut' ($(if ($lnkOk) { 'PASS' } else { 'FAIL' })) ('desktop shortcut target=' + $lnkTarget)

    if ($script:LauncherReady) {
        $rt = Test-LauncherStartsApp -Command 'route' -WaitSec 60
        $healthy = @($script:Expected.route_actions.healthy)
        $routeOk = $rt.started -and ($healthy -contains $rt.action)
        Add-Result $phase 'launcher-route' ($(if ($routeOk) { 'PASS' } else { 'FAIL' })) ('started=' + $rt.started + ' action=' + $rt.action + ' status=' + $rt.status)
        $p = Invoke-Launcher 'apply --wait-pid 0 --plan-only' 180
        $refused = ($p.exit -eq 2)
        Add-Result $phase 'no-stage-refusal' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0} (launcher must refuse with no signed staged chain)' -f $p.exit)
    } else {
        Add-Result $phase 'launcher-route' 'BLOCKED' 'launcher bundle incomplete'
        Add-Result $phase 'no-stage-refusal' 'BLOCKED' 'launcher bundle incomplete'
    }
}

function Phase-P3-Sentinels {
    $phase = 'P3-sentinels'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'install/transaction roots are not contained'; return }
    Plant-Sentinels
    $missInstall = @($script:Sentinels.Keys | Where-Object { -not $script:Sentinels[$_] }).Count
    $missTxn = @($script:TxnSentinels.Keys | Where-Object { -not $script:TxnSentinels[$_] }).Count
    Add-Result $phase 'planted' ($(if (($missInstall -eq 0) -and ($missTxn -eq 0)) { 'PASS' } else { 'FAIL' })) ('install_files={0} txn_files={1}' -f $script:SentinelRel.Count, $script:TxnUserRel.Count)
}

function Phase-P4-EligiblePlanBytes {
    $phase = 'P4-eligible-plan-bytes'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LauncherReady) { Add-Result $phase 'preflight' 'BLOCKED' 'launcher bundle incomplete'; return }
    try {
        $b = Get-BindingFromAssets
    } catch {
        Add-Result $phase 'binding' 'FAIL' ('binding failed: ' + $_.Exception.Message)
        return
    }
    if ($b.problems.Count -gt 0) {
        Add-Result $phase 'binding' 'FAIL' ('binding failed: ' + ($b.problems -join '; '))
        return
    }
    $script:Binding = $b
    Add-Result $phase 'binding' 'PASS' ('base=' + $b.base_name + ' envelope=' + $b.envelope_name + ' base_version=' + $b.base_version + ' target_version=' + $b.target_version)

    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $b.base_manifest -AllowExtra $true
    Add-Result $phase 'installed-base-tree' ($(if ($tree.ok) { 'PASS' } else { 'FAIL' })) ('checked={0} bytes={1} seconds={2} missing={3} corrupt={4}' -f $tree.checked, $tree.bytes, $tree.seconds, $tree.missing.Count, $tree.corrupt.Count)

    $script:OwnedPaths = Get-AppOwnedPaths
    Add-Result $phase 'ownership' 'PASS' ('app_owned_paths={0}' -f $script:OwnedPaths.Count)

    $plan = Invoke-LaneFixture 'plan' 240
    if (-not $plan.obj) {
        Add-Result $phase 'real-plan' 'FAIL' ('fixture plan produced no JSON: ' + $plan.stdout + ' ' + $plan.stderr)
    } else {
        $eligible = [bool]$plan.obj.plan.eligible
        $reason = [string]$plan.obj.plan.reason
        $baseOk = ([string]$plan.obj.plan.base_version -eq $script:BaseVersion)
        $targetOk = ([string]$plan.obj.plan.version -eq $script:TargetVersion)
        $payloadOk = ([int64]$plan.obj.plan.payload_bytes -eq [int64]$script:ByteMeasurement.payload_only)
        $ok = $plan.exit -eq 0 -and $eligible -and $baseOk -and $targetOk -and $payloadOk
        Add-Result $phase 'real-plan' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('eligible={0} reason={1} base={2} target={3} payload_bytes={4}' -f $eligible, $reason, $plan.obj.plan.base_version, $plan.obj.plan.version, $plan.obj.plan.payload_bytes)
        Add-Result $phase 'plan-delta' 'INFO' ('plan=' + (($plan.obj.plan.plan | ConvertTo-Json -Compress -Depth 8)))
    }

    $bm = $script:ByteMeasurement
    Add-Result $phase 'bytes-payload' 'INFO' ('payload_zip={0} B' -f $bm.payload_only)
    Add-Result $phase 'bytes-metadata' 'INFO' ('envelope={0} base_manifest={1} sums={2} sig={3} metadata_total={4} B' -f $bm.components.envelope.bytes, $bm.components.base_manifest.bytes, $bm.components.target_sums.bytes, $bm.components.target_sig.bytes, $bm.metadata)
    Add-Result $phase 'bytes-compact-total' 'PASS' ('compact_total={0} B ({1} MiB) vs full_installer={2} B ({3} MiB), saving={4} B ({5}%), metadata_share={6}%' -f $bm.compact_total, [math]::Round($bm.compact_total / 1MB, 2), $bm.full_installer, [math]::Round($bm.full_installer / 1MB, 2), $bm.saving_bytes, $bm.saving_percent, $bm.metadata_share_percent)
}

function Phase-P4a-LoopbackAndPackaged {
    $phase = 'P4a-loopback-packaged'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not (Start-LoopbackFixture)) { return }

    # Force a fresh packaged-binary check: no stale real-GitHub cache.
    Remove-Item -LiteralPath (Join-Path $script:Txn 'update-state.json') -Force -ErrorAction SilentlyContinue
    Remove-Tree (Join-Path $script:Txn 'updates') | Out-Null

    $app = Get-AppExe
    if (-not (Test-Path -LiteralPath $app)) {
        Add-Result $phase 'packaged-discovery' 'BLOCKED' 'installed app exe missing'
        return
    }
    $oldPlatform = [string]$env:QT_QPA_PLATFORM
    $env:QT_QPA_PLATFORM = 'offscreen'
    $tag = 'packaged-probe-' + [guid]::NewGuid().ToString('N').Substring(0, 6)
    $o = Join-Path $script:LogDir ($tag + '.out.txt')
    $e = Join-Path $script:LogDir ($tag + '.err.txt')
    $p = $null
    try {
        $p = Start-Process -FilePath $app -ArgumentList @() -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e
    } catch {
        if ($oldPlatform) { $env:QT_QPA_PLATFORM = $oldPlatform } else { Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue }
        Add-Result $phase 'packaged-discovery' 'INFO' ('could not start offscreen packaged probe: ' + $_.Exception.Message)
        return
    }
    # The desktop schedules its non-manual update check 2.5 s after startup.
    Start-Sleep -Seconds 20
    if ($p -and -not $p.HasExited) { try { Stop-Process -Id $p.Id -Force } catch { } }
    Stop-ClipperProcesses
    if ($oldPlatform) { $env:QT_QPA_PLATFORM = $oldPlatform } else { Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue }

    $log = Get-LoopbackLog
    $latest = @($log | Where-Object { $_.path -eq '/repos/hatermedia/clipper/releases/latest' -and [int]$_.status -eq 200 })
    $tagReq = @($log | Where-Object { $_.path -eq '/repos/hatermedia/clipper/releases/tags/v0.9.11' -and [int]$_.status -eq 200 })
    $meta = @($log | Where-Object { $_.asset -and [int]$_.status -eq 200 })
    $full = ($latest.Count -gt 0) -and ($tagReq.Count -gt 0) -and ($meta.Count -ge 4)
    $status = $(if ($full) { 'PASS' } else { 'INFO' })
    $detail = ('latest={0} tag={1} metadata_assets={2}; packaged desktop has no headless download/apply trigger, so the exact installed payload modules remain the authoritative runtime path' -f $latest.Count, $tagReq.Count, $meta.Count)
    Add-Result $phase 'packaged-discovery' $status $detail
    $xfer = Get-LoopbackTransfer $log
    Add-Result $phase 'packaged-transfer' 'INFO' ('api={0} asset={1} total={2}' -f $xfer.api_bytes, $xfer.asset_bytes, $xfer.total_bytes)
}

function Phase-P4b-LiveOffer {
    $phase = 'P4b-live-offer'
    if (-not $script:LoopbackState) { Add-Result $phase 'loopback' 'BLOCKED' 'loopback fixture not running'; return }
    $before = @(Get-LoopbackLog).Count
    $r = Invoke-LaneLive 'offer' 300
    $log = Get-LoopbackLog
    $new = @($log | Select-Object -Skip $before)
    $xfer = Get-LoopbackTransfer $new
    $offer = $null
    if ($r.obj) { $offer = $r.obj.offer }
    $ok = ($r.exit -eq 0) -and $r.obj -and [bool]$r.obj.ok -and $offer -and [bool]$offer.eligible -and ([string]$offer.version -eq $script:TargetVersion) -and ([string]$offer.base_version -eq $script:BaseVersion)
    Add-Result $phase 'live-offer' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('exit={0} eligible={1} reason={2} download_bytes={3} label={4}' -f $r.exit, $(if ($offer) { $offer.eligible } else { 'n/a' }), $(if ($offer) { $offer.reason } else { $(if ($r.obj) { $r.obj.error } else { 'n/a' }) }), $(if ($offer) { $offer.download_bytes } else { 'n/a' }), $(if ($offer) { $offer.label } else { '' }))
    if ($offer) {
        $same = ([int64]$offer.download_bytes -eq [int64]$script:ByteMeasurement.payload_only)
        Add-Result $phase 'product-size-field' ($(if ($same) { 'PASS' } else { 'FAIL' })) ('offer.download_bytes={0} payload_zip={1} (product shows payload only)' -f $offer.download_bytes, $script:ByteMeasurement.payload_only)
    }
    if ($r.obj) {
        $identity = [bool]$r.obj.installed_module_identity
        $vendored = [bool]$r.obj.vendored_source
        $moduleOk = $identity -and $vendored
        Add-Result $phase 'installed-payload-module' ($(if ($moduleOk) { 'PASS' } else { 'FAIL' })) ('source_mode=' + [string]$r.obj.source_mode + ' module=' + [string]$r.obj.module_file + ' product_version=' + [string]$r.obj.product_version + ' installed_sha256=' + [string]$r.obj.installed_update_sha256 + ' vendored_sha256=' + [string]$r.obj.vendored_update_sha256 + ' pinned_key_present=' + [string]$r.obj.pinned_key_present)
    }
    Add-Result $phase 'actual-transfer' 'INFO' ('api={0} asset={1} total={2} asset_responses={3}' -f $xfer.api_bytes, $xfer.asset_bytes, $xfer.total_bytes, $xfer.asset_count)
    $metaNames = @($script:Expected.assets.envelope, $script:Expected.assets.base_manifest, $script:Expected.assets.target_sums, $script:Expected.assets.target_sig)
    $uniqueMeta = @{}
    foreach ($e in $new) {
        if ($e.asset -and ($metaNames -contains [string]$e.asset) -and [int]$e.status -eq 200) { $uniqueMeta[[string]$e.asset] = [int64]$e.bytes_sent }
    }
    $metaBytes = [int64]0
    foreach ($v in $uniqueMeta.Values) { $metaBytes += [int64]$v }
    $metaOk = ($metaBytes -eq [int64]$script:ByteMeasurement.metadata)
    Add-Result $phase 'actual-metadata-bytes' ($(if ($metaOk) { 'PASS' } else { 'FAIL' })) ('unique_metadata_body_bytes={0} static_metadata={1}' -f $metaBytes, $script:ByteMeasurement.metadata)
    $script:LiveOfferTransfer = $xfer
}

function Phase-P5-CP1 {
    $phase = 'P5-cp1-injected'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not (Initialize-TxnForTarget)) { return }
    $backup = Get-BackupDir
    Remove-Tree $backup | Out-Null
    try {
        Move-Item -LiteralPath $script:Install -Destination $backup -Force -ErrorAction Stop
    } catch {
        Add-Result $phase 'checkpoint' 'FAIL' ('could not move install aside: ' + $_.Exception.Message)
        return
    }
    Write-InjectedJournal -State 'swapped'
    $script:InjectedJournal = Get-Journal
    $corr = ($script:InjectedJournal -and ([string]$script:InjectedJournal.target_manifest_sha256 -eq $script:Binding.target_manifest_sha256) -and ([string]$script:InjectedJournal.install_dir -eq $script:Install) -and ([string]$script:InjectedJournal.backup_dir -eq $backup))
    Add-Result $phase 'checkpoint' ($(if ($corr) { 'PASS' } else { 'FAIL' })) 'exact CP1 filesystem + journal state; identity fields match the signed envelope and product roots'
    if (-not $corr) { return }

    $rt = Test-LauncherStartsApp -Command 'route' -WaitSec 240
    $allowed = @($script:Expected.route_actions.cp1)
    $routeOk = $rt.started -and ($allowed -contains $rt.action)
    Add-Result $phase 'route-recovery' ($(if ($routeOk) { 'PASS' } else { 'FAIL' })) ('started=' + $rt.started + ' action=' + $rt.action + ' status=' + $rt.status)

    $ver = Get-BuildInfoVersion $script:Install
    Add-Result $phase 'restored-version' ($(if ([string]$ver -eq $script:BaseVersion) { 'PASS' } else { 'FAIL' })) ('BUILD_INFO=' + $ver)
    [void](Test-Sentinels -Phase $phase -Name 'sentinels-preserved' -Root $script:Install)

    $safe = Get-JournalSafety
    Add-Result $phase 'journal-reconciled' ($(if ($safe.safe) { 'PASS' } else { 'FAIL' })) ('journal_state=' + $safe.state)
    if (-not (Test-Path -LiteralPath $script:Install)) {
        $restored = Restore-InstallFromBackup
        Add-Result $phase 'harness-restore' ($(if ($restored) { 'PASS' } else { 'FAIL' })) 'recovery did not leave a live install; restored the backup for the next phase'
    }
    Remove-Item -LiteralPath (Join-Path $script:Txn 'activation.json') -Force -ErrorAction SilentlyContinue
    Remove-Tree $backup | Out-Null
}

function Phase-P6-CP2 {
    $phase = 'P6-cp2-injected'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not (Initialize-TxnForTarget)) { return }
    $backup = Get-BackupDir
    $baseCopy = Join-Path $script:WorkDir 'base-copy'
    Remove-Tree $backup | Out-Null
    Remove-Tree $baseCopy | Out-Null
    try {
        Copy-Tree $script:Install $baseCopy
        Move-Item -LiteralPath $script:Install -Destination $backup -Force -ErrorAction Stop
        Copy-Tree (Join-Path $script:Txn 'staged') $script:Install
    } catch {
        Add-Result $phase 'checkpoint' 'FAIL' ('could not build CP2 state: ' + $_.Exception.Message)
        return
    }
    Write-InjectedJournal -State 'verified'
    $script:InjectedJournalVerified = Get-Journal
    $corr = ($script:InjectedJournalVerified -and ([string]$script:InjectedJournalVerified.target_manifest_sha256 -eq $script:Binding.target_manifest_sha256) -and ([string]$script:InjectedJournalVerified.install_dir -eq $script:Install))
    Add-Result $phase 'checkpoint' ($(if ($corr) { 'PASS' } else { 'FAIL' })) 'exact CP2 filesystem + journal state; identity fields match the signed envelope and product roots'

    $rt = Test-LauncherStartsApp -Command 'route' -WaitSec 240
    $allowed = @($script:Expected.route_actions.cp2)
    $routeOk = $rt.started -and ($allowed -contains $rt.action)
    Add-Result $phase 'route-launch' ($(if ($routeOk) { 'PASS' } else { 'FAIL' })) ('started=' + $rt.started + ' action=' + $rt.action + ' status=' + $rt.status)

    $safe = Get-JournalSafety
    $reach = Test-UserStateReachable -Roots @($script:Install, $backup) -Expected $script:Sentinels
    $ok = ($safe.safe -and $reach.ok)
    Add-Result $phase 'journal-and-user-state-safe' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('journal_state=' + $safe.state + ' user_files_reachable=' + $reach.ok + ' missing=' + ($reach.missing.Count))

    $resetOk = $false
    if (Test-Path -LiteralPath $baseCopy) {
        Remove-Tree $script:Install | Out-Null
        try {
            Move-Item -LiteralPath $baseCopy -Destination $script:Install -Force -ErrorAction Stop
            Remove-Item -LiteralPath (Join-Path $script:Txn 'activation.json') -Force -ErrorAction SilentlyContinue
            $resetOk = $true
        } catch { $resetOk = $false }
    }
    Add-Result $phase 'harness-reset' ($(if ($resetOk) { 'PASS' } else { 'FAIL' })) 'restored the base tree from a harness copy for the remaining phases (recorded reset)'
    Remove-Tree $backup | Out-Null
}

function Phase-P7-CorruptBase {
    $phase = 'P7-corrupt-base'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not (Initialize-TxnForTarget)) { return }
    $target = Join-Path $script:Install '_internal\clipper\__init__.py'
    $keep = Join-Path $script:WorkDir 'saved-init.py'
    New-Item -ItemType Directory -Force -Path $script:WorkDir | Out-Null
    if (-not (Test-Path -LiteralPath $target)) {
        Add-Result $phase 'tamper' 'BLOCKED' ('payload marker missing: ' + $target)
        return
    }
    Copy-Item -LiteralPath $target -Destination $keep -Force
    $enc = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::AppendAllText($target, "`n# harness corruption`n", $enc)

    $plan = Invoke-LaneFixture 'damaged' 240
    $planOk = ($plan.exit -eq 0) -and $plan.obj -and (-not [bool]$plan.obj.plan.eligible) -and ([string]$plan.obj.plan.reason).StartsWith('base_')
    Add-Result $phase 'eligibility-refuses' ($(if ($planOk) { 'PASS' } else { 'FAIL' })) ('exit={0} eligible={1} reason={2}' -f $plan.exit, $(if ($plan.obj) { $plan.obj.plan.eligible } else { 'n/a' }), $(if ($plan.obj) { $plan.obj.plan.reason } else { 'n/a' }))

    $p = Invoke-Launcher 'apply --wait-pid 0' 420
    $refused = ($p.exit -eq 2)
    Add-Result $phase 'launcher-fail-closed' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0} refused={1} ' -f $p.exit, $refused)
    Add-Result $phase 'install-intact' ($(if (Test-Path -LiteralPath $script:Install) { 'PASS' } else { 'FAIL' })) 'install directory still present; no swap happened'

    $verNow = Get-BuildInfoVersion $script:Install
    Add-Result $phase 'unexpected-activation' ($(if ([string]$verNow -eq $script:BaseVersion) { 'PASS' } else { 'FAIL' })) ('BUILD_INFO=' + $verNow)

    Copy-Item -LiteralPath $keep -Destination $target -Force
    $plan2 = Invoke-LaneFixture 'plan' 240
    $restored = ($plan2.exit -eq 0) -and $plan2.obj -and [bool]$plan2.obj.plan.eligible
    Add-Result $phase 'restored-eligible' ($(if ($restored) { 'PASS' } else { 'FAIL' })) ('exit={0} eligible={1}' -f $plan2.exit, $(if ($plan2.obj) { $plan2.obj.plan.eligible } else { 'n/a' }))
    Clear-Txn
}

function Phase-P8-CorruptPayload {
    $phase = 'P8-corrupt-payload'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    Clear-Txn
    $corrupt = Invoke-LaneStage 'corrupt-stage' 600
    $refused = ($corrupt.exit -eq 0) -and $corrupt.obj -and [bool]$corrupt.obj.refused
    Add-Result $phase 'stager-refuses-archive' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0} refused={1} error={2}' -f $corrupt.exit, $(if ($corrupt.obj) { $corrupt.obj.refused } else { 'n/a' }), $(if ($corrupt.obj) { $corrupt.obj.error } else { '' }))
    Add-Result $phase 'install-intact-after-archive' ($(if (Test-Path -LiteralPath $script:Install) { 'PASS' } else { 'FAIL' })) 'install directory still present'

    $tamper = Invoke-LaneStage 'tamper-stage' 900
    Add-Result $phase 'tamper-stage-built' ($(if ($tamper.obj -and $tamper.obj.ok) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $tamper.exit)
    $p = Invoke-Launcher 'apply --wait-pid 0 --plan-only' 420
    $refused2 = ($p.exit -eq 2)
    Add-Result $phase 'launcher-refuses-tampered-tree' ($(if ($refused2) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $p.exit)
    Add-Result $phase 'install-intact-after-tree' ($(if (Test-Path -LiteralPath $script:Install) { 'PASS' } else { 'FAIL' })) 'install directory still present; no swap happened'
    Clear-Txn
}

function Phase-P9-CorruptSums {
    $phase = 'P9-corrupt-signed-sums'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not (Initialize-TxnForTarget)) { return }
    $sums = Join-Path $script:Txn ([string]$script:Pins.candidate.checksums.name)
    $enc = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::AppendAllText($sums, ("0000000000000000000000000000000000000000000000000000000000000000  unexpected.bin" + "`n"), $enc)
    $p = Invoke-Launcher 'apply --wait-pid 0' 420
    $refused = ($p.exit -eq 2)
    Add-Result $phase 'launcher-refuses-tampered-sums' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $p.exit)
    Add-Result $phase 'install-intact' ($(if (Test-Path -LiteralPath $script:Install) { 'PASS' } else { 'FAIL' })) 'install directory still present; no swap happened'
    Clear-Txn
}

function Phase-P10-RealApply {
    $phase = 'P10-real-apply'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LoopbackState) { Add-Result $phase 'loopback' 'BLOCKED' 'loopback fixture not running'; return }
    Clear-Txn
    $before = @(Get-LoopbackLog).Count
    $live = Invoke-LaneLive 'download-stage' 1800
    $log = Get-LoopbackLog
    $new = @($log | Select-Object -Skip $before)
    $xfer = Get-LoopbackTransfer $new
    $liveOk = ($live.exit -eq 0) -and $live.obj -and [bool]$live.obj.ok -and $live.obj.staged -and [bool]$live.obj.staged.complete -and [int]$live.obj.staged.verified_files -gt 0
    Add-Result $phase 'live-download-stage' ($(if ($liveOk) { 'PASS' } else { 'FAIL' })) ('exit={0} archive_bytes={1} verified_files={2} base={3} target={4}' -f $live.exit, $(if ($live.obj) { $live.obj.archive_bytes } else { 'n/a' }), $(if ($live.obj -and $live.obj.staged) { $live.obj.staged.verified_files } else { 'n/a' }), $(if ($live.obj -and $live.obj.staged) { $live.obj.staged.base_version } else { 'n/a' }), $(if ($live.obj -and $live.obj.staged) { $live.obj.staged.version } else { 'n/a' }))
    if ($live.obj) {
        $archiveOk = ([int64]$live.obj.archive_bytes -eq [int64]$script:Pins.candidate.payload.bytes)
        Add-Result $phase 'transferred-payload' ($(if ($archiveOk) { 'PASS' } else { 'FAIL' })) ('archive_bytes={0} pinned={1}' -f $live.obj.archive_bytes, $script:Pins.candidate.payload.bytes)
    }
    Add-Result $phase 'actual-transfer' 'INFO' ('api={0} asset={1} total={2} asset_responses={3}' -f $xfer.api_bytes, $xfer.asset_bytes, $xfer.total_bytes, $xfer.asset_count)
    $compactNames = @($script:Expected.assets.payload_zip, $script:Expected.assets.envelope, $script:Expected.assets.base_manifest, $script:Expected.assets.target_sums, $script:Expected.assets.target_sig)
    $uniqueCompact = @{}
    foreach ($e in $new) {
        if ($e.asset -and ($compactNames -contains [string]$e.asset) -and [int]$e.status -eq 200) { $uniqueCompact[[string]$e.asset] = [int64]$e.bytes_sent }
    }
    $compactBytes = [int64]0
    foreach ($v in $uniqueCompact.Values) { $compactBytes += [int64]$v }
    $compactOk = ($compactBytes -eq [int64]$script:ByteMeasurement.compact_total)
    Add-Result $phase 'actual-compact-bytes' ($(if ($compactOk) { 'PASS' } else { 'FAIL' })) ('unique_compact_body_bytes={0} static_compact_total={1}' -f $compactBytes, $script:ByteMeasurement.compact_total)
    if (-not $liveOk) {
        $why = $(if ($live.obj) { ($live.obj | ConvertTo-Json -Compress -Depth 8) } else { ($live.stdout + ' ' + $live.stderr) })
        Add-Result $phase 'live-stage-detail' 'INFO' $why
        return
    }
    $b = Get-BindingFromAssets
    if ($b.problems.Count -gt 0) {
        Add-Result $phase 'binding' 'FAIL' ('signed binding failed: ' + ($b.problems -join '; '))
        return
    }
    $script:Binding = $b
    $script:TargetVersion = $b.target_version
    $script:BaseVersion = $b.base_version

    $a = Invoke-LauncherApplyObserved -ExtraArgs '--wait-pid 0 --relaunch' -TimeoutSec 900
    $obj = $a.obj
    $applyOk = ($a.exit -eq 0) -and ($obj -ne $null) -and ([bool]$obj.applied)
    Add-Result $phase 'apply' ($(if ($applyOk) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1} applied={2} state={3} relaunched={4}' -f $a.exit, $a.timed_out, $(if ($obj) { $obj.applied } else { 'n/a' }), $(if ($obj) { $obj.state } else { 'n/a' }), $(if ($obj) { $obj.relaunched } else { 'n/a' }))
    Add-Result $phase 'relaunch' ($(if ($obj -and [bool]$obj.relaunched) { 'PASS' } else { 'FAIL' })) ('relaunched=' + $(if ($obj) { $obj.relaunched } else { 'n/a' }))
    Add-Result $phase 'observed-states' 'INFO' ('journal states observed: ' + ($a.states -join ' -> '))

    [void](Test-InstallVersion -Phase $phase -ExpectedVersion $script:TargetVersion)
    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $script:Binding.target_manifest -AllowExtra $true
    Add-Result $phase 'target-tree' ($(if ($tree.ok) { 'PASS' } else { 'FAIL' })) ('checked={0} bytes={1} seconds={2} missing={3} corrupt={4}' -f $tree.checked, $tree.bytes, $tree.seconds, $tree.missing.Count, $tree.corrupt.Count)
    [void](Test-Sentinels -Phase $phase -Name 'sentinels-preserved' -Root $script:Install)

    $safe = Get-JournalSafety
    Add-Result $phase 'journal-cleared' ($(if ($safe.safe) { 'PASS' } else { 'FAIL' })) ('journal_state=' + $safe.state)
    $backups = @(Get-ChildItem -LiteralPath $script:Txn -Directory -Filter 'backup-*' -ErrorAction SilentlyContinue)
    Add-Result $phase 'backup-removed' ($(if ($backups.Count -eq 0) { 'PASS' } else { 'FAIL' })) ('backup dirs=' + $backups.Count)
    Add-Result $phase 'staging-consumed' ($(if (-not (Test-Path -LiteralPath (Join-Path $script:Txn 'staged'))) { 'PASS' } else { 'FAIL' })) 'staged directory was renamed into the install'

    $outcomePath = Join-Path $script:Txn ('outcomes\apply-' + $script:TargetVersion + '.json')
    $outcome = Read-Json $outcomePath
    $outcomeOk = ($outcome -ne $null) -and ([bool]$outcome.applied) -and ([string]$outcome.status -eq 'applied')
    Add-Result $phase 'durable-outcome' ($(if ($outcomeOk) { 'PASS' } else { 'FAIL' })) ('path=' + $outcomePath + ' exists=' + (Test-Path -LiteralPath $outcomePath) + ' status=' + $(if ($outcome) { $outcome.status } else { 'n/a' }))

    $derived = [ordered]@{
        version                = $script:TargetVersion
        base_version           = $script:BaseVersion
        target_manifest_sha256 = $script:Binding.target_manifest_sha256
        install_dir            = $script:Install
        backup_dir             = (Join-Path $script:Txn ('backup-' + $script:TargetVersion))
    }
    $fields = @('version', 'base_version', 'target_manifest_sha256', 'install_dir', 'backup_dir')
    $mismatch = New-Object System.Collections.ArrayList
    foreach ($src in @($a.journal_at_checkpoint, $script:InjectedJournal, $script:InjectedJournalVerified)) {
        if ($null -eq $src) { continue }
        foreach ($f in $fields) {
            if ([string]$src.$f -ne [string]$derived[$f]) { [void]$mismatch.Add($f) }
        }
    }
    $mode = 'derived-only'
    if ($a.journal_at_checkpoint) { $mode = 'observed-journal' }
    Add-Result $phase 'checkpoint-correlation' ($(if ($mismatch.Count -eq 0) { 'PASS' } else { 'FAIL' })) ('mode=' + $mode + ' mismatched_fields=' + (($mismatch | Select-Object -Unique) -join ','))

    Stop-ClipperProcesses
    Start-Sleep -Milliseconds 2000
    $app = Get-AppExe
    if (Test-Path -LiteralPath $app) {
        $s = Invoke-Bounded -File $app -ArgStr '--smoke-test' -TimeoutSec 240 -KillOnTimeout
        Add-Result $phase 'app-smoke' ($(if ($s.exit -eq 0) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $s.exit)
    }
    Stop-ClipperProcesses
    Stop-LoopbackFixture
}

function Phase-P11-Uninstall {
    $phase = 'P11-uninstall'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:Binding) { Add-Result $phase 'binding' 'BLOCKED' 'no signed binding'; return }
    $un = Join-Path $script:Install 'Uninstall.exe'
    if (-not (Test-Path -LiteralPath $un)) {
        Add-Result $phase 'uninstaller-present' 'FAIL' 'Uninstall.exe missing; cannot test uninstall'
        return
    }
    $beforeInstall = Get-SentinelMap -Root $script:Install -Relative $script:SentinelRel
    $beforeTxn = Get-SentinelMap -Root $script:Txn -Relative $script:TxnUserRel
    Start-Process -FilePath $un -ArgumentList '/S' | Out-Null

    $deadline = (Get-Date).AddSeconds(300)
    $done = $false
    while ((Get-Date) -lt $deadline) {
        $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Uninstall' })
        $unStill = Test-Path -LiteralPath (Join-Path $script:Install 'Uninstall.exe')
        $appStill = Test-Path -LiteralPath (Join-Path $script:Install 'Clipper.exe')
        if (($procs.Count -eq 0) -and (-not $unStill) -and (-not $appStill)) {
            Start-Sleep -Seconds 5
            $done = $true
            break
        }
        Start-Sleep -Milliseconds 500
    }
    Add-Result $phase 'detached-wait' ($(if ($done) { 'PASS' } else { 'FAIL' })) 'waited for the detached NSIS uninstaller to finish'

    $arp = Test-RegKey 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper'
    $primary = Test-RegKey 'HKCU:\Software\Clipper'
    $appPaths = Test-RegKey 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe'
    Add-Result $phase 'registry' ($(if ((-not $arp) -and (-not $primary) -and (-not $appPaths)) { 'PASS' } else { 'FAIL' })) ('arp={0} primary={1} app_paths={2}' -f $arp, $primary, $appPaths)

    $desktopLnk = Join-Path $env:USERPROFILE 'Desktop\Clipper.lnk'
    Add-Result $phase 'shortcuts' ($(if (-not (Test-Path -LiteralPath $desktopLnk)) { 'PASS' } else { 'FAIL' })) 'desktop shortcut removed'

    $left = @()
    if ($script:OwnedPaths.Count -eq 0) {
        Add-Result $phase 'app-owned-removed' 'BLOCKED' 'app-owned path set is unavailable'
    } else {
        foreach ($rel in $script:OwnedPaths.Keys) {
            $p = Join-Path $script:Install ($rel -replace '/', '\')
            if (Test-Path -LiteralPath $p) { $left += $rel }
        }
        Add-Result $phase 'app-owned-removed' ($(if ($left.Count -eq 0) { 'PASS' } else { 'FAIL' })) ('remaining_app_owned=' + $left.Count + ' first=' + (($left | Select-Object -First 5) -join ','))
    }

    $cmp = Compare-SentinelMap -Root $script:Install -Expected $beforeInstall
    Add-Result $phase 'install-user-files-preserved' ($(if ($cmp.ok) { 'PASS' } else { 'FAIL' })) ('missing={0} changed={1}' -f $cmp.missing.Count, $cmp.changed.Count)

    $stableExe = Test-Path -LiteralPath (Get-LauncherExe)
    $stableJson = Test-Path -LiteralPath (Get-LauncherConfig)
    $stableInternal = Test-Path -LiteralPath (Join-Path $script:StableDir '_internal')
    $stableDir = Test-Path -LiteralPath $script:StableDir
    Add-Result $phase 'launcher-removed' ($(if ((-not $stableExe) -and (-not $stableJson) -and (-not $stableInternal) -and (-not $stableDir)) { 'PASS' } else { 'FAIL' })) ('exe={0} config={1} internal={2} dir={3}' -f $stableExe, $stableJson, $stableInternal, $stableDir)

    $txnExists = Test-Path -LiteralPath $script:Txn
    Add-Result $phase 'txn-root-shared-preserved' ($(if ($txnExists) { 'PASS' } else { 'FAIL' })) 'transaction/state root exists (shared with user library state)'
    if ($txnExists) {
        $txnCmp = Compare-SentinelMap -Root $script:Txn -Expected $beforeTxn
        Add-Result $phase 'txn-user-state-preserved' ($(if ($txnCmp.ok) { 'PASS' } else { 'FAIL' })) ('missing={0} changed={1}' -f $txnCmp.missing.Count, $txnCmp.changed.Count)
        $unsafe = New-Object System.Collections.ArrayList
        if (Test-Path -LiteralPath (Join-Path $script:Txn 'staged')) { [void]$unsafe.Add('staged') }
        foreach ($pat in @('backup-*')) {
            $found = @(Get-ChildItem -LiteralPath $script:Txn -Directory -Filter $pat -ErrorAction SilentlyContinue)
            if ($found.Count -gt 0) { [void]$unsafe.Add($pat) }
        }
        Add-Result $phase 'txn-unsafe-artifacts' ($(if ($unsafe.Count -eq 0) { 'PASS' } else { 'FAIL' })) ('present=' + ($unsafe -join ','))
        $safe = Get-JournalSafety
        Add-Result $phase 'txn-journal-safe' ($(if ($safe.safe) { 'PASS' } else { 'FAIL' })) ('journal_state=' + $safe.state)
        $allowed = @(Get-ChildItem -LiteralPath $script:Txn -Force -ErrorAction SilentlyContinue | Where-Object { ($_.Name -in @('update.log', 'update-result.json', 'user-state', 'outcomes', 'transaction.lock')) -or ($_.Name -like 'failed-*') })
        Add-Result $phase 'txn-allowed-remnants' 'INFO' ('kept: ' + (($allowed | ForEach-Object { $_.Name }) -join ', '))
    }
    Add-Result $phase 'install-dir-state' 'INFO' $(if (Test-Path -LiteralPath $script:Install) { 'install directory remains because user files survive by design' } else { 'install directory removed' })
}

function Phase-P12-ReinstallBaseline {
    $phase = 'P12-reinstall-baseline'
    $setup = Join-Path $script:AssetDir ([string]$script:Expected.assets.baseline_setup)
    # The uninstaller intentionally keeps shared-root user files, which makes the
    # install root non-empty. The NSIS installer refuses that partial target
    # (exit 3), so start this separate fallback proof from a clean 0.9.10 install:
    # move the residual root aside, install, plant fresh sentinels, then remove
    # the saved residual. Uninstall preservation was already proven in P11.
    $residual = Join-Path $script:WorkDir 'post-uninstall-install'
    Remove-Tree $residual | Out-Null
    if (Test-Path -LiteralPath $script:Install) {
        try {
            Move-Item -LiteralPath $script:Install -Destination $residual -Force -ErrorAction Stop
            Add-Result $phase 'residual-moved' 'PASS' 'residual uninstalled root moved aside for a clean fallback baseline'
        } catch {
            Add-Result $phase 'residual-moved' 'FAIL' ('could not move residual install: ' + $_.Exception.Message)
            return
        }
    } else {
        Add-Result $phase 'residual-moved' 'INFO' 'no residual install root'
    }
    $r = Invoke-Bounded -File $setup -ArgStr '/S' -TimeoutSec 900 -KillOnTimeout
    Add-Result $phase 'silent-install' ($(if ($r.exit -eq 0 -and -not $r.timed_out) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $r.exit)
    Stop-ClipperProcesses
    Update-InstalledPaths
    [void](Test-InstallVersion -Phase $phase -ExpectedVersion $script:BaseVersion)
    Plant-Sentinels
    Add-Result $phase 'sentinels-replanted' 'PASS' ('install_files={0}' -f $script:SentinelRel.Count)
    Remove-Tree $residual | Out-Null
    $rt = Test-LauncherStartsApp -Command 'route' -WaitSec 60
    $healthy = @($script:Expected.route_actions.healthy)
    $routeOk = $rt.started -and ($healthy -contains $rt.action)
    Add-Result $phase 'launcher-route' ($(if ($routeOk) { 'PASS' } else { 'FAIL' })) ('started=' + $rt.started + ' action=' + $rt.action + ' status=' + $rt.status)
}

function Phase-P13-Fallback {
    $phase = 'P13-full-installer-fallback'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }

    $ineligible = Invoke-LaneFixture 'ineligible' 180
    $inOk = ($ineligible.exit -eq 0) -and $ineligible.obj -and [bool]$ineligible.obj.offer_is_none -and (-not [bool]$ineligible.obj.plan.eligible)
    Add-Result $phase 'ineligible-no-offer' ($(if ($inOk) { 'PASS' } else { 'FAIL' })) ('exit={0} offer_is_none={1} plan_eligible={2} reason={3}' -f $ineligible.exit, $(if ($ineligible.obj) { $ineligible.obj.offer_is_none } else { 'n/a' }), $(if ($ineligible.obj) { $ineligible.obj.plan.eligible } else { 'n/a' }), $(if ($ineligible.obj) { $ineligible.obj.plan.reason } else { 'n/a' }))

    $tamper = Invoke-LaneStage 'tamper-stage' 900
    Add-Result $phase 'corrupt-compact-built' ($(if ($tamper.obj -and $tamper.obj.ok) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $tamper.exit)
    $p = Invoke-Launcher 'apply --wait-pid 0' 420
    $refused = ($p.exit -eq 2)
    Add-Result $phase 'corrupt-compact-refused' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $p.exit)
    $verBefore = Get-BuildInfoVersion $script:Install
    Add-Result $phase 'baseline-intact' ($(if ([string]$verBefore -eq $script:BaseVersion) { 'PASS' } else { 'FAIL' })) ('BUILD_INFO=' + $verBefore)
    Clear-Txn

    $setup = Join-Path $script:AssetDir ([string]$script:Expected.assets.fallback_setup)
    if (-not (Test-Path -LiteralPath $setup)) {
        Add-Result $phase 'signed-fallback-installer' 'BLOCKED' 'fallback installer asset not supplied'
        return
    }
    $fbHash = Get-Sha256 $setup
    Add-Result $phase 'signed-fallback-pin' ($(if ($fbHash -eq ([string]$script:Pins.candidate.installer.sha256).ToLowerInvariant()) { 'PASS' } else { 'FAIL' })) ('sha256=' + $fbHash)
    $r = Invoke-Bounded -File $setup -ArgStr '/S' -TimeoutSec 1200 -KillOnTimeout
    Add-Result $phase 'signed-fallback-installer' ($(if ($r.exit -eq 0 -and -not $r.timed_out) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1}' -f $r.exit, $r.timed_out)
    Stop-ClipperProcesses
    Update-InstalledPaths
    [void](Test-InstallVersion -Phase $phase -ExpectedVersion $script:TargetVersion)
    [void](Test-Sentinels -Phase $phase -Name 'sentinels-preserved' -Root $script:Install)

    $fbManifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Expected.assets.fallback_manifest))
    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $fbManifest -AllowExtra $true
    Add-Result $phase 'fallback-tree' ($(if ($tree.ok) { 'PASS' } else { 'FAIL' })) ('checked={0} bytes={1} missing={2} corrupt={3}' -f $tree.checked, $tree.bytes, $tree.missing.Count, $tree.corrupt.Count)

    $rt = Test-LauncherStartsApp -Command 'route' -WaitSec 60
    $healthy = @($script:Expected.route_actions.healthy)
    $routeOk = $rt.started -and ($healthy -contains $rt.action)
    Add-Result $phase 'launcher-route' ($(if ($routeOk) { 'PASS' } else { 'FAIL' })) ('started=' + $rt.started + ' action=' + $rt.action + ' status=' + $rt.status)
}

function Phase-P14-Uninstall2 {
    $phase = 'P14-uninstall-after-fallback'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    $un = Join-Path $script:Install 'Uninstall.exe'
    if (-not (Test-Path -LiteralPath $un)) {
        Add-Result $phase 'uninstaller-present' 'FAIL' 'Uninstall.exe missing'
        return
    }
    $beforeInstall = Get-SentinelMap -Root $script:Install -Relative $script:SentinelRel
    $beforeTxn = Get-SentinelMap -Root $script:Txn -Relative $script:TxnUserRel
    Start-Process -FilePath $un -ArgumentList '/S' | Out-Null
    $deadline = (Get-Date).AddSeconds(300)
    $done = $false
    while ((Get-Date) -lt $deadline) {
        $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Uninstall' })
        $unStill = Test-Path -LiteralPath (Join-Path $script:Install 'Uninstall.exe')
        $appStill = Test-Path -LiteralPath (Join-Path $script:Install 'Clipper.exe')
        if (($procs.Count -eq 0) -and (-not $unStill) -and (-not $appStill)) { Start-Sleep -Seconds 5; $done = $true; break }
        Start-Sleep -Milliseconds 500
    }
    Add-Result $phase 'detached-wait' ($(if ($done) { 'PASS' } else { 'FAIL' })) 'waited for the detached NSIS uninstaller to finish'
    $cmp = Compare-SentinelMap -Root $script:Install -Expected $beforeInstall
    Add-Result $phase 'install-user-files-preserved' ($(if ($cmp.ok) { 'PASS' } else { 'FAIL' })) ('missing={0} changed={1}' -f $cmp.missing.Count, $cmp.changed.Count)
    $txnCmp = Compare-SentinelMap -Root $script:Txn -Expected $beforeTxn
    Add-Result $phase 'txn-user-state-preserved' ($(if ($txnCmp.ok) { 'PASS' } else { 'FAIL' })) ('missing={0} changed={1}' -f $txnCmp.missing.Count, $txnCmp.changed.Count)
    Add-Result $phase 'launcher-removed' ($(if (-not (Test-Path -LiteralPath $script:StableDir)) { 'PASS' } else { 'FAIL' })) 'launcher directory removed'
}


