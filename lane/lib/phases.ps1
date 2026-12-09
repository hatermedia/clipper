# phases.ps1 - acceptance phases (schema 2).
#
# Changes from schema 1:
# * paths come from the provisioned launcher config (product intended roots),
#   not from harness guesses;
# * the signed base manifest filename and envelope filename are resolved from
#   the signed checksums plus the envelope digests, not from a version guess;
# * no timing-based kill: checkpoints are proven with an exact filesystem +
#   journal state and one real apply, correlated on the journal identity fields;
# * tamper / extra-file / downgrade cases are expected fail-closed results;
# * uninstall asserts app-owned removal and shared transaction-root user state,
#   never whole-root deletion.

function Set-HarnessPaths {
    $script:AssetDir = Join-Path $script:InDir 'assets'
    $script:WorkDir  = Join-Path $script:DetailDir 'work'
    $script:Fixture  = Join-Path $script:WorkDir 'fixture'
    New-Item -ItemType Directory -Force -Path $script:WorkDir | Out-Null

    $script:Install = Join-Path $env:LOCALAPPDATA 'Programs\Clipper'
    $script:StableDir = Join-Path $env:LOCALAPPDATA ('Programs\' + [string]$script:Expected.launcher_subdir)
    $script:Txn = Join-Path $env:LOCALAPPDATA 'Clipper'

    $script:BaseVersion = [string]$script:Expected.candidate_version
    $script:TargetVersion = [string]$script:Expected.successor_version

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

function Expand-Fixture {
    param([string]$Zip, [string]$Dest)
    if (-not (Test-Path -LiteralPath $Zip)) { throw ('fixture zip missing: ' + $Zip) }
    Remove-Tree $Dest | Out-Null
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($Zip, $Dest)
}

function Get-LauncherExe { return (Join-Path $script:StableDir 'ClipperLauncher.exe') }
function Get-LauncherConfig { return (Join-Path $script:StableDir 'launcher.json') }
function Get-AppExe { return (Join-Path $script:Install 'Clipper.exe') }

function Invoke-Launcher {
    param([string]$Rest, [int]$TimeoutSec = 300)
    $exe = Get-LauncherExe
    $cfg = Get-LauncherConfig
    $arg = '--config "{0}" --json {1}' -f $cfg, $Rest
    return Invoke-Bounded -File $exe -ArgStr $arg -TimeoutSec $TimeoutSec
}

function Convert-OutputJson {
    param([string]$Text)
    if (-not $Text) { return $null }
    $t = $Text.Trim()
    if (-not $t) { return $null }
    try { return ($t | ConvertFrom-Json) } catch { }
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
        return [pscustomobject]@{ started = $false; error = $_.Exception.Message }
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
    return [pscustomobject]@{
        started = $seen
        action  = $action
        status  = $status
        error   = ''
    }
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
    # Remove only app-owned update artifacts. The transaction/state root is
    # shared with the user library, so user files must never be cleared here.
    foreach ($n in @('activation.json', 'update-result.json')) {
        Remove-Item -LiteralPath (Join-Path $script:Txn $n) -Force -ErrorAction SilentlyContinue
    }
    foreach ($pat in @('ClipperManifest-*.json', 'SHA256SUMS-*.txt', 'SHA256SUMS-*.txt.sig', 'ClipperPayload-*.json', 'backup-*', 'failed-*', 'updates')) {
        foreach ($item in @(Get-ChildItem -LiteralPath $script:Txn -Filter $pat -Force -ErrorAction SilentlyContinue)) {
            try { Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction Stop } catch { }
        }
    }
}

function Get-SumsMap {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path -LiteralPath $Path)) { throw ('checksums missing: ' + $Path) }
    foreach ($line in @(Get-Content -LiteralPath $Path)) {
        $t = $line.Trim()
        if (-not $t) { continue }
        if ($t -match '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
            $name = $matches[2].Trim()
            $map[$name] = $matches[1].ToLowerInvariant()
        } else {
            throw ('malformed checksums line: ' + $t)
        }
    }
    return $map
}

