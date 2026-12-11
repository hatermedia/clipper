# run-hosted.ps1 - GitHub-hosted Windows acceptance for
# 0.9.11 -> signed 0.9.12 full-only bridge -> signed 0.9.13 compact.
#
# External QA only. No checkout, no token and no network in this job except the
# runner-only loopback fixture. It installs/uninstalls on the disposable runner,
# never edits product files, never signs and never publishes.

param(
    [Parameter(Mandatory = $true)][string]$LaneRoot,
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [Parameter(Mandatory = $true)][string]$ExpectedSha,
    [Parameter(Mandatory = $true)][string]$PinsPath,
    [string]$FetchEvidence = '',
    [string]$LaneId = 'clipper-0912-bridge-0913-compact'
)

$ErrorActionPreference = 'Stop'
$lane = [IO.Path]::GetFullPath($LaneRoot).TrimEnd('\')
$assets = [IO.Path]::GetFullPath($AssetsDir).TrimEnd('\')
$detail = Join-Path $lane 'detail'
$enc = New-Object System.Text.UTF8Encoding($false)

function Write-MinimalRefused {
    param([string]$Reason)
    try { New-Item -ItemType Directory -Force -Path $detail | Out-Null } catch { }
    $obj = [ordered]@{ run_id = $LaneId; refused = $true; reason = $Reason; time = ([DateTime]::UtcNow.ToString('o')) }
    try { [IO.File]::WriteAllText((Join-Path $detail 'REFUSED.json'), ($obj | ConvertTo-Json -Depth 5), $enc) } catch { }
}

foreach ($lib in @('common.ps1', 'verify.ps1', 'bridge.ps1', 'compact.ps1')) {
    $p = Join-Path $PSScriptRoot ('lib\' + $lib)
    if (-not (Test-Path -LiteralPath $p)) { Write-MinimalRefused ('missing library: ' + $p); exit 91 }
    try { $null = [scriptblock]::Create((Get-Content -LiteralPath $p -Raw)) }
    catch { Write-MinimalRefused ('library parse failed: ' + $lib + ': ' + $_.Exception.Message); exit 91 }
}

. (Join-Path $PSScriptRoot 'lib\common.ps1')

$script:DetailDir = $detail
$script:OutDir = $detail
$script:LogDir = Join-Path $detail 'logs'
$script:AssetDir = $assets
$script:AssetsReport = $null
$script:LaneRoot = $lane
$script:PinsPath = $PinsPath
$script:LanePy = Join-Path $PSScriptRoot 'py'
$script:Tools = Join-Path $PSScriptRoot 'tools'
$script:Python = $null
$script:Install = $null
$script:Txn = $null
$script:StableDir = $null
$script:FetchEvidence = $FetchEvidence
$script:Stage = 'a'

Initialize-Output -RunId $LaneId
$script:LoopStates = New-Object System.Collections.ArrayList
trap {
    foreach ($sd in @($script:LoopStates)) {
        try { & (Join-Path $script:Tools 'stop-loopback.ps1') -StateDir $sd } catch { }
    }
    try { Stop-Transcript | Out-Null } catch { }
    Write-Host ('UNHANDLED: ' + $_.Exception.Message)
    exit 1
}
try { Start-Transcript -Path (Join-Path $detail 'transcript.txt') -Force | Out-Null } catch { }
Write-Log ('=== 0.9.12 bridge / 0.9.13 compact acceptance ' + $LaneId + ' ===')
Write-Log ('repo=' + $env:GITHUB_REPOSITORY + ' ref=' + $env:GITHUB_REF + ' sha=' + $env:GITHUB_SHA)

function Invoke-HostedGate {
    param([string]$Expected, [object]$Pins)
    $fail = New-Object System.Collections.ArrayList
    if ($env:GITHUB_ACTIONS -ne 'true') { [void]$fail.Add('GITHUB_ACTIONS is not true') }
    if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted') { [void]$fail.Add('RUNNER_ENVIRONMENT is not github-hosted') }
    if ($env:RUNNER_OS -ne 'Windows') { [void]$fail.Add('RUNNER_OS is not Windows') }
    if ($env:RUNNER_ARCH -ne 'X64') { [void]$fail.Add('RUNNER_ARCH is not X64') }
    if ($env:GITHUB_REPOSITORY -ne [string]$Pins.expected.repository) { [void]$fail.Add('repository is not pinned') }
    if ($env:GITHUB_REF -ne [string]$Pins.expected.ref) { [void]$fail.Add('ref is not the frozen QA branch') }
    if ($env:GITHUB_EVENT_NAME -notin @('push', 'workflow_dispatch')) { [void]$fail.Add('event is not push/workflow_dispatch') }
    if (-not $Expected -or $env:GITHUB_SHA -ne $Expected) { [void]$fail.Add('GITHUB_SHA does not equal the expected QA commit') }
    $temp = $env:RUNNER_TEMP
    $tempOk = $false
    if ($temp -and (Test-Path -LiteralPath $temp)) {
        try {
            $tempFull = [IO.Path]::GetFullPath($temp).TrimEnd('\')
            $info = Get-Item -LiteralPath $tempFull
            if (-not ($info.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                $tempOk = $script:LaneRoot.StartsWith($tempFull + '\', [StringComparison]::OrdinalIgnoreCase)
            }
        } catch { }
    }
    if (-not $tempOk) { [void]$fail.Add('lane root is not under a non-reparse RUNNER_TEMP') }
    $probe = Join-Path $script:LaneRoot '__lane_write_probe'
    try { [IO.File]::WriteAllText($probe, 'probe'); Remove-Item -LiteralPath $probe -Force } catch { [void]$fail.Add('lane root is not writable') }
    return [pscustomobject]@{ ok = ($fail.Count -eq 0); failures = @($fail) }
}

function Test-CleanProfile {
    $fail = New-Object System.Collections.ArrayList
    foreach ($key in @('HKCU:\Software\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe')) {
        if (Test-Path -LiteralPath $key) { [void]$fail.Add('existing registry key: ' + $key) }
    }
    foreach ($dir in @((Join-Path $env:LOCALAPPDATA 'Programs\Clipper'), (Join-Path $env:LOCALAPPDATA 'Programs\ClipperLauncher'), (Join-Path $env:LOCALAPPDATA 'Clipper'))) {
        if (Test-Path -LiteralPath $dir) { [void]$fail.Add('existing path: ' + $dir) }
    }
    foreach ($name in @('Clipper', 'ClipperLauncher', 'Uninstall')) {
        $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq $name })
        if ($procs.Count -gt 0) { [void]$fail.Add('existing process: ' + $name) }
    }
    return [pscustomobject]@{ ok = ($fail.Count -eq 0); failures = @($fail) }
}

function Resolve-InstallPaths {
    $install = Get-InstallDir -Expected $script:Expected
    if ([string]::IsNullOrWhiteSpace($install)) { return $false }
    $script:Install = [IO.Path]::GetFullPath($install).TrimEnd('\')
    $stable = Get-RegValue -Key $script:Expected.install.registry_install_dir -Name 'StableLauncherDir'
    if ([string]::IsNullOrWhiteSpace($stable)) {
        $stable = Join-Path $env:LOCALAPPDATA ('Programs\' + [string]$script:Expected.launcher_subdir)
    }
    $script:StableDir = [IO.Path]::GetFullPath($stable).TrimEnd('\')
    $config = Join-Path $script:StableDir ([string]$script:Expected.launcher_config)
    $configJson = Read-Json $config
    if ($configJson -and -not [string]::IsNullOrWhiteSpace([string]$configJson.transaction_root)) {
        $script:Txn = [IO.Path]::GetFullPath([string]$configJson.transaction_root).TrimEnd('\')
    } else {
        $script:Txn = Get-TransactionRoot -InstallDir $script:Install -Expected $script:Expected
    }
    return (-not [string]::IsNullOrWhiteSpace([string]$script:Txn))
}

function Get-LauncherExe {
    return (Join-Path $script:StableDir 'ClipperLauncher.exe')
}
function Get-LauncherConfig {
    return (Join-Path $script:StableDir 'launcher.json')
}

function Invoke-LaneDriver {
    param([string]$Mode, [string[]]$Extra = @(), [int]$TimeoutSec = 900)
    $argv = @(
        ('"{0}"' -f (Join-Path $script:LanePy 'lane_driver.py')),
        '--pins', ('"{0}"' -f $script:PinsPath),
        '--install-root', ('"{0}"' -f $script:Install),
        '--transaction-root', ('"{0}"' -f $script:Txn),
        '--mode', $Mode
    )
    $argv += $Extra
    $argStr = $argv -join ' '
    $run = Invoke-Bounded -File $script:Python -ArgStr $argStr -TimeoutSec $TimeoutSec -CleanProductEnvironment
    $obj = $null
    try { $obj = ($run.stdout | ConvertFrom-Json) } catch { }
    return [pscustomobject]@{ exit = $run.exit; timed_out = $run.timed_out; json = $obj; stdout = $run.stdout; stderr = $run.stderr }
}

function Invoke-Launcher {
    param([string[]]$Arguments, [int]$TimeoutSec = 900)
    $exe = Get-LauncherExe
    if (-not (Test-Path -LiteralPath $exe)) { return [pscustomobject]@{ exit = $null; stdout = ''; stderr = 'launcher missing' } }
    $argStr = @('--config', ('"{0}"' -f (Get-LauncherConfig)), '--json') + $Arguments
    $run = Invoke-Bounded -File $exe -ArgStr ($argStr -join ' ') -TimeoutSec $TimeoutSec -CleanProductEnvironment
    return $run
}

function Invoke-Ps51Preflight {
    param(
        [string]$Label,
        [string]$OutFile,
        [string[]]$Paths = @(),
        [switch]$ProductEnvironment,
        [int]$TimeoutSec = 120
    )
    $argv = @(
        ('"{0}"' -f (Join-Path $script:Tools 'ps51_preflight.py')),
        '--label', ('"{0}"' -f $Label),
        '--out', ('"{0}"' -f $OutFile),
        '--expected-sha256', ('"{0}"' -f (([string]$script:Pins.stage_b.envelope.sha256).ToLowerInvariant()))
    )
    foreach ($p in @($Paths)) {
        $argv += @('--path', ('"{0}"' -f $p))
    }
    $run = Invoke-Bounded -File $script:Python -ArgStr ($argv -join ' ') -TimeoutSec $TimeoutSec -CleanProductEnvironment:$ProductEnvironment
    $report = Read-Json $OutFile
    return [pscustomobject]@{
        exit = $run.exit
        timed_out = $run.timed_out
        report = $report
        stdout = $run.stdout
        stderr = $run.stderr
    }
}

function Start-ProbeProcess {
    param([string]$Script, [string[]]$Arguments, [string]$Tag)
    $out = Join-Path $script:LogDir ($Tag + '.out.txt')
    $err = Join-Path $script:LogDir ($Tag + '.err.txt')
    $argStr = ('-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" {1}' -f $Script, ($Arguments -join ' '))
    $proc = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList $argStr -PassThru -NoNewWindow -RedirectStandardOutput $out -RedirectStandardError $err
    return [pscustomobject]@{ proc = $proc; stdout = $out; stderr = $err }
}

function Get-AccessSummary {
    param([string]$Path)
    $items = @()
    if (Test-Path -LiteralPath $Path) {
        foreach ($line in @(Get-Content -LiteralPath $Path)) {
            if (-not $line.Trim()) { continue }
            try { $items += ($line | ConvertFrom-Json) } catch { }
        }
    }
    $byAsset = [ordered]@{}
    foreach ($item in $items) {
        $name = [string]$item.asset
        if (-not $name) { $name = '(metadata)' }
        if (-not $byAsset.Contains($name)) { $byAsset[$name] = [ordered]@{ gets = 0; bytes = 0 } }
        $byAsset[$name].gets++
        $byAsset[$name].bytes += [int64]$item.bytes_sent
    }
    return [pscustomobject]@{ requests = @($items).Count; by_asset = $byAsset; items = @($items) }
}

function Initialize-Sentinels {
    param([string]$Tag)
    $map = [ordered]@{}
    foreach ($rel in @($script:Expected.sentinel_files)) {
        $p = Join-Path $script:Install ($rel -replace '/', '\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $p) | Out-Null
        [IO.File]::WriteAllText($p, ('sentinel ' + $Tag + ' ' + $rel + ' ' + [guid]::NewGuid().ToString('N')), $enc)
        $map[$rel] = Get-Sha256 $p
    }
    $bulk = Join-Path $script:Install ([string]$script:Expected.sentinel_bulk_dir)
    New-Item -ItemType Directory -Force -Path $bulk | Out-Null
    for ($i = 0; $i -lt [int]$script:Expected.sentinel_bulk_count; $i++) {
        $p = Join-Path $bulk ('bulk-{0:d4}.txt' -f $i)
        [IO.File]::WriteAllText($p, ('bulk ' + $Tag + ' ' + $i), $enc)
    }
    foreach ($rel in @($script:Expected.txn_user_files)) {
        $p = Join-Path $script:Txn ($rel -replace '/', '\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $p) | Out-Null
        [IO.File]::WriteAllText($p, ('user ' + $Tag + ' ' + $rel), $enc)
    }
    $map['__bulk_count'] = [int]$script:Expected.sentinel_bulk_count
    return $map
}

function Test-Sentinels {
    param([object]$Map)
    $missing = @()
    $changed = @()
    foreach ($rel in @($script:Expected.sentinel_files)) {
        $p = Join-Path $script:Install ($rel -replace '/', '\')
        if (-not (Test-Path -LiteralPath $p)) { $missing += $rel; continue }
        if ((Get-Sha256 $p) -ne [string]$Map[$rel]) { $changed += $rel }
    }
    $bulk = Join-Path $script:Install ([string]$script:Expected.sentinel_bulk_dir)
    $bulkCount = @(Get-ChildItem -LiteralPath $bulk -File -ErrorAction SilentlyContinue).Count
    return [pscustomobject]@{
        ok = ($missing.Count -eq 0 -and $changed.Count -eq 0 -and $bulkCount -eq [int]$Map['__bulk_count'])
        missing = $missing
        changed = $changed
        bulk_count = $bulkCount
    }
}

function Test-NoBackupOrJournal {
    $root = $script:Txn
    $backups = @(Get-ChildItem -LiteralPath $root -Directory -Filter 'backup-*' -ErrorAction SilentlyContinue)
    $journal = Join-Path $root 'activation.json'
    $journalState = $null
    if (Test-Path -LiteralPath $journal) {
        $j = Read-Json $journal
        if ($j) { $journalState = [string]$j.state }
    }
    return [pscustomobject]@{
        backups = $backups.Count
        journal_present = (Test-Path -LiteralPath $journal)
        journal_state = $journalState
        terminal_journal = ($journalState -in @('rolled_back', 'committed'))
    }
}

function Stop-ClipperAll {
    try { Stop-ClipperProcesses } catch { }
    foreach ($name in @('Clipper', 'ClipperLauncher')) {
        foreach ($p in @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq $name })) {
            try { Stop-Process -Id $p.Id -Force } catch { }
        }
    }
}

function Invoke-BaselineInstall {
    param([string]$Installer, [string]$Version)
    $path = Join-Path $script:AssetDir $Installer
    if (-not (Test-Path -LiteralPath $path)) { throw ('installer missing: ' + $path) }
    $tag = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $out = Join-Path $script:LogDir ('baseline-' + $Version + '-' + $tag + '.out.txt')
    $err = Join-Path $script:LogDir ('baseline-' + $Version + '-' + $tag + '.err.txt')
    $savedModulePath = $null
    if ($script:CleanPSModulePath) {
        $savedModulePath = $env:PSModulePath
        $env:PSModulePath = [string]$script:CleanPSModulePath
    }
    try {
        $proc = Start-Process -FilePath $path -ArgumentList '/S' -PassThru -NoNewWindow `
            -RedirectStandardOutput $out -RedirectStandardError $err
    } finally {
        if ($null -ne $savedModulePath) { $env:PSModulePath = $savedModulePath }
    }
    $exit = $null
    $deadline = (Get-Date).AddSeconds(900)
    while ((Get-Date) -lt $deadline) {
        $proc.Refresh()
        if ($proc.HasExited) { $exit = [int]$proc.ExitCode; break }
        Start-Sleep -Seconds 2
    }
    if ($null -eq $exit) {
        try { & taskkill.exe /PID $proc.Id /T /F | Out-Null } catch { try { $proc.Kill() } catch { } }
        throw ('installer did not exit within 900 s: ' + $Installer)
    }
    if ($exit -ne 0) {
        throw ('installer exited ' + $exit + ': ' + $Installer)
    }
    $deadline = (Get-Date).AddSeconds(300)
    while ((Get-Date) -lt $deadline) {
        if (Resolve-InstallPaths) {
            if ((Get-BuildInfoVersion $script:Install) -eq $Version) { break }
        }
        Start-Sleep -Seconds 2
    }
    if (-not (Resolve-InstallPaths)) { throw ('install paths did not resolve after Setup (exit ' + $exit + ')') }
    return [pscustomobject]@{ exit = $exit; timed_out = $false; install = $script:Install; txn = $script:Txn; stable = $script:StableDir }
}

# ------------------------------------------------------------------ gate
$script:Pins = Read-Json $script:PinsPath
$script:Expected = Read-Json (Join-Path $PSScriptRoot 'expectations.json')
if (-not $script:Pins -or -not $script:Expected) {
    Write-MinimalRefused 'pins.json or expectations.json missing'
    exit 3
}
. (Join-Path $PSScriptRoot 'lib\verify.ps1')
$ph = Test-PinsPlaceholders $script:Pins
if (-not $ph.ok) {
    Write-Log ('pins not frozen: ' + ($ph.problems -join ' | '))
    $summary = [ordered]@{ run_id = $LaneId; outcome = 'blocked_pins'; problems = @($ph.problems); finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}
$gate = Invoke-HostedGate -Expected $ExpectedSha -Pins $script:Pins
if (-not $gate.ok) {
    Write-Log ('HOSTED GATE REFUSED: ' + ($gate.failures -join ' | '))
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'refused'; gate = $gate; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 90
}
$clean = Test-CleanProfile
if (-not $clean.ok) {
    Write-Log ('CLEAN PROFILE REFUSED: ' + ($clean.failures -join ' | '))
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'refused'; clean_profile = $clean; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 90
}

$python = $null
foreach ($name in @('python', 'python3', 'py')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source; break }
}
if (-not $python) {
    $summary = [ordered]@{ run_id = $LaneId; outcome = 'blocked_python'; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}
$script:Python = $python

# Asset preflight in a separate process.
. (Join-Path $PSScriptRoot 'lib\verify.ps1')
. (Join-Path $PSScriptRoot 'lib\bridge.ps1')
. (Join-Path $PSScriptRoot 'lib\compact.ps1')
$report = Join-Path $detail 'asset-verify.json'
$shell = $null
foreach ($name in @('pwsh', 'powershell')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $shell = $cmd.Source; break }
}
if (-not $shell) { $shell = (Get-Process -Id $PID).Path }
$varg = '-NoLogo -NoProfile -NonInteractive -File "{0}" -AssetsDir "{1}" -PinsPath "{2}" -ReportPath "{3}"' -f (Join-Path $script:Tools 'verify-assets.ps1'), $assets, $script:PinsPath, $report
$vr = Invoke-Bounded -File $shell -ArgStr $varg -TimeoutSec 1200 -KillOnTimeout
$script:AssetsReport = Read-Json $report
if (-not $script:AssetsReport) {
    $script:AssetsReport = [pscustomobject]@{ ok = $false; failures = @('asset preflight produced no report: ' + $vr.stdout + ' ' + $vr.stderr) }
}
if (-not $script:AssetsReport.ok) {
    Write-Log 'ASSET PREFLIGHT REFUSED'
    $summary = [ordered]@{ run_id = $LaneId; outcome = 'blocked_on_assets'; asset_preflight = $script:AssetsReport; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}

# ------------------------------------------- Windows PowerShell 5.1 preflight
# The product helper is generated by the installed app and launched by
# ShellExecute with the absolute in-box powershell.exe. It inherits this lane's
# environment. Reproduce that inheritance first, on the real frozen envelope, and
# only then decide whether the product process tree needs a scoped Desktop
# module path. No product file, wrapper or shim is created.
$script:InheritedPSModulePath = [string]$env:PSModulePath
$script:PreflightReport = $null
$script:CleanPSModulePath = $null
$expectedStateRoot = Join-Path $env:LOCALAPPDATA 'Clipper'
$preflightPaths = @(
    (Join-Path $script:AssetDir ([string]$script:Pins.stage_b.envelope.name)),
    (Join-Path $expectedStateRoot ([string]$script:Pins.stage_b.envelope.name))
)
$preflightOut = Join-Path $detail 'powershell-preflight.json'
$pre = Invoke-Ps51Preflight -Label 'inherited' -OutFile $preflightOut -Paths $preflightPaths
$script:PreflightReport = $pre.report

function Write-PreflightBlocked {
    param([string]$Reason, $Report)
    Add-Result 'P0-powershell-preflight' 'windows_powershell_5_1' 'FAIL' $Reason
    $blocked = [ordered]@{
        run_id = $LaneId
        hosted = $true
        outcome = 'blocked_powershell_preflight'
        reason = $Reason
        inherited_psmodulepath = $script:InheritedPSModulePath
        powershell_preflight = $Report
        finished = (Now-Utc)
    }
    try { Write-Json (Join-Path $detail 'summary.json') $blocked } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}

if (-not $pre.report -or -not $pre.report.ok) {
    Write-PreflightBlocked ('preflight exit=' + [string]$pre.exit + ' ' + [string]$pre.stderr) $pre.report
}
$orig = $pre.report.original
$clean = $pre.report.clean.probe
Add-Result 'P0-powershell-preflight' 'original_inherited' 'INFO' (
    'ok=' + [bool]$orig.ok +
    ' exe=' + [string]($orig.info.process_path) +
    ' edition=' + [string]($orig.info.ps_edition) +
    ' version=' + [string]($orig.info.ps_version) +
    ' module=' + [string]($orig.info.module_path) +
    ' Get-FileHash=' + [string]($orig.info.command_type) + '/' + [string]($orig.info.command_module) + '/' + [string]($orig.info.command_version)
)
Add-Result 'P0-powershell-preflight' 'contamination' 'INFO' (
    'pwsh_module_path=' + [bool]$pre.report.pwsh_module_path_detected +
    ' reason=' + [string]$pre.report.reason +
    ' corrected=' + [bool]$pre.report.corrected
)
$cleanStatus = if ($pre.report.clean_ok) { 'PASS' } elseif ($pre.report.corrected) { 'FAIL' } else { 'INFO' }
Add-Result 'P0-powershell-preflight' 'clean_identity' $cleanStatus (
    'exe=' + [string]($clean.info.process_path) +
    ' edition=' + [string]($clean.info.ps_edition) +
    ' version=' + [string]($clean.info.ps_version) +
    ' module=' + [string]($clean.info.module_path) +
    ' Get-FileHash=' + [string]($clean.info.command_type) + '/' + [string]($clean.info.command_module) + '/' + [string]($clean.info.command_version)
)
foreach ($entry in @($pre.report.hash_identity.PSObject.Properties)) {
    $id = $entry.Value
    $isAssetEnvelope = [string]::Equals([string]$entry.Name, [string]$preflightPaths[0], [StringComparison]::OrdinalIgnoreCase)
    $envelopeStatus = if ($id.ok) { if ($id.exists -or $isAssetEnvelope) { 'PASS' } else { 'INFO' } } else { 'FAIL' }
    Add-Result 'P0-powershell-preflight' ('envelope_' + [IO.Path]::GetFileName([string]$entry.Name)) $envelopeStatus (
        'path=' + [string]$entry.Name +
        ' asset=' + [bool]$isAssetEnvelope +
        ' exists=' + [bool]$id.exists +
        ' sha256=' + [string]$id.sha256 +
        ' expected=' + [string]$id.expected_sha256 +
        ' error=' + [string]$id.error
    )
}
if ($pre.report.corrected) {
    $script:CleanPSModulePath = [string]$pre.report.clean.configured_module_path
    $postOut = Join-Path $detail 'powershell-preflight-postcorrect.json'
    $post = Invoke-Ps51Preflight -Label 'product-environment' -OutFile $postOut -Paths $preflightPaths -ProductEnvironment
    if (-not $post.report -or -not $post.report.ok) {
        Write-PreflightBlocked ('post-correction preflight exit=' + [string]$post.exit + ' ' + [string]$post.stderr) $post.report
    }
    Add-Result 'P0-powershell-preflight' 'product_environment' 'PASS' (
        'scoped PSModulePath=' + $script:CleanPSModulePath +
        ' verified_exe=' + [string]($post.report.original.info.process_path) +
        ' verified_module=' + [string]($post.report.original.info.module_path) +
        ' Get-FileHash=' + [string]($post.report.original.info.command_type) + '/' + [string]($post.report.original.info.command_module)
    )
} else {
    Add-Result 'P0-powershell-preflight' 'product_environment' 'PASS' 'inherited environment already clean; no scoped PSModulePath'
}

# Watchdog per stage is started inside each stage wrapper.
function Invoke-PhaseList {
    param([string]$Stage, [array]$Phases, [int]$Minutes)
    $script:Stage = $Stage
    $watchdog = $null
    try {
        $watchdogScript = Join-Path $script:Tools 'watchdog.ps1'
        $watchdogArg = '-NoLogo -NoProfile -NonInteractive -File "{0}" -ParentPid {1} -Minutes {2} -Marker "{3}"' -f $watchdogScript, $PID, $Minutes, (Join-Path $detail ('HUNG-' + $Stage + '.json'))
        $watchdog = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList $watchdogArg -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $detail ('watchdog-' + $Stage + '.log')) -RedirectStandardError (Join-Path $detail ('watchdog-' + $Stage + '.err'))
    } catch { Write-Log ('watchdog start failed: ' + $_.Exception.Message) }
    try {
        foreach ($item in $Phases) {
            $sw = [Diagnostics.Stopwatch]::StartNew()
            Write-Log ('--- ' + $item.id + ' ---')
            try { & $item.fn | Out-Null } catch { Add-Result $item.id 'phase' 'FAIL' ('unhandled: ' + $_.Exception.Message) }
            $sw.Stop()
            Add-Result $item.id '_duration' 'INFO' ([math]::Round($sw.Elapsed.TotalSeconds, 1))
            $failed = @($script:Results | Where-Object { $_.phase -eq $item.id -and $_.status -eq 'FAIL' })
            if ($failed.Count -gt 0) { Write-Log ('stopping stage after authoritative failure: ' + $item.id); break }
        }
    } finally {
        if ($watchdog -and -not $watchdog.HasExited) { try { Stop-Process -Id $watchdog.Id -Force } catch { } }
    }
}

# --------------------------------------------------------------- stage A
$loopA = Join-Path $env:RUNNER_TEMP ('clipper-0912-0913\loopback-a')
$accessA = Join-Path $loopA 'loopback-access.jsonl'
$script:AccessA = $accessA
[void]$script:LoopStates.Add($loopA)
try {
    & (Join-Path $script:Tools 'start-loopback.ps1') -PinsPath $script:PinsPath -AssetsDir $assets -Stage 'a' -StateDir $loopA
    if ($LASTEXITCODE -ne 0) { throw 'stage A loopback did not start' }
} catch {
    Add-Result 'A0' 'loopback' 'FAIL' $_.Exception.Message
}
$phaseA = @(
    @{ id = 'A0-assets-provenance'; fn = { Phase-A0 } },
    @{ id = 'A1-baseline-install'; fn = { Phase-A1 } },
    @{ id = 'A2-offer-download'; fn = { Phase-A2 } },
    @{ id = 'A3-helper-setup'; fn = { Phase-A3 } },
    @{ id = 'A4-result-tree-records'; fn = { Phase-A4 } },
    @{ id = 'A5-progress-launcher'; fn = { Phase-A5 } }
)
Invoke-PhaseList -Stage 'a' -Phases $phaseA -Minutes ([int]$script:Pins.quotas.watchdog_minutes_stage_a)
try { & (Join-Path $script:Tools 'stop-loopback.ps1') -StateDir $loopA } catch { }

# --------------------------------------------------------------- stage B
if (-not $script:Install) {
    Add-Result 'B0' 'precondition' 'BLOCKED' 'stage A did not produce an install; stage B not attempted'
} else {
    $loopB = Join-Path $env:RUNNER_TEMP ('clipper-0912-0913\loopback-b')
    $accessB = Join-Path $loopB 'loopback-access.jsonl'
    $script:AccessB = $accessB
    [void]$script:LoopStates.Add($loopB)
    try {
        & (Join-Path $script:Tools 'start-loopback.ps1') -PinsPath $script:PinsPath -AssetsDir $assets -Stage 'b' -StateDir $loopB
        if ($LASTEXITCODE -ne 0) { throw 'stage B loopback did not start' }
    } catch {
        Add-Result 'B0' 'loopback' 'FAIL' $_.Exception.Message
    }
    $phaseB = @(
        @{ id = 'B0-compact-staging'; fn = { Phase-B0 } },
        @{ id = 'B1-compact-apply'; fn = { Phase-B1 } },
        @{ id = 'B2-forced-refusal'; fn = { Phase-B2 } },
        @{ id = 'B3-signed-fallback'; fn = { Phase-B3 } },
        @{ id = 'B4-crash-safety'; fn = { Phase-B4 } }
    )
    Invoke-PhaseList -Stage 'b' -Phases $phaseB -Minutes ([int]$script:Pins.quotas.watchdog_minutes_stage_b)
    try { & (Join-Path $script:Tools 'stop-loopback.ps1') -StateDir $loopB } catch { }
}

# Always uninstall at the end, even after a failure.
try {
    Stop-ClipperAll
    $uninstall = Join-Path $script:Install 'Uninstall.exe'
    if (Test-Path -LiteralPath $uninstall) {
        $ur = Invoke-Bounded -File $uninstall -ArgStr '/S' -TimeoutSec 900
        Add-Result 'Z-uninstall' 'uninstall' $(if ($ur.exit -eq 0) { 'PASS' } else { 'FAIL' }) ('exit=' + $ur.exit)
    }
} catch { Add-Result 'Z-uninstall' 'uninstall' 'FAIL' $_.Exception.Message }

function Get-PhaseStatus {
    param([string]$Phase)
    $items = @($script:Results | Where-Object { $_.phase -eq $Phase -and $_.name -ne '_duration' })
    if ($items.Count -eq 0) { return 'SKIP' }
    $statuses = @($items | ForEach-Object { $_.status })
    if ($statuses -contains 'FAIL') { return 'FAIL' }
    if ($statuses -contains 'BLOCKED') { return 'BLOCKED' }
    if ($statuses -contains 'OBSERVED') { return 'OBSERVED' }
    if ($statuses -contains 'PASS') { return 'PASS' }
    return 'INFO'
}

$phases = [ordered]@{}
foreach ($id in @('P0-powershell-preflight', 'A0-assets-provenance', 'A1-baseline-install', 'A2-offer-download', 'A3-helper-setup', 'A4-result-tree-records', 'A5-progress-launcher', 'B0-compact-staging', 'B1-compact-apply', 'B2-forced-refusal', 'B3-signed-fallback', 'B4-crash-safety')) {
    $phases[$id] = Get-PhaseStatus $id
}
$ok = (($script:Failures.Count -eq 0) -and ($script:Blocked.Count -eq 0) -and ($script:Defects.Count -eq 0))
$outcome = 'pass'
if (-not $ok) {
    if ($script:Failures.Count -gt 0) { $outcome = 'fail' }
    elseif ($script:Blocked.Count -gt 0) { $outcome = 'blocked' }
    else { $outcome = 'defects_observed' }
}

$summary = [ordered]@{
    run_id = $LaneId
    hosted = $true
    repository = $env:GITHUB_REPOSITORY
    ref = $env:GITHUB_REF
    sha = $env:GITHUB_SHA
    runner = $env:RUNNER_ENVIRONMENT
    outcome = $outcome
    ok = $ok
    phases = $phases
    failures = @($script:Failures)
    defects = @($script:Defects)
    blocked = @($script:Blocked)
    results_count = $script:Results.Count
    actual_ui_capture = [ordered]@{
        setup_progress_window = (Get-PhaseStatus 'A5-progress-launcher')
        compact_card = (Get-PhaseStatus 'B1-compact-apply')
        note = 'Only A5 and B1 capture real windows/PNGs. B2/B3 are not labelled as visual GUI capture.'
    }
    actual_packaged_process_path = [ordered]@{
        launcher_refusal_and_prior_app = (Get-PhaseStatus 'B2-forced-refusal')
        automatic_fallback_and_final_app = (Get-PhaseStatus 'B3-signed-fallback')
        note = 'B2/B3 prove the real packaged launcher/app process, consent and claim path; the harness never starts Clipper for the fallback.'
    }
    source_vs_packaged = [ordered]@{
        driver = 'lane_driver.py imports the exact installed _internal package; A2/B1/B2 compare update.py and compact_offer.py bytes with the signed manifest.'
        frozen_markers = 'the CPython driver sets sys.frozen/_MEIPASS so the installed-app relaunch branch runs; no product file is edited.'
        packaged_app_processes = 'A4/B2/B3 observe Clipper.exe under the install root; the harness never starts Clipper for the fallback path.'
        gui_capture = 'A5 (Setup-owned window) and B1 (ClipperUpdateCard owner checked) only.'
    }
    pins = [ordered]@{
        baseline_version = $script:Pins.baseline.version
        bridge_version = $script:Pins.stage_a.version
        compact_version = $script:Pins.stage_b.version
        baseline_installer_sha256 = $script:Pins.baseline.installer.sha256
        bridge_installer_sha256 = $script:Pins.stage_a.installer.sha256
        bridge_signature_sha256 = $script:Pins.stage_a.signature.sha256
        compact_installer_sha256 = $script:Pins.stage_b.installer.sha256
        payload_sha256 = $script:Pins.stage_b.payload.sha256
        envelope_sha256 = $script:Pins.stage_b.envelope.sha256
        checksums_sha256 = $script:Pins.stage_b.checksums.sha256
        signature_sha256 = $script:Pins.stage_b.signature.sha256
        pinned_public_key = $script:Pins.expected.public_key
    }
    asset_preflight = $script:AssetsReport
    powershell_preflight = $script:PreflightReport
    environment = [ordered]@{
        inherited_psmodulepath = $script:InheritedPSModulePath
        product_psmodulepath = $(if ($script:CleanPSModulePath) { $script:CleanPSModulePath } else { $script:InheritedPSModulePath })
        corrected = [bool]$script:CleanPSModulePath
        scope = 'PSModulePath only, only for product process creation; the pwsh harness keeps its own module path'
    }
    hygiene = [ordered]@{
        product_files_edited = $false
        product_wrapper_or_shim = $false
        powershell_executable = $(if ($script:PreflightReport) { [string]$script:PreflightReport.executable } else { '' })
        tls = 'normal certificate verification; no CERT_NONE, verify=False, --insecure or NODE_TLS_REJECT_UNAUTHORIZED'
        signature = 'production Ed25519 verification with the unchanged pinned key'
        helper_terminal_state = 'B3 stops on exact helper refusal lines and records them; it never converts them into a pass'
    }
    byte_measurement = (Get-ByteMeasurement -Dir $script:AssetDir -Pins $script:Pins)
    paths = [ordered]@{ install = $script:Install; transaction = $script:Txn; launcher = $script:StableDir; detail = $detail }
    non_claims = @($script:Expected.non_claims)
    finished = (Now-Utc)
}
try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }

if ($env:GITHUB_STEP_SUMMARY) {
    try {
        $lines = @(
            '### Clipper 0.9.12 bridge / 0.9.13 compact acceptance',
            '',
            ('- outcome: **' + $outcome + '** (ok=' + $ok + ')'),
            ('- commit: `' + $env:GITHUB_SHA + '`'),
            ('- failures: ' + $script:Failures.Count + ', blocked: ' + $script:Blocked.Count),
            '',
            '| phase | status |',
            '| --- | --- |'
        )
        foreach ($k in $phases.Keys) { $lines += ('| ' + $k + ' | ' + $phases[$k] + ' |') }
        Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value ($lines -join "`n")
    } catch { }
}

Write-Log ('=== done: outcome=' + $outcome + ' ok=' + $ok + ' failures=' + $script:Failures.Count + ' blocked=' + $script:Blocked.Count + ' ===')
try { Stop-Transcript | Out-Null } catch { }
if ($ok) { exit 0 } else { exit 1 }
