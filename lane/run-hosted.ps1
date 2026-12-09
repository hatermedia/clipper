# run-hosted.ps1 - GitHub-hosted Windows compact acceptance lane.
# External QA only. Test-key artifacts, no Sandbox, no host execution.
#
# The caller must supply:
#   -LaneRoot   under $env:RUNNER_TEMP (assets and detail live below it)
#   -AssetsDir  the verified five artifacts + ASSETS.sha256
#   -ExpectedSha exact QA branch commit from the workflow variable

param(
    [Parameter(Mandatory = $true)][string]$LaneRoot,
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [Parameter(Mandatory = $true)][string]$ExpectedSha,
    [Parameter(Mandatory = $true)][string]$ExpectedBase,
    [string]$LaneId = 'clipper-hosted-compact-309de5d'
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

# Parse-check libraries before sourcing.
foreach ($lib in @('common.ps1', 'verify.ps1', 'phases.ps1')) {
    $p = Join-Path $PSScriptRoot ('lib\' + $lib)
    if (-not (Test-Path -LiteralPath $p)) { Write-MinimalRefused ('missing library: ' + $p); exit 91 }
    try { $null = [scriptblock]::Create((Get-Content -LiteralPath $p -Raw)) }
    catch { Write-MinimalRefused ('library parse failed: ' + $lib + ': ' + $_.Exception.Message); exit 91 }
}

. (Join-Path $PSScriptRoot 'lib\common.ps1')

# All detail is local to the runner; no mapped share is used.
$script:InDir = Split-Path -Parent $assets
$script:DetailDir = $detail
$script:OutDir = $detail
$script:ShareDir = $detail
$script:LogDir = Join-Path $detail 'logs'
$script:RunId = $LaneId

Initialize-Output -RunId $LaneId
try { Start-Transcript -Path (Join-Path $detail 'transcript.txt') -Force | Out-Null } catch { }
Write-Log ('=== hosted compact acceptance ' + $LaneId + ' ===')
Write-Log ('repo=' + $env:GITHUB_REPOSITORY + ' ref=' + $env:GITHUB_REF + ' sha=' + $env:GITHUB_SHA)

function Invoke-HostedGate {
    param([string]$Lane, [string]$Expected, [string]$Base)

    $fail = New-Object System.Collections.ArrayList
    $warn = New-Object System.Collections.ArrayList

    if ($env:GITHUB_ACTIONS -ne 'true') { [void]$fail.Add('GITHUB_ACTIONS is not true') }
    if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted') { [void]$fail.Add('RUNNER_ENVIRONMENT is not github-hosted') }
    if ($env:RUNNER_OS -ne 'Windows') { [void]$fail.Add('RUNNER_OS is not Windows') }
    if ($env:RUNNER_ARCH -ne 'X64') { [void]$fail.Add('RUNNER_ARCH is not X64') }
    if ($env:GITHUB_REPOSITORY -ne 'hatermedia/clipper') { [void]$fail.Add('repository is not hatermedia/clipper') }
    if ($env:GITHUB_REF -ne 'refs/heads/qa/compact-309de5d-20261209') { [void]$fail.Add('ref is not the QA branch') }
    if ($env:GITHUB_EVENT_NAME -ne 'push') { [void]$fail.Add('event is not push') }
    if (-not $Expected -or $env:GITHUB_SHA -ne $Expected) { [void]$fail.Add('GITHUB_SHA does not equal the expected QA commit') }
    if ($Base -ne '309de5d655b2f286d57aca9c5f71a85a5069f78b') { [void]$fail.Add('expected base commit is not 309de5d') }

    $temp = $env:RUNNER_TEMP
    $tempOk = $false
    if ($temp -and (Test-Path -LiteralPath $temp)) {
        try {
            $tempFull = [IO.Path]::GetFullPath($temp).TrimEnd('\')
            $info = Get-Item -LiteralPath $tempFull
            if (-not ($info.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                $tempOk = $Lane.StartsWith($tempFull + '\', [StringComparison]::OrdinalIgnoreCase)
            }
        } catch { }
    }
    if (-not $tempOk) { [void]$fail.Add('lane root is not under a non-reparse RUNNER_TEMP') }

    $probe = Join-Path $Lane '__lane_write_probe'
    try {
        [IO.File]::WriteAllText($probe, 'probe')
        Remove-Item -LiteralPath $probe -Force
    } catch { [void]$fail.Add('lane root is not writable') }

    $local = [string]$env:LOCALAPPDATA
    foreach ($key in @('HKCU:\Software\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe')) {
        if (Test-Path -LiteralPath $key) { [void]$fail.Add('existing Clipper registry key: ' + $key) }
    }
    foreach ($dir in @((Join-Path $local 'Programs\Clipper'), (Join-Path $local 'Programs\ClipperLauncher'), (Join-Path $local 'Clipper'))) {
        if (Test-Path -LiteralPath $dir) { [void]$fail.Add('existing Clipper path: ' + $dir) }
    }
    foreach ($name in @('Clipper', 'ClipperLauncher', 'Uninstall')) {
        $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq $name })
        if ($procs.Count -gt 0) { [void]$fail.Add('existing process: ' + $name) }
    }

    return [pscustomobject]@{
        ok       = ($fail.Count -eq 0)
        failures = @($fail)
        warnings = @($warn)
    }
}

$gate = Invoke-HostedGate -Lane $lane -Expected $ExpectedSha -Base $ExpectedBase
if (-not $gate.ok) {
    Write-Log ('HOSTED GATE REFUSED: ' + ($gate.failures -join ' | '))
    $summary = [ordered]@{
        run_id   = $LaneId
        hosted   = $true
        refused  = $true
        outcome  = 'refused'
        gate     = $gate
        finished = (Now-Utc)
    }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 90
}

$script:Expected = Read-Json (Join-Path $PSScriptRoot 'expectations.json')
if (-not $script:Expected) {
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_config'; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}

. (Join-Path $PSScriptRoot 'lib\verify.ps1')
. (Join-Path $PSScriptRoot 'lib\phases.ps1')
Set-HarnessPaths

# Hosted runners are session 0. Use the real app smoke mode and assert the
# shortcut target; do not launch a GUI via the .lnk.
function Phase-P12-OrdinaryLaunch {
    $phase = 'P12-ordinary-launch'
    if (-not $script:RootsSafe) { Add-Result $phase 'containment' 'BLOCKED' 'root containment not proven'; return }
    $app = Get-AppExe
    if (Test-Path -LiteralPath $app) {
        $s = Invoke-Bounded -File $app -ArgStr '--smoke-test' -TimeoutSec 240
        Add-Result $phase 'app-smoke' ($(if ($s.exit -eq 0) { 'PASS' } else { 'FAIL' })) ('exit={0} timed_out={1}' -f $s.exit, $s.timed_out)
    } else {
        Add-Result $phase 'app-smoke' 'FAIL' ('app exe missing at ' + $app)
    }
    $lnk = Join-Path $env:USERPROFILE 'Desktop\Clipper.lnk'
    $target = ''
    $ok = $false
    if (Test-Path -LiteralPath $lnk) {
        try {
            $sh = New-Object -ComObject WScript.Shell
            $sc = $sh.CreateShortcut($lnk)
            $target = [string]$sc.TargetPath
            $ok = ($target -like '*ClipperLauncher.exe')
        } catch { }
    }
    Add-Result $phase 'shortcut-target' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ('target=' + $target)
}

$script:AssetHashes = @{}
$phaseList = @(
    @{ id = 'P1-baseline-install';  fn = { Phase-P1-BaselineInstall } },
    @{ id = 'P2-candidate-install'; fn = { Phase-P2-CandidateInstall } },
    @{ id = 'P3-plant-state';       fn = { Phase-P3-PlantState } },
    @{ id = 'P4-binding-preflight'; fn = { Phase-P4-BindingAndPreflight } },
    @{ id = 'P5-cp1-injected';      fn = { Phase-P5-CP1-Injected } },
    @{ id = 'P6-cp2-injected';      fn = { Phase-P6-CP2-Injected } },
    @{ id = 'P8-corrupt-base';      fn = { Phase-P8-CorruptBase } },
    @{ id = 'P9-corrupt-payload';   fn = { Phase-P9-CorruptPayload } },
    @{ id = 'P10-extra-staged-file'; fn = { Phase-P10-ExtraStagedFile } },
    @{ id = 'P11-downgrade';        fn = { Phase-P11-Downgrade } },
    @{ id = 'P7-real-apply';        fn = { Phase-P7-RealApply } },
    @{ id = 'P12-ordinary-launch';  fn = { Phase-P12-OrdinaryLaunch } },
    @{ id = 'P13-uninstall';        fn = { Phase-P13-Uninstall } }
)

# Asset preflight runs first because later phases need the fixture.
Add-Result 'P0-assets' '_start' 'INFO' 'verifying pinned assets and extracting the fixture'
$assetsOk = $false
try {
    $req = @{}
    foreach ($p in $script:Expected.assets.PSObject.Properties) {
        if ($p.Name -eq 'downgrade_zip') { continue }
        $req[$p.Name] = [string]$p.Value
    }
    $res = Test-AssetsBundle -Dir $script:AssetDir -Required $req
    if (-not $res.ok) {
        Add-Result 'P0-assets' 'bundle' 'FAIL' ('missing=' + ($res.missing -join ',') + ' bad=' + ($res.bad -join ','))
    } else {
        $script:AssetHashes = $res.hashes
        Add-Result 'P0-assets' 'bundle' 'PASS' ('sums_count={0}' -f $res.sums_count)
        $zip = Join-Path $script:AssetDir ([string]$script:Expected.assets.fixture_zip)
        Expand-Fixture -Zip $zip -Dest $script:Fixture
        $reqFx = @('base-manifest.json', 'base\SHA256SUMS.txt', 'base\SHA256SUMS.txt.sig', 'target\payload.json', 'target\SHA256SUMS.txt', 'target\SHA256SUMS.txt.sig', 'target\staged')
        $missing = @()
        foreach ($r in $reqFx) { if (-not (Test-Path -LiteralPath (Join-Path $script:Fixture $r))) { $missing += $r } }
        if ($missing.Count -gt 0) {
            Add-Result 'P0-assets' 'fixture-layout' 'FAIL' ('missing in zip: ' + ($missing -join ','))
        } else {
            $assetsOk = $true
            Add-Result 'P0-assets' 'fixture-layout' 'PASS' 'fixture extracted under the runner temp lane'
        }
    }
} catch {
    Add-Result 'P0-assets' 'bundle' 'FAIL' ('asset preflight failed: ' + $_.Exception.Message)
}

if (-not $assetsOk) {
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_on_assets'; finished = (Now-Utc); failures = @($script:Failures) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}

foreach ($item in $phaseList) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    Write-Log ('--- ' + $item.id + ' ---')
    try { & $item.fn | Out-Null } catch { Add-Result $item.id 'phase' 'FAIL' ('unhandled: ' + $_.Exception.Message) }
    $sw.Stop()
    Add-Result $item.id '_duration' 'INFO' ([math]::Round($sw.Elapsed.TotalSeconds, 1))
}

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
$phases['P0-assets'] = Get-PhaseStatus 'P0-assets'
foreach ($item in $phaseList) { $phases[$item.id] = Get-PhaseStatus $item.id }

$ok = (($script:Failures.Count -eq 0) -and ($script:Blocked.Count -eq 0) -and ($script:Defects.Count -eq 0))
$outcome = 'pass'
if (-not $ok) {
    if ($script:Failures.Count -gt 0) { $outcome = 'fail' }
    elseif ($script:Blocked.Count -gt 0) { $outcome = 'blocked' }
    else { $outcome = 'defects_observed' }
}

$summary = [ordered]@{
    run_id          = $LaneId
    hosted          = $true
    repository      = $env:GITHUB_REPOSITORY
    ref             = $env:GITHUB_REF
    sha             = $env:GITHUB_SHA
    base_commit     = $ExpectedBase
    runner          = $env:RUNNER_ENVIRONMENT
    outcome         = $outcome
    ok              = $ok
    phases          = $phases
    failures        = @($script:Failures)
    defects         = @($script:Defects)
    blocked         = @($script:Blocked)
    results_count   = $script:Results.Count
    roots_safe      = $script:RootsSafe
    paths           = [ordered]@{
        install     = $script:Install
        transaction = $script:Txn
        launcher    = $script:StableDir
        work        = $script:WorkDir
        detail      = $detail
    }
    asset_hashes    = $script:AssetHashes
    authoritative   = @('P4-binding-preflight', 'P5-cp1-injected', 'P6-cp2-injected', 'P7-real-apply', 'P8-corrupt-base', 'P9-corrupt-payload', 'P10-extra-staged-file')
    supporting      = @('P1-baseline-install', 'P2-candidate-install', 'P3-plant-state', 'P11-downgrade', 'P12-ordinary-launch', 'P13-uninstall')
    non_claims      = [ordered]@{
        in_app_update_consent_flow = 'not exercised; the hosted lane has no GUI consent flow'
        real_release_key           = 'not requested, not present, not used'
        production_release         = 'not tested here; separate production lane'
        publishable                = $false
    }
}
try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }

if ($env:GITHUB_STEP_SUMMARY) {
    try {
        $lines = @(
            '### Clipper hosted compact acceptance',
            '',
            ('- run: `' + $LaneId + '`'),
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