function Resolve-CompactBinding {
    param(
        [string]$EnvelopePath,
        [string]$BaseManifestPath,
        [string]$TargetSumsPath
    )
    $problems = New-Object System.Collections.ArrayList
    $env = Get-Envelope $EnvelopePath
    $baseManifest = Get-ManifestFile $BaseManifestPath
    $sums = Get-SumsMap $TargetSumsPath

    $baseFileDigest = Get-Sha256 $BaseManifestPath
    $baseDigest = [string]$env.base_manifest_sha256
    if (-not $baseDigest) { [void]$problems.Add('envelope has no base_manifest_sha256') }
    if ($baseFileDigest -ne $baseDigest) {
        [void]$problems.Add('base-manifest.json raw digest does not equal envelope.base_manifest_sha256')
    }

    $payloadDigest = Get-Sha256 $EnvelopePath
    $envName = $null
    foreach ($name in $sums.Keys) {
        if ($sums[$name] -eq $payloadDigest -and $name.ToLowerInvariant() -like 'clipperpayload-*.json') { $envName = $name; break }
    }
    if (-not $envName) {
        [void]$problems.Add('signed target checksums do not list the envelope digest under a ClipperPayload-*.json name')
    }

    $baseName = $null
    foreach ($name in $sums.Keys) {
        if ($sums[$name] -eq $baseDigest -and $name.ToLowerInvariant() -like 'clippermanifest-*.json') { $baseName = $name; break }
    }
    if (-not $baseName) {
        [void]$problems.Add('signed target checksums do not list the base manifest digest under a ClipperManifest-*.json name')
    }

    $envNameVersion = $null
    if ($envName -and $envName -match '^ClipperPayload-(.+)\.json$') { $envNameVersion = $matches[1] }
    $baseNameVersion = $null
    if ($baseName -and $baseName -match '^ClipperManifest-(.+)\.json$') { $baseNameVersion = $matches[1] }

    $targetManifest = Get-EmbeddedTargetManifest $env
    if ([string]$env.target_version -ne [string]$targetManifest.version) {
        [void]$problems.Add('envelope.target_version does not equal the embedded target manifest version')
    }
    if ([string]$env.base_version -ne [string]$baseManifest.version) {
        [void]$problems.Add('envelope.base_version does not equal the base manifest version')
    }
    if ($script:Expected.binding.require_name_version_match) {
        if ($envNameVersion -ne [string]$env.target_version) {
            [void]$problems.Add('envelope filename version does not equal envelope.target_version')
        }
        if ($baseNameVersion -ne [string]$env.base_version) {
            [void]$problems.Add('base manifest filename version does not equal envelope.base_version')
        }
    }

    return [pscustomobject]@{
        problems              = @($problems)
        envelope_name         = $envName
        base_name             = $baseName
        target_version        = [string]$env.target_version
        base_version          = [string]$env.base_version
        base_manifest_sha256  = $baseDigest
        target_manifest_sha256 = [string]$env.target_manifest_sha256
        envelope              = $env
        target_manifest       = $targetManifest
        base_manifest         = $baseManifest
    }
}

