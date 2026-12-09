# run-preflight.ps1 - narrow hosted Windows preflight for the 0.9.11 lane.
# Proves runner rights/cleanup and that the packaged 0.9.10 Qt app hits a
# same-version loopback response with authenticated TLS. No signed candidate,
# no upgrade, no host reads/installs.

param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][string]$LaneRoot,
    [Parameter(Mandatory = $true)][string]$ExpectedSha,
    [Parameter(Mandatory = $true)][string]$ExpectedBase,
    [string]$PinsPath = (Join-Path $PSScriptRoot 'pins.json')
)

$ErrorActionPreference = 'Stop'
$lane = [IO.Path]::GetFullPath($LaneRoot).TrimEnd('\')
$detail = Join-Path $lane 'detail'
New-Item -ItemType Directory -Force -Path $detail | Out-Null
$log = Join-Path $detail 'preflight.log'
$results = New-Object System.Collections.ArrayList
$failures = New-Object System.Collections.ArrayList

function Now { return ([DateTime]::UtcNow.ToString('o')) }
function Write-Log { param([string]$M) $line = "$(Now) $M"; Add-Content -LiteralPath $log -Value $line -Encoding utf8; Write-Host $line }
function Add-Check { param([string]$Name, [bool]$Ok, [string]$Detail = '')
    $status = $(if ($Ok) { 'PASS' } else { 'FAIL' })
    [void]$results.Add([ordered]@{ time = (Now); name = $Name; status = $status; detail = $Detail })
    if (-not $Ok) { [void]$failures.Add($Name + ' ' + $Detail) }
    Write-Log ("CHECK {0} = {1} :: {2}" -f $Name, $status, $Detail)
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
function Invoke-Child {
    param([string]$Script, [string]$ArgStr, [int]$TimeoutSec = 120)
    $shell = $null
    foreach ($name in @('pwsh', 'powershell')) { $cmd = Get-Command $name -ErrorAction SilentlyContinue; if ($cmd) { $shell = $cmd.Source; break } }
    if (-not $shell) { $shell = (Get-Process -Id $PID).Path }
    $o = Join-Path $detail ('child-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.out.txt')
    $e = $o + '.err.txt'
    $arg = '-NoLogo -NoProfile -NonInteractive -File "{0}" {1}' -f $Script, $ArgStr
    $p = Start-Process -FilePath $shell -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e
    $exited = $p.WaitForExit($TimeoutSec * 1000)
    if (-not $exited) { try { $p.Kill() } catch { } }
    $stdout = ''
    if (Test-Path $o) { $stdout = Get-Content -LiteralPath $o -Raw }
    $stderr = ''
    if (Test-Path $e) { $stderr = Get-Content -LiteralPath $e -Raw }
    return [pscustomobject]@{ exit = $(if ($exited) { $p.ExitCode } else { $null }); timed_out = (-not $exited); stdout = $stdout; stderr = $stderr }
}

$pins = Read-Json $PinsPath
if (-not $pins) { Write-Log 'pins missing'; exit 3 }
$script:Ok = $true

# ---------------------------------------------------------------- gate
Add-Check 'gate_actions' ($env:GITHUB_ACTIONS -eq 'true') "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
Add-Check 'gate_runner' ($env:RUNNER_ENVIRONMENT -eq 'github-hosted') "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
Add-Check 'gate_os' ($env:RUNNER_OS -eq 'Windows' -and $env:RUNNER_ARCH -eq 'X64') "os=$env:RUNNER_OS arch=$env:RUNNER_ARCH"
Add-Check 'gate_repo' ($env:GITHUB_REPOSITORY -eq 'hatermedia/clipper') "repo=$env:GITHUB_REPOSITORY"
Add-Check 'gate_ref' ($env:GITHUB_REF -eq 'refs/heads/qa/preflight-0.9.11-loopback') "ref=$env:GITHUB_REF"
Add-Check 'gate_event' ($env:GITHUB_EVENT_NAME -eq 'push') "event=$env:GITHUB_EVENT_NAME"
Add-Check 'gate_sha' ($env:GITHUB_SHA -eq $ExpectedSha) "sha=$env:GITHUB_SHA expected=$ExpectedSha"
Add-Check 'gate_base' ($ExpectedBase -eq '309de5d655b2f286d57aca9c5f71a85a5069f78b') "base=$ExpectedBase"
$temp = [IO.Path]::GetFullPath([string]$env:RUNNER_TEMP).TrimEnd('\')
Add-Check 'gate_lane_under_temp' ($lane.StartsWith($temp + '\', [StringComparison]::OrdinalIgnoreCase)) "lane=$lane"
try { $probe = Join-Path $lane '__write_probe'; [IO.File]::WriteAllText($probe, 'x'); Remove-Item $probe -Force; Add-Check 'gate_writable' $true '' } catch { Add-Check 'gate_writable' $false $_.Exception.Message }
foreach ($key in @('HKCU:\Software\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe')) {
    Add-Check ('gate_clean_' + $key) (-not (Test-Path -LiteralPath $key)) $key
}
Add-Check 'gate_clean_install' (-not (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'Programs\Clipper'))) 'no pre-existing install'
Add-Check 'gate_clean_process' (@(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Clipper' }).Count -eq 0) 'no pre-existing Clipper process'

$installerPath = [IO.Path]::GetFullPath($Installer)
$installerOk = (Test-Path -LiteralPath $installerPath) -and ((Sha256 $installerPath) -eq ([string]$pins.baseline.installer.sha256).ToLowerInvariant()) -and ((Get-Item $installerPath).Length -eq [int64]$pins.baseline.installer.bytes)
Add-Check 'installer_pin' $installerOk "path=$installerPath"

# ---------------------------------------------------------------- install
$version = $null
$app = Join-Path $env:LOCALAPPDATA 'Programs\Clipper\Clipper.exe'
$loopbackState = Join-Path $detail 'loopback'
$loopbackStarted = $false
$oldPlatform = [string]$env:QT_QPA_PLATFORM
$savedEnv = @(
    @{ name = 'NO_PROXY'; value = [string]$env:NO_PROXY },
    @{ name = 'HTTPS_PROXY'; value = [string]$env:HTTPS_PROXY },
    @{ name = 'HTTP_PROXY'; value = [string]$env:HTTP_PROXY },
    @{ name = 'ALL_PROXY'; value = [string]$env:ALL_PROXY },
    @{ name = 'SSL_CERT_FILE'; value = [string]$env:SSL_CERT_FILE },
    @{ name = 'REQUESTS_CA_BUNDLE'; value = [string]$env:REQUESTS_CA_BUNDLE }
)
try {
    if ($installerOk) {
        $p = Start-Process -FilePath $installerPath -ArgumentList '/S' -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $detail 'install.out.txt') -RedirectStandardError (Join-Path $detail 'install.err.txt')
        $exited = $p.WaitForExit(900000)
        Add-Check 'install_exit' ($exited -and $p.ExitCode -eq 0) "exit=$($p.ExitCode) timed_out=$(-not $exited)"
        Stop-Clipper
    } else {
        Add-Check 'install_exit' $false 'installer pin failed; not executed'
    }

    $bi = Join-Path $env:LOCALAPPDATA 'Programs\Clipper\BUILD_INFO.txt'
    if (Test-Path -LiteralPath $bi) { $first = Get-Content -LiteralPath $bi -TotalCount 1; if ($first -match '^Clipper\s+(\S+)') { $version = $matches[1] } }
    $reg = ''
    try { $reg = [string](Get-ItemProperty -LiteralPath 'HKCU:\Software\Clipper' -Name 'Version' -ErrorAction Stop).Version } catch { }
    Add-Check 'installed_version' ($version -eq '0.9.10' -and $reg -eq '0.9.10') "BUILD_INFO=$version registry=$reg"
    Add-Check 'app_present' (Test-Path -LiteralPath $app) $app
    Add-Check 'launcher_present' (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'Programs\ClipperLauncher\ClipperLauncher.exe')) 'stable launcher'
    if (Test-Path -LiteralPath $app) {
        $s = Start-Process -FilePath $app -ArgumentList '--smoke-test' -PassThru -NoNewWindow -Wait -RedirectStandardOutput (Join-Path $detail 'smoke.out.txt') -RedirectStandardError (Join-Path $detail 'smoke.err.txt')
        Add-Check 'app_smoke' ($s.ExitCode -eq 0) "exit=$($s.ExitCode)"
        Stop-Clipper
    }

    # ------------------------------------------------------------ probe
    $startScript = Join-Path $PSScriptRoot 'start-preflight.ps1'
    $start = Invoke-Child -Script $startScript -ArgStr ('-StateDir "{0}"' -f $loopbackState) -TimeoutSec 120
    $state = Read-Json (Join-Path $loopbackState 'loopback-state.json')
    $loopbackStarted = ($state -and [int]$state.pid -gt 0 -and (Test-Path ([string]$state.ready_file)))
    Add-Check 'loopback_start' $loopbackStarted ("exit=$($start.exit) " + $start.stderr)
    if ($loopbackStarted) {
        $env:NO_PROXY = 'api.github.com,github.com'
        foreach ($name in @('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY')) { Remove-Item ('Env:' + $name) -ErrorAction SilentlyContinue }
        if ($state.ca_pem) { $env:SSL_CERT_FILE = [string]$state.ca_pem; $env:REQUESTS_CA_BUNDLE = [string]$state.ca_pem }
        $env:QT_QPA_PLATFORM = 'offscreen'
        Remove-Item -LiteralPath (Join-Path $env:LOCALAPPDATA 'Clipper\update-state.json') -Force -ErrorAction SilentlyContinue
        $appOut = Join-Path $detail 'packaged-probe.out.txt'
        $appErr = Join-Path $detail 'packaged-probe.err.txt'
        $appProc = Start-Process -FilePath $app -ArgumentList @() -PassThru -NoNewWindow -RedirectStandardOutput $appOut -RedirectStandardError $appErr
        Start-Sleep -Seconds 20
        if ($appProc -and -not $appProc.HasExited) { try { Stop-Process -Id $appProc.Id -Force } catch { } }
        Stop-Clipper
    }

    $accessPath = Join-Path $loopbackState 'loopback-access.jsonl'
    $entries = @()
    if (Test-Path -LiteralPath $accessPath) {
        foreach ($line in @(Get-Content -LiteralPath $accessPath)) { $t = $line.Trim(); if ($t) { try { $entries += ($t | ConvertFrom-Json) } catch { } } }
    }
    $latest = @($entries | Where-Object { $_.host -eq 'api.github.com' -and $_.path -eq '/repos/hatermedia/clipper/releases/latest' -and [int]$_.status -eq 200 })
    $tag = @($entries | Where-Object { $_.host -eq 'api.github.com' -and $_.path -eq '/repos/hatermedia/clipper/releases/tags/v0.9.10' -and [int]$_.status -eq 200 })
    $assetReq = @($entries | Where-Object { $_.asset })
    $unexpected = @($entries | Where-Object { -not (($_.host -eq 'api.github.com' -and ($_.path -eq '/repos/hatermedia/clipper/releases/latest' -or $_.path -eq '/repos/hatermedia/clipper/releases/tags/v0.9.10') -and [int]$_.status -eq 200)) })
    $latestBytes = [int64]0; foreach ($e in $latest) { $latestBytes += [int64]$e.bytes_sent }
    Add-Check 'discovery_latest_hit' ($latest.Count -ge 1) ("count={0} bytes={1}" -f $latest.Count, $latestBytes)
    Add-Check 'discovery_tls_200' ($latestBytes -gt 0) 'authenticated TLS response body was served'
    Add-Check 'discovery_no_asset_requests' ($assetReq.Count -eq 0) "assets=$($assetReq.Count)"
    Add-Check 'discovery_no_unexpected_routes' ($unexpected.Count -eq 0) ("unexpected=" + (($unexpected | ForEach-Object { $_.host + $_.path + ':' + $_.status }) -join ','))
    Add-Check 'discovery_tag_optional' $true ("tag_requests={0} (same-version check may not need it)" -f $tag.Count)
} catch {
    Add-Check 'unhandled' $false $_.Exception.Message
} finally {
    Stop-Clipper
    $stopScript = Join-Path $PSScriptRoot 'stop-preflight.ps1'
    if (Test-Path -LiteralPath (Join-Path $loopbackState 'loopback-state.json')) {
        $stop = Invoke-Child -Script $stopScript -ArgStr ('-StateDir "{0}"' -f $loopbackState) -TimeoutSec 120
        $cleanup = Read-Json (Join-Path $loopbackState 'cleanup.json')
        Add-Check 'cleanup' ($cleanup -and [bool]$cleanup.ok) ("stopped={0} hosts={1} ca={2} leaf={3}" -f $(if ($cleanup) { $cleanup.stopped } else { 'n/a' }), $(if ($cleanup) { $cleanup.hosts_restored } else { 'n/a' }), $(if ($cleanup) { $cleanup.ca_removed } else { 'n/a' }), $(if ($cleanup) { $cleanup.leaf_removed } else { 'n/a' }))
    } else {
        Add-Check 'cleanup' $true 'no loopback state'
    }
    Add-Check 'no_clipper_process' (@(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Clipper' }).Count -eq 0) 'no Clipper process after cleanup'
    if ($oldPlatform) { $env:QT_QPA_PLATFORM = $oldPlatform } else { Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue }
    foreach ($entry in $savedEnv) { if ($entry.value) { Set-Item -Path ('Env:' + $entry.name) -Value $entry.value } else { Remove-Item ('Env:' + $entry.name) -ErrorAction SilentlyContinue } }
}

$ok = ($failures.Count -eq 0)
$summary = [ordered]@{
    run_id = 'clipper-0.9.11-loopback-preflight'
    hosted = $true
    repository = $env:GITHUB_REPOSITORY
    ref = $env:GITHUB_REF
    sha = $env:GITHUB_SHA
    base_commit = $ExpectedBase
    installer_sha256 = $(if (Test-Path -LiteralPath $installerPath) { Sha256 $installerPath } else { '' })
    installed_version = $version
    ok = $ok
    failures = @($failures)
    checks = @($results)
    access_log = (Join-Path $loopbackState 'loopback-access.jsonl')
    cleanup = (Read-Json (Join-Path $loopbackState 'cleanup.json'))
    finished = (Now)
}
$summary | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $detail 'summary.json') -Encoding utf8
$summary.results | Out-Null
Write-Log ("done ok=$ok failures=$($failures.Count)")
if ($env:GITHUB_STEP_SUMMARY) {
    $lines = @('### Clipper 0.9.11 loopback preflight', '', ('- ok: **' + $ok + '**'), ('- installer: `' + $summary.installer_sha256 + '`'), ('- installed: `' + $version + '`'), ('- failures: ' + $failures.Count))
    Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value ($lines -join "`n")
}
if ($ok) { exit 0 } else { exit 1 }
