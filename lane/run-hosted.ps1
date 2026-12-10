# run-hosted.ps1 - GitHub-hosted Windows 0.9.11 production compact lane.
# External QA only. Real signed prepublication assets, no token in this job.
#
# Caller supplies:
#   -LaneRoot   under $env:RUNNER_TEMP (assets and detail live below it)
#   -AssetsDir  the verified public baseline + private signed candidate files
#   -ExpectedSha exact QA branch commit from the workflow identity file
#   -ExpectedBase 309de5d... (published 0.9.10 source)

param(
    [Parameter(Mandatory = $true)][string]$LaneRoot,
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [Parameter(Mandatory = $true)][string]$ExpectedSha,
    [Parameter(Mandatory = $true)][string]$ExpectedBase,
    [string]$LaneId = 'clipper-0.9.11-production-compact'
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

foreach ($lib in @('common.ps1', 'verify.ps1', 'phases.ps1')) {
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
$script:AssetPreflight = $null
$script:PinsPath = Join-Path $PSScriptRoot '..\pins.json'
$script:LanePy = Join-Path $PSScriptRoot 'py'

Initialize-Output -RunId $LaneId
try { Start-Transcript -Path (Join-Path $detail 'transcript.txt') -Force | Out-Null } catch { }
Write-Log ('=== 0.9.11 production compact acceptance ' + $LaneId + ' ===')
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
    if ($env:GITHUB_REF -ne 'refs/heads/qa/0.9.11-production-compact-20261210') { [void]$fail.Add('ref is not the production QA branch') }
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

    return [pscustomobject]@{ ok = ($fail.Count -eq 0); failures = @($fail); warnings = @($warn) }
}

$gate = Invoke-HostedGate -Lane $lane -Expected $ExpectedSha -Base $ExpectedBase
if (-not $gate.ok) {
    Write-Log ('HOSTED GATE REFUSED: ' + ($gate.failures -join ' | '))
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; refused = $true; outcome = 'refused'; gate = $gate; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 90
}

$script:Pins = Read-Json $script:PinsPath
if (-not $script:Pins) {
    Write-Log 'pins.json missing or unreadable'
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_config'; detail = 'pins.json'; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}
$script:Expected = Read-Json (Join-Path $PSScriptRoot 'expectations.json')
if (-not $script:Expected) {
    Write-Log 'expectations.json missing or unreadable'
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_config'; detail = 'expectations.json'; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}
. (Join-Path $PSScriptRoot 'lib\verify.ps1')
$ph = Test-PinsPlaceholders $script:Pins
if (-not $ph.ok) {
    Write-Log ('pins placeholders remain: ' + ($ph.problems -join ' | '))
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_pins'; problems = @($ph.problems); finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}
if (([string]$script:Pins.candidate.commit -ne [string]$script:Pins.expected.candidate_commit) -or ([string]$script:Pins.draft.target_commitish -ne [string]$script:Pins.expected.candidate_commit)) {
    Write-Log 'pins candidate commit fields disagree'
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_pins'; detail = 'candidate commit fields disagree'; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}
if (([string]$script:Pins.expected.candidate_commit -ne '562ec69b71faf1b2470004a7b611169d122cef71') -or ([string]$script:Pins.expected.branch_base_commit -ne '562ec69b71faf1b2470004a7b611169d122cef71') -or ([string]$script:Pins.expected.baseline_commit -ne '309de5d655b2f286d57aca9c5f71a85a5069f78b')) {
    Write-Log 'pins expected commits do not match the frozen lane'
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_pins'; detail = 'expected commit mismatch'; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}

$python = $null
foreach ($name in @('python', 'python3', 'py')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source; break }
}
if (-not $python) {
    Write-Log 'python not found'
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_python'; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}
$script:Python = $python

. (Join-Path $PSScriptRoot 'lib\verify.ps1')
. (Join-Path $PSScriptRoot 'lib\phases.ps1')
Set-HarnessPaths

# Asset preflight in a separate PowerShell process so its report is clean.
$report = Join-Path $detail 'asset-verify.json'
$shell = $null
foreach ($name in @('pwsh', 'powershell')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $shell = $cmd.Source; break }
}
if (-not $shell) { $shell = (Get-Process -Id $PID).Path }
$varg = '-NoLogo -NoProfile -NonInteractive -File "{0}" -AssetsDir "{1}" -PinsPath "{2}" -ReportPath "{3}"' -f (Join-Path $PSScriptRoot 'verify-assets.ps1'), $assets, $script:PinsPath, $report
$vr = Invoke-Bounded -File $shell -ArgStr $varg -TimeoutSec 1200 -KillOnTimeout
$script:AssetPreflight = Read-Json $report
if (-not $script:AssetPreflight) {
    $script:AssetPreflight = [pscustomobject]@{ ok = $false; failures = @('asset preflight produced no report: ' + $vr.stdout + ' ' + $vr.stderr) }
}
if (-not $script:AssetPreflight.ok) {
    Write-Log 'ASSET PREFLIGHT REFUSED'
    $summary = [ordered]@{ run_id = $LaneId; hosted = $true; outcome = 'blocked_on_assets'; asset_preflight = $script:AssetPreflight; finished = (Now-Utc) }
    try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }
    try { Stop-Transcript | Out-Null } catch { }
    exit 3
}

$phaseList = @(
    @{ id = 'P0-assets';                 fn = { Phase-P0-Assets } },
    @{ id = 'P1-baseline-install';       fn = { Phase-P1-BaselineInstall } },
    @{ id = 'P2-provisioned';            fn = { Phase-P2-Provisioned } },
    @{ id = 'P3-sentinels';              fn = { Phase-P3-Sentinels } },
    @{ id = 'P4-eligible-plan-bytes';    fn = { Phase-P4-EligiblePlanBytes } },
    @{ id = 'P4a-loopback-packaged';      fn = { Phase-P4a-LoopbackAndPackaged } },
    @{ id = 'P4b-live-offer';            fn = { Phase-P4b-LiveOffer } },
    @{ id = 'P5-cp1-injected';           fn = { Phase-P5-CP1 } },
    @{ id = 'P6-cp2-injected';           fn = { Phase-P6-CP2 } },
    @{ id = 'P7-corrupt-base';           fn = { Phase-P7-CorruptBase } },
    @{ id = 'P8-corrupt-payload';        fn = { Phase-P8-CorruptPayload } },
    @{ id = 'P9-corrupt-signed-sums';    fn = { Phase-P9-CorruptSums } },
    @{ id = 'P10-real-apply';            fn = { Phase-P10-RealApply } },
    @{ id = 'P11-uninstall';             fn = { Phase-P11-Uninstall } },
    @{ id = 'P12-reinstall-baseline';    fn = { Phase-P12-ReinstallBaseline } },
    @{ id = 'P13-full-installer-fallback'; fn = { Phase-P13-Fallback } },
    @{ id = 'P14-uninstall-after-fallback'; fn = { Phase-P14-Uninstall2 } }
)

$watchdog = $null
$watchdogLog = Join-Path $detail 'watchdog.log'
try {
    $watchdogScript = Join-Path $PSScriptRoot 'tools\watchdog.ps1'
    $watchdogArg = '-NoLogo -NoProfile -NonInteractive -File "{0}" -ParentPid {1} -Minutes 40 -Marker "{2}"' -f $watchdogScript, $PID, (Join-Path $detail 'HUNG.json')
    $watchdog = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList $watchdogArg -PassThru -NoNewWindow -RedirectStandardOutput $watchdogLog -RedirectStandardError ($watchdogLog + '.err')
    Write-Log 'watchdog started (40 min bounded run)'
} catch {
    Write-Log ('watchdog start failed: ' + $_.Exception.Message)
}

try {
    foreach ($item in $phaseList) {
        $sw = [Diagnostics.Stopwatch]::StartNew()
        Write-Log ('--- ' + $item.id + ' ---')
        try { & $item.fn | Out-Null } catch { Add-Result $item.id 'phase' 'FAIL' ('unhandled: ' + $_.Exception.Message) }
        $sw.Stop()
        Add-Result $item.id '_duration' 'INFO' ([math]::Round($sw.Elapsed.TotalSeconds, 1))
    }
} finally {
    # Always revert the runner-only hosts/cert trust, even after a failed phase.
    try { Stop-LoopbackFixture } catch { }
    if ($watchdog -and -not $watchdog.HasExited) { try { Stop-Process -Id $watchdog.Id -Force } catch { } }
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
foreach ($item in $phaseList) { $phases[$item.id] = Get-PhaseStatus $item.id }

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
    base_commit = $ExpectedBase
    runner = $env:RUNNER_ENVIRONMENT
    outcome = $outcome
    ok = $ok
    phases = $phases
    failures = @($script:Failures)
    defects = @($script:Defects)
    blocked = @($script:Blocked)
    results_count = $script:Results.Count
    roots_safe = $script:RootsSafe
    byte_measurement = $script:ByteMeasurement
    live_offer_transfer = $script:LiveOfferTransfer
    loopback = [ordered]@{
        used = ($null -ne $script:LoopbackState)
        hosts = @('api.github.com', 'github.com')
        note = 'runner-only TLS/hosts fixture; reverted before summary; production Ed25519 verification unchanged'
    }
    pins = [ordered]@{
        baseline_version = $script:Pins.baseline.version
        candidate_version = $script:Pins.candidate.version
        baseline_installer_sha256 = $script:Pins.baseline.installer.sha256
        payload_sha256 = $script:Pins.candidate.payload.sha256
        envelope_sha256 = $script:Pins.candidate.envelope.sha256
        checksums_sha256 = $script:Pins.candidate.checksums.sha256
        signature_sha256 = $script:Pins.candidate.signature.sha256
        fallback_installer_sha256 = $script:Pins.candidate.installer.sha256
        pinned_public_key = $script:Pins.pinned_public_key
    }
    asset_hashes = $script:AssetPreflight.evidence.hashes
    asset_preflight = $script:AssetPreflight
    paths = [ordered]@{ install = $script:Install; transaction = $script:Txn; launcher = $script:StableDir; work = $script:WorkDir; detail = $detail }
    authoritative = @('P4-eligible-plan-bytes', 'P4b-live-offer', 'P5-cp1-injected', 'P6-cp2-injected', 'P7-corrupt-base', 'P8-corrupt-payload', 'P9-corrupt-signed-sums', 'P10-real-apply', 'P13-full-installer-fallback')
    supporting = @('P0-assets', 'P1-baseline-install', 'P2-provisioned', 'P3-sentinels', 'P4a-loopback-packaged', 'P11-uninstall', 'P12-reinstall-baseline', 'P14-uninstall-after-fallback')
    non_claims = [ordered]@{
        in_app_update_consent_flow = 'not exercised; the hosted lane has no GUI consent flow'
        live_draft_discovery = 'not possible; the product refuses drafts/prereleases, so private fixture metadata is used'
        real_release_key = 'not requested, not present, not used; the signing custodian signs offline'
        production_release = 'not published by this lane'
        publishable = $false
    }
}
try { Write-Json (Join-Path $detail 'summary.json') $summary } catch { }

if ($env:GITHUB_STEP_SUMMARY) {
    try {
        $lines = @(
            '### Clipper 0.9.11 production compact acceptance',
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
        if ($script:ByteMeasurement) {
            $lines += ''
            $lines += ('- payload zip: ' + $script:ByteMeasurement.payload_only + ' B')
            $lines += ('- metadata: ' + $script:ByteMeasurement.metadata + ' B')
            $lines += ('- compact total: ' + $script:ByteMeasurement.compact_total + ' B')
            $lines += ('- full installer: ' + $script:ByteMeasurement.full_installer + ' B')
            $lines += ('- saving: ' + $script:ByteMeasurement.saving_percent + '%')
        }
        Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value ($lines -join "`n")
    } catch { }
}

Write-Log ('=== done: outcome=' + $outcome + ' ok=' + $ok + ' failures=' + $script:Failures.Count + ' blocked=' + $script:Blocked.Count + ' ===')
try { Stop-Transcript | Out-Null } catch { }
if ($ok) { exit 0 } else { exit 1 }