function Initialize-Txn {
    param([string]$Set = 'target', [switch]$FreshStaged)
    if (-not (Test-Path -LiteralPath $script:Txn)) {
        New-Item -ItemType Directory -Force -Path $script:Txn | Out-Null
    }
    Clear-Txn

    $setRoot = Join-Path $script:Fixture $Set
    $envSrc = Join-Path $setRoot 'payload.json'
    $targetSumsSrc = Join-Path $setRoot 'SHA256SUMS.txt'
    $targetSigSrc = Join-Path $setRoot 'SHA256SUMS.txt.sig'
    $stagedSrc = Join-Path $setRoot 'staged'

    $baseSrc = Join-Path $script:Fixture 'base-manifest.json'
    $baseSumsSrc = Join-Path $script:Fixture 'base\SHA256SUMS.txt'
    $baseSigSrc = Join-Path $script:Fixture 'base\SHA256SUMS.txt.sig'

    foreach ($p in @($envSrc, $targetSumsSrc, $targetSigSrc, $baseSrc, $baseSumsSrc, $baseSigSrc)) {
        if (-not (Test-Path -LiteralPath $p)) { throw ('fixture file missing: ' + $p) }
    }

    $binding = Resolve-CompactBinding -EnvelopePath $envSrc -BaseManifestPath $baseSrc -TargetSumsPath $targetSumsSrc
    if ($binding.problems.Count -gt 0) {
        throw ('signed binding failed: ' + ($binding.problems -join '; '))
    }

    if ($Set -eq 'target') {
        $script:Binding = $binding
        $script:TargetVersion = $binding.target_version
        $script:BaseVersion = $binding.base_version
    }

    Copy-Item -LiteralPath $envSrc -Destination (Join-Path $script:Txn $binding.envelope_name) -Force
    Copy-Item -LiteralPath $baseSrc -Destination (Join-Path $script:Txn $binding.base_name) -Force
    Copy-Item -LiteralPath $targetSumsSrc -Destination (Join-Path $script:Txn ('SHA256SUMS-' + $binding.target_version + '.txt')) -Force
    Copy-Item -LiteralPath $targetSigSrc -Destination (Join-Path $script:Txn ('SHA256SUMS-' + $binding.target_version + '.txt.sig')) -Force
    Copy-Item -LiteralPath $baseSumsSrc -Destination (Join-Path $script:Txn ('SHA256SUMS-' + $binding.base_version + '.txt')) -Force
    Copy-Item -LiteralPath $baseSigSrc -Destination (Join-Path $script:Txn ('SHA256SUMS-' + $binding.base_version + '.txt.sig')) -Force

    $stagedDst = Join-Path $script:Txn 'staged'
    if ($FreshStaged -or -not (Test-Path -LiteralPath $stagedDst)) {
        Remove-Tree $stagedDst | Out-Null
        Copy-Tree $stagedSrc $stagedDst
    }
    return $binding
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

# --------------------------------------------------------------------------- #
# Phases
# --------------------------------------------------------------------------- #
function Phase-P0-Assets {
    $phase = 'P0-assets'
    $req = @{}
    foreach ($p in $script:Expected.assets.PSObject.Properties) {
        if ($p.Name -eq 'downgrade_zip') { continue }
        $req[$p.Name] = [string]$p.Value
    }
    $res = Test-AssetsBundle -Dir $script:AssetDir -Required $req
    if (-not $res.ok) {
        $detail = 'missing=' + ($res.missing -join ',') + ' bad=' + ($res.bad -join ',') + ' sums_ok=' + $res.sums_ok
        Add-Result $phase 'bundle' 'FAIL' $detail
        return $false
    }
    Add-Result $phase 'bundle' 'PASS' ('all required assets present and hashed; sums_count={0}' -f $res.sums_count)
    $script:AssetHashes = $res.hashes

    $zip = Join-Path $script:AssetDir ([string]$script:Expected.assets.fixture_zip)
    try {
        Expand-Fixture -Zip $zip -Dest $script:Fixture
        $reqFx = @('base-manifest.json', 'base\SHA256SUMS.txt', 'base\SHA256SUMS.txt.sig', 'target\payload.json', 'target\SHA256SUMS.txt', 'target\SHA256SUMS.txt.sig', 'target\staged')
        $missFx = @()
        foreach ($r in $reqFx) { if (-not (Test-Path -LiteralPath (Join-Path $script:Fixture $r))) { $missFx += $r } }
        if ($missFx.Count -gt 0) {
            Add-Result $phase 'fixture-layout' 'FAIL' ('missing in zip: ' + ($missFx -join ','))
            return $false
        }
        Add-Result $phase 'fixture-layout' 'PASS' 'fixture extracted into the writable output mount'
    } catch {
        Add-Result $phase 'fixture-layout' 'FAIL' ('extract failed: ' + $_.Exception.Message)
        return $false
    }
    return $true
}

function Phase-P1-BaselineInstall {
    $phase = 'P1-baseline-install'
    $setup = Join-Path $script:AssetDir ([string]$script:Expected.assets.baseline_setup)
    if ((Test-Path -LiteralPath $script:Install) -or (Test-RegKey 'HKCU:\Software\Clipper')) {
        Add-Result $phase 'clean-baseline' 'FAIL' 'a Clipper install or registry key already exists before the baseline install'
        return
    }
    $r = Invoke-Bounded -File $setup -ArgStr '/S' -TimeoutSec 600
    Add-Result $phase 'silent-install' ($(if ($r.exit -eq 0 -and -not $r.timed_out) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1}' -f $r.exit, $r.timed_out)
    Update-InstalledPaths
    $ver = Get-BuildInfoVersion $script:Install
    $reg = Get-RegValue 'HKCU:\Software\Clipper' 'Version'
    $arp = Get-RegValue 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper' 'DisplayVersion'
    $ok = ([string]$ver -eq [string]$script:Expected.baseline_version) -and ([string]$reg -eq [string]$script:Expected.baseline_version) -and ([string]$arp -eq [string]$script:Expected.baseline_version)
    Add-Result $phase 'version' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('BUILD_INFO={0} primary={1} arp={2}' -f $ver, $reg, $arp)
    $app = Get-AppExe
    if (Test-Path -LiteralPath $app) {
        $s = Invoke-Bounded -File $app -ArgStr '--smoke-test' -TimeoutSec 180
        Add-Result $phase 'smoke-test' ($(if ($s.exit -eq 0) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1}' -f $s.exit, $s.timed_out)
    } else {
        Add-Result $phase 'smoke-test' 'FAIL' ('app exe missing at ' + $app)
    }
}

function Phase-P2-CandidateInstall {
    $phase = 'P2-candidate-install'
    $setup = Join-Path $script:AssetDir ([string]$script:Expected.assets.candidate_setup)
    $r = Invoke-Bounded -File $setup -ArgStr '/S' -TimeoutSec 600
    Add-Result $phase 'silent-upgrade' ($(if ($r.exit -eq 0 -and -not $r.timed_out) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1}' -f $r.exit, $r.timed_out)
    Update-InstalledPaths

    $ver = Get-BuildInfoVersion $script:Install
    $reg = Get-RegValue 'HKCU:\Software\Clipper' 'Version'
    $arp = Get-RegValue 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper' 'DisplayVersion'
    $ok = ([string]$ver -eq [string]$script:Expected.candidate_version) -and ([string]$reg -eq [string]$script:Expected.candidate_version) -and ([string]$arp -eq [string]$script:Expected.candidate_version)
    Add-Result $phase 'version' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('BUILD_INFO={0} primary={1} arp={2}' -f $ver, $reg, $arp)

    $cfg = Get-LauncherConfigObject
    $hasPaths = ($cfg -ne $null) -and $cfg.install_dir -and $cfg.transaction_root
    Add-Result $phase 'config-paths' ($(if ($hasPaths) { 'PASS' } else { 'FAIL' })) ('install=' + $(if ($cfg) { $cfg.install_dir } else { 'n/a' }) + ' txn=' + $(if ($cfg) { $cfg.transaction_root } else { 'n/a' }))
    if ($hasPaths) {
        $script:Install = [string]$cfg.install_dir
        $script:Txn = [string]$cfg.transaction_root
        $script:PathsFromConfig = $true
        $regInstall = Get-RegValue 'HKCU:\Software\Clipper' 'InstallDir'
        Add-Result $phase 'root-binding' ($(if ($regInstall -and ($regInstall -eq $script:Install)) { 'PASS' } else { 'FAIL' })) ('config install_dir=' + $script:Install + ' registry=' + $regInstall)

        $local = [string]$env:LOCALAPPDATA
        $safe = (Test-PathUnder $script:Install $local) -and
                (Test-PathUnder $script:Txn $local) -and
                (Test-PathUnder $script:StableDir $local) -and
                (Test-PathUnder $script:WorkDir $script:DetailDir) -and
                (Test-PathUnder $script:Fixture $script:DetailDir) -and
                (-not (Test-PathUnder $script:Install $script:Txn)) -and
                (-not (Test-PathUnder $script:Txn $script:Install))
        $script:RootsSafe = $safe
        Add-Result $phase 'root-containment' ($(if ($safe) { 'PASS' } else { 'FAIL' })) ('install=' + $script:Install + ' txn=' + $script:Txn + ' work=' + $script:WorkDir + ' safe=' + $safe)
    } else {
        $script:RootsSafe = $false
    }

    $internal = Join-Path $script:StableDir '_internal'
    $dlls = 0
    if (Test-Path -LiteralPath $internal) { $dlls = @(Get-ChildItem -LiteralPath $internal -File -ErrorAction SilentlyContinue).Count }
    $script:LauncherReady = (Test-Path -LiteralPath $internal) -and ($dlls -gt 0)
    Add-Result $phase 'launcher-runtime' ($(if ($script:LauncherReady) { 'PASS' } else { 'FAIL' })) ('_internal present=' + (Test-Path -LiteralPath $internal) + ' files=' + $dlls)

    $enabled = $false
    if ($cfg -and ($null -ne $cfg.recovery_enabled)) { $enabled = [bool]$cfg.recovery_enabled }
    Add-Result $phase 'recovery-provisioned' ($(if ($enabled) { 'PASS' } else { 'FAIL' })) ('recovery_enabled=' + $enabled + ' (candidate must be built with -EnableRecovery and a trust anchor)')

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

    $lexe = Get-LauncherExe
    $ljson = Get-LauncherConfig
    Add-Result $phase 'launcher-files' ($(if ((Test-Path -LiteralPath $lexe) -and (Test-Path -LiteralPath $ljson)) { 'PASS' } else { 'FAIL' })) ('exe=' + (Test-Path -LiteralPath $lexe) + ' config=' + (Test-Path -LiteralPath $ljson))

    if ($script:LauncherReady) {
        $l = Test-LauncherStartsApp -Command 'launch' -WaitSec 40
        Add-Result $phase 'launcher-launch' ($(if ($l.started) { 'PASS' } else { 'FAIL' })) ('started=' + $l.started + ' ' + $l.error)
        $rt = Test-LauncherStartsApp -Command 'route' -WaitSec 40
        $healthy = @($script:Expected.route_actions.healthy)
        $routeOk = $rt.started -and ($healthy -contains $rt.action)
        Add-Result $phase 'launcher-route' ($(if ($routeOk) { 'PASS' } else { 'FAIL' })) ('started=' + $rt.started + ' action=' + $rt.action + ' status=' + $rt.status)
    } else {
        Add-Result $phase 'launcher-launch' 'BLOCKED' 'launcher bundle incomplete'
        Add-Result $phase 'launcher-route' 'BLOCKED' 'launcher bundle incomplete'
    }
}

function Phase-P3-PlantState {
    $phase = 'P3-plant-state'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'install/transaction roots are not contained in the sandbox profile'; return }
    $enc = New-Object System.Text.UTF8Encoding($false)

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
        $rel = [string]$r
        [void]$txnRel.Add($rel)
        $dest = Join-Path $script:Txn ($rel -replace '/', '\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        if ($rel.ToLowerInvariant().EndsWith('.json')) {
            [IO.File]::WriteAllText($dest, ('{"probe":"local-user-state"}' + "`n"), $enc)
        } else {
            [IO.File]::WriteAllBytes($dest, [byte[]](1..64))
        }
    }
    $script:TxnUserRel = @($txnRel)
    $script:TxnSentinels = Get-SentinelMap -Root $script:Txn -Relative $script:TxnUserRel

    $missInstall = @($script:Sentinels.Keys | Where-Object { -not $script:Sentinels[$_] }).Count
    $missTxn = @($script:TxnSentinels.Keys | Where-Object { -not $script:TxnSentinels[$_] }).Count
    Add-Result $phase 'planted' ($(if (($missInstall -eq 0) -and ($missTxn -eq 0)) { 'PASS' } else { 'FAIL' })) ('install_files={0} txn_files={1}' -f $script:SentinelRel.Count, $script:TxnUserRel.Count)
}

function Test-Sentinels {
    param([string]$Phase, [string]$Name, [string]$Root)
    $cmp = Compare-SentinelMap -Root $Root -Expected $script:Sentinels
    Add-Result $Phase $Name ($(if ($cmp.ok) { 'PASS' } else { 'FAIL' })) ('missing={0} changed={1}' -f $cmp.missing.Count, $cmp.changed.Count)
    return $cmp.ok
}

function Phase-P4-BindingAndPreflight {
    $phase = 'P4-binding-preflight'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return $false }
    if (-not $script:LauncherReady) { Add-Result $phase 'preflight' 'BLOCKED' 'launcher bundle incomplete'; return $false }
    if (-not $script:PathsFromConfig) { Add-Result $phase 'preflight' 'BLOCKED' 'launcher config did not provide install/transaction roots'; return $false }
    try {
        $b = Initialize-Txn -Set 'target' -FreshStaged
    } catch {
        Add-Result $phase 'transaction-binding' 'FAIL' ('binding failed: ' + $_.Exception.Message)
        return $false
    }
    Add-Result $phase 'transaction-binding' 'PASS' ('base=' + $b.base_name + ' envelope=' + $b.envelope_name + ' base_version=' + $b.base_version + ' target_version=' + $b.target_version)

    $script:OwnedPaths = Get-AppOwnedPaths
    Add-Result $phase 'ownership' 'PASS' ('app_owned_paths={0} install_owned={1}' -f $script:OwnedPaths.Count, (Test-Path -LiteralPath (Join-Path $script:Install '_internal\clipper\__init__.py')))

    $installVol = ''
    $txnVol = ''
    try { $installVol = Split-Path -Qualifier $script:Install } catch { }
    try { $txnVol = Split-Path -Qualifier $script:Txn } catch { }
    Add-Result $phase 'volume-binding' ($(if ($installVol -and ($installVol -eq $txnVol)) { 'PASS' } else { 'FAIL' })) ('install_volume=' + $installVol + ' transaction_volume=' + $txnVol + ' (compact activation requires one volume)')

    $tree = Test-TreeAgainstManifest -Root (Join-Path $script:Txn 'staged') -Manifest $b.target_manifest -AllowExtra $false
    Add-Result $phase 'staged-tree' ($(if ($tree.ok) { 'PASS' } else { 'FAIL' })) ('checked={0} bytes={1} seconds={2} missing={3} corrupt={4} extra={5}' -f $tree.checked, $tree.bytes, $tree.seconds, $tree.missing.Count, $tree.corrupt.Count, $tree.extra.Count)

    $baseTree = Test-TreeAgainstManifest -Root $script:Install -Manifest $b.base_manifest -AllowExtra $true
    Add-Result $phase 'installed-base-tree' ($(if ($baseTree.ok) { 'PASS' } else { 'FAIL' })) ('checked={0} bytes={1} seconds={2} missing={3} corrupt={4}' -f $baseTree.checked, $baseTree.bytes, $baseTree.seconds, $baseTree.missing.Count, $baseTree.corrupt.Count)

    $p = Invoke-Launcher 'apply --wait-pid 0 --plan-only' 420
    $obj = Convert-OutputJson $p.stdout
    $ok = ($p.exit -eq 0) -and ($obj -ne $null) -and (-not [bool]$obj.applied)
    Add-Result $phase 'runner-plan-only' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('exit={0} applied={1} state={2} err={3}' -f $p.exit, $(if ($obj) { $obj.applied } else { 'n/a' }), $(if ($obj) { $obj.state } else { 'n/a' }), ($p.stderr -replace "`r?`n", ' '))
    return $ok
}

function Phase-P5-CP1-Injected {
    $phase = 'P5-cp1-injected'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LauncherReady) { Add-Result $phase 'checkpoint' 'BLOCKED' 'launcher bundle incomplete'; return }
    Initialize-Txn -Set 'target' | Out-Null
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
    Test-Sentinels -Phase $phase -Name 'sentinels-preserved' -Root $script:Install | Out-Null

    $safe = Get-JournalSafety
    Add-Result $phase 'journal-reconciled' ($(if ($safe.safe) { 'PASS' } else { 'FAIL' })) ('journal_state=' + $safe.state)
    if (-not (Test-Path -LiteralPath $script:Install)) {
        $restored = Restore-InstallFromBackup
        Add-Result $phase 'harness-restore' ($(if ($restored) { 'PASS' } else { 'FAIL' })) 'recovery did not leave a live install; restored the backup for the next phase'
    }
    Remove-Item -LiteralPath (Join-Path $script:Txn 'activation.json') -Force -ErrorAction SilentlyContinue
    Remove-Tree $backup | Out-Null
}

function Phase-P6-CP2-Injected {
    $phase = 'P6-cp2-injected'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LauncherReady) { Add-Result $phase 'checkpoint' 'BLOCKED' 'launcher bundle incomplete'; return }
    Initialize-Txn -Set 'target' | Out-Null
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

function Phase-P8-CorruptBase {
    $phase = 'P8-corrupt-base'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LauncherReady) { Add-Result $phase 'fail-closed' 'BLOCKED' 'launcher bundle incomplete'; return }
    Initialize-Txn -Set 'target' | Out-Null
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

    $p = Invoke-Launcher 'apply --wait-pid 0' 420
    $text = ([string]$p.stdout + ' ' + [string]$p.stderr)
    $refused = ($p.exit -eq 2)
    Add-Result $phase 'fail-closed' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0} refused={1} reason={2}' -f $p.exit, $refused, ($text -replace "`r?`n", ' '))
    Add-Result $phase 'install-intact' ($(if (Test-Path -LiteralPath $script:Install) { 'PASS' } else { 'FAIL' })) 'install directory still present; no swap happened'

    $verNow = Get-BuildInfoVersion $script:Install
    if ([string]$verNow -ne $script:BaseVersion) {
        Add-Result $phase 'unexpected-activation' 'FAIL' ('install version changed to ' + $verNow + '; the base gate did not refuse')
        return
    }
    Copy-Item -LiteralPath $keep -Destination $target -Force
    $p2 = Invoke-Launcher 'apply --wait-pid 0 --plan-only' 420
    Add-Result $phase 'restored-plan' ($(if ($p2.exit -eq 0) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $p2.exit)
}

function Phase-P9-CorruptPayload {
    $phase = 'P9-corrupt-payload'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LauncherReady) { Add-Result $phase 'fail-closed' 'BLOCKED' 'launcher bundle incomplete'; return }
    Initialize-Txn -Set 'target' | Out-Null
    $target = Join-Path $script:Txn 'staged\BUILD_INFO.txt'
    if (-not (Test-Path -LiteralPath $target)) {
        Add-Result $phase 'tamper' 'BLOCKED' 'staged BUILD_INFO.txt missing'
        return
    }
    $enc = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::AppendAllText($target, "corrupt" + "`n", $enc)
    $p = Invoke-Launcher 'apply --wait-pid 0 --plan-only' 420
    $refused = ($p.exit -eq 2)
    Add-Result $phase 'fail-closed' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0} refused={1}' -f $p.exit, $refused)
    Add-Result $phase 'install-intact' ($(if (Test-Path -LiteralPath $script:Install) { 'PASS' } else { 'FAIL' })) 'install directory still present; no swap happened'
    Initialize-Txn -Set 'target' -FreshStaged | Out-Null
}

function Phase-P10-ExtraStagedFile {
    $phase = 'P10-extra-staged-file'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LauncherReady) { Add-Result $phase 'fail-closed' 'BLOCKED' 'launcher bundle incomplete'; return }
    Initialize-Txn -Set 'target' | Out-Null
    $extra = Join-Path $script:Txn 'staged\UNEXPECTED_HARNESS_FILE.txt'
    $enc = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($extra, 'not in the signed manifest' + "`n", $enc)
    $p = Invoke-Launcher 'apply --wait-pid 0' 420
    $refused = ($p.exit -eq 2)
    Add-Result $phase 'fail-closed' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0} refused={1}' -f $p.exit, $refused)
    Add-Result $phase 'install-intact' ($(if (Test-Path -LiteralPath $script:Install) { 'PASS' } else { 'FAIL' })) 'install directory still present; no swap happened'
    Initialize-Txn -Set 'target' -FreshStaged | Out-Null
}

function Phase-P11-Downgrade {
    $phase = 'P11-downgrade'
    if (-not $script:RootsSafe) { Add-Result $phase 'fixture' 'BLOCKED' 'root containment not proven'; return }
    $zip = Join-Path $script:AssetDir ([string]$script:Expected.assets.downgrade_zip)
    if (-not (Test-Path -LiteralPath $zip)) {
        Add-Result $phase 'fixture' 'SKIP' 'optional downgrade fixture not supplied'
        return
    }
    if (-not $script:LauncherReady) { Add-Result $phase 'fail-closed' 'BLOCKED' 'launcher bundle incomplete'; return }
    try {
        Expand-Fixture -Zip $zip -Dest (Join-Path $script:Fixture 'downgrade')
        Initialize-Txn -Set 'downgrade' -FreshStaged | Out-Null
    } catch {
        Add-Result $phase 'fixture' 'BLOCKED' ('downgrade fixture unusable: ' + $_.Exception.Message)
        return
    }
    $p = Invoke-Launcher 'apply --wait-pid 0' 600
    $refused = ($p.exit -eq 2)
    Add-Result $phase 'fail-closed' ($(if ($refused) { 'PASS' } else { 'FAIL' })) ('exit={0} refused={1}' -f $p.exit, $refused)
    if (-not $refused) {
        Add-Result $phase 'downgrade-applied' 'FAIL' 'an older signed target was accepted; this is an unsafe downgrade'
    }
    Initialize-Txn -Set 'target' -FreshStaged | Out-Null
}

function Phase-P7-RealApply {
    $phase = 'P7-real-apply'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    if (-not $script:LauncherReady) { Add-Result $phase 'apply' 'BLOCKED' 'launcher bundle incomplete'; return }
    Initialize-Txn -Set 'target' | Out-Null
    $exe = Get-LauncherExe
    $cfg = Get-LauncherConfig
    $tag = 'real-' + [guid]::NewGuid().ToString('N').Substring(0, 6)
    $o = Join-Path $script:LogDir ('apply-' + $tag + '.out.txt')
    $e = Join-Path $script:LogDir ('apply-' + $tag + '.err.txt')
    $arg = '--config "{0}" --json apply --wait-pid 0 --relaunch' -f $cfg
    $p = Start-Process -FilePath $exe -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e

    $states = New-Object System.Collections.ArrayList
    $journalAtCheckpoint = $null
    $deadline = (Get-Date).AddSeconds(900)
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
    [void]$p.WaitForExit(120000)
    $stdout = ''
    if (Test-Path -LiteralPath $o) { try { $stdout = Get-Content -LiteralPath $o -Raw } catch { } }
    $obj = Convert-OutputJson $stdout
    $exitCode = $null
    if ($p.HasExited) { $exitCode = $p.ExitCode }
    $applyOk = ($exitCode -eq 0) -and ($obj -ne $null) -and ([bool]$obj.applied)
    Add-Result $phase 'apply' ($(if ($applyOk) { 'PASS' } else { 'FAIL' })) ('exit={0} applied={1} state={2} relaunched={3}' -f $exitCode, $(if ($obj) { $obj.applied } else { 'n/a' }), $(if ($obj) { $obj.state } else { 'n/a' }), $(if ($obj) { $obj.relaunched } else { 'n/a' }))
    Add-Result $phase 'relaunch' ($(if ($obj -and [bool]$obj.relaunched) { 'PASS' } else { 'FAIL' })) ('relaunched=' + $(if ($obj) { $obj.relaunched } else { 'n/a' }))
    Add-Result $phase 'observed-states' 'INFO' ('journal states observed: ' + ($states -join ' -> '))

    $ver = Get-BuildInfoVersion $script:Install
    Add-Result $phase 'version' ($(if ([string]$ver -eq $script:TargetVersion) { 'PASS' } else { 'FAIL' })) ('BUILD_INFO=' + $ver)
    Add-Result $phase 'successor-marker' ($(if (Test-Path -LiteralPath (Join-Path $script:Install '_internal\clipper\LOCAL_TEST_SUCCESSOR.txt')) { 'PASS' } else { 'FAIL' })) 'target-only marker file is present under the app bundle'
    Test-Sentinels -Phase $phase -Name 'sentinels-preserved' -Root $script:Install | Out-Null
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
    foreach ($src in @($journalAtCheckpoint, $script:InjectedJournal, $script:InjectedJournalVerified)) {
        if ($null -eq $src) { continue }
        foreach ($f in $fields) {
            if ([string]$src.$f -ne [string]$derived[$f]) { [void]$mismatch.Add($f) }
        }
    }
    $mode = 'derived-only'
    if ($journalAtCheckpoint) { $mode = 'observed-journal' }
    Add-Result $phase 'checkpoint-correlation' ($(if ($mismatch.Count -eq 0) { 'PASS' } else { 'FAIL' })) ('mode=' + $mode + ' mismatched_fields=' + (($mismatch | Select-Object -Unique) -join ','))

    Stop-ClipperProcesses
    Start-Sleep -Milliseconds 2000
    $app = Get-AppExe
    if (Test-Path -LiteralPath $app) {
        $s = Invoke-Bounded -File $app -ArgStr '--smoke-test' -TimeoutSec 240
        Add-Result $phase 'app-smoke' ($(if ($s.exit -eq 0) { 'PASS' } else { 'FAIL' })) ('exit={0}' -f $s.exit)
    }
    Stop-ClipperProcesses
}

function Phase-P12-OrdinaryLaunch {
    $phase = 'P12-ordinary-launch'
    if (-not $script:LauncherReady) { Add-Result $phase 'launch' 'BLOCKED' 'launcher bundle incomplete'; return }
    $l = Test-LauncherStartsApp -Command 'launch' -WaitSec 40
    Add-Result $phase 'launcher-launch' ($(if ($l.started) { 'PASS' } else { 'FAIL' })) ('started=' + $l.started + ' ' + $l.error)

    $lnk = Join-Path $env:USERPROFILE 'Desktop\Clipper.lnk'
    if (-not (Test-Path -LiteralPath $lnk)) {
        Add-Result $phase 'shortcut-launch' 'FAIL' 'desktop shortcut missing'
        return
    }
    Start-Process -FilePath $lnk | Out-Null
    $deadline = (Get-Date).AddSeconds(30)
    $seen = $false
    while ((Get-Date) -lt $deadline) {
        if (@(Get-ClipperProcesses).Count -gt 0) { $seen = $true; break }
        Start-Sleep -Milliseconds 250
    }
    Add-Result $phase 'shortcut-launch' ($(if ($seen) { 'PASS' } else { 'FAIL' })) 'desktop shortcut started Clipper.exe'
    Stop-ClipperProcesses
}

function Phase-P13-Uninstall {
    $phase = 'P13-uninstall'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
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
        Add-Result $phase 'app-owned-removed' 'BLOCKED' 'app-owned path set is unavailable (binding did not run)'
    } else {
        foreach ($rel in $script:OwnedPaths.Keys) {
            $p = Join-Path $script:Install ($rel -replace '/', '\')
            if (Test-Path -LiteralPath $p) { $left += $rel }
        }
        Add-Result $phase 'app-owned-removed' ($(if ($left.Count -eq 0) { 'PASS' } else { 'FAIL' })) ('remaining_app_owned=' + ($left.Count) + ' first=' + (($left | Select-Object -First 5) -join ','))
    }

    $cmp = Compare-SentinelMap -Root $script:Install -Expected $beforeInstall
    Add-Result $phase 'install-user-files-preserved' ($(if ($cmp.ok) { 'PASS' } else { 'FAIL' })) ('missing={0} changed={1}' -f $cmp.missing.Count, $cmp.changed.Count)

    $stableExe = Test-Path -LiteralPath (Get-LauncherExe)
    $stableJson = Test-Path -LiteralPath (Get-LauncherConfig)
    $stableInternal = Test-Path -LiteralPath (Join-Path $script:StableDir '_internal')
    $stableDir = Test-Path -LiteralPath $script:StableDir
    Add-Result $phase 'launcher-removed' ($(if ((-not $stableExe) -and (-not $stableJson) -and (-not $stableInternal) -and (-not $stableDir)) { 'PASS' } else { 'FAIL' })) ('exe={0} config={1} internal={2} dir={3}' -f $stableExe, $stableJson, $stableInternal, $stableDir)

    # Shared transaction root: library/user state lives here and must survive.
    $txnExists = Test-Path -LiteralPath $script:Txn
    Add-Result $phase 'txn-root-shared-preserved' ($(if ($txnExists) { 'PASS' } else { 'FAIL' })) 'transaction/state root exists (it is shared with user library state)'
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

    if (Test-Path -LiteralPath $script:Install) {
        Add-Result $phase 'install-dir-state' 'INFO' 'install directory remains because user files survive by design'
    } else {
        Add-Result $phase 'install-dir-state' 'PASS' 'install directory removed'
    }
}
