#requires -Version 5.1
<#
.SYNOPSIS
    Hosted Windows visual/behavior acceptance for Clipper's attended Setup
    progress handshake and blocked-launcher feedback.

.DESCRIPTION
    Runs only inside a GitHub-hosted Windows acceptance job that received the
    candidate, its versioned signed checksums, and a validated fetch provenance
    as artifacts. The runtime gate below runs before any local write, directory
    creation, or install:

      * GITHUB_ACTIONS=true and RUNNER_ENVIRONMENT=github-hosted
      * exact hatermedia/clipper QA ref and head
      * fetch provenance: candidate commit ancestry, draft identity, asset
        names/hashes, same workflow run
      * no GH credentials or checkout in the accept stage
      * RUNNER_TEMP/out path containment with no reparse points
      * pristine per-user profile

    Then, still before writing, the candidate (and 0.9.10 comparison) installers
    must match their exact pinned SHA-256 and the versioned signed SHA256SUMS
    must verify against the pinned Ed25519 release key (source anchor), with the
    exact installer digest present. Authenticode is recorded only, never
    required: Clipper releases are Ed25519-signed, not Authenticode-signed.

    Observed evidence is required for a pass: the Setup PID's progress window and
    the exit-4 dialog must be enumerated, their text/accessibility captured, and
    a non-blank window capture saved before dismissal. Missing visible windows,
    missing dialogs, or blank captures fail the visual gate.

.PARAMETER Setup
    Candidate installer named ClipperSetup-<version>.exe (>= 0.9.11).

.PARAMETER ExpectedSha256
    Required exact SHA-256 of the candidate (pinned by the workflow).

.PARAMETER OldSetup
    Optional 0.9.10 installer for before-semantics; requires
    -OldExpectedSha256 and its signed checksums.

.PARAMETER ProvenancePath
    JSON emitted by the validated fetch job (draft identity, asset names/hashes,
    candidate ancestry).

.PARAMETER ChecksumsPath / ChecksumsSignaturePath
    Versioned SHA256SUMS-<version>.txt and its detached .sig from the same draft.

.PARAMETER ExpectedPublicKey
    Pinned production Ed25519 public key; must also appear in the source
    UPDATE_PUBLIC_KEYS anchor.

.PARAMETER SourceRoot
    QA scripts bundle root containing src\ and packaging\ (from the QA branch).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Setup,
    [Parameter(Mandatory = $true)][string]$ExpectedSha256,
    [string]$OldSetup = '',
    [string]$OldExpectedSha256 = '',
    [Parameter(Mandatory = $true)][string]$ProvenancePath,
    [Parameter(Mandatory = $true)][string]$ChecksumsPath,
    [Parameter(Mandatory = $true)][string]$ChecksumsSignaturePath,
    [string]$OldChecksumsPath = '',
    [string]$OldChecksumsSignaturePath = '',
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$ExpectedRef,
    [Parameter(Mandatory = $true)][string]$ExpectedCandidateCommit,
    [Parameter(Mandatory = $true)][string]$ExpectedDraftReleaseId,
    [string]$ExpectedRepository = 'hatermedia/clipper',
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [string]$OutRoot = '',
    [ValidateSet('Auto', 'InteractiveDesktop', 'PrivateDesktop')]
    [string]$DesktopMode = 'Auto',
    [int]$TimeoutSeconds = 900,
    [int]$HelperTimeoutSeconds = 300,
    [switch]$SelfTest
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\Evidence.ps1')
. (Join-Path $PSScriptRoot 'lib\Gate.ps1')

$script:Results = New-Object System.Collections.Generic.List[object]
$script:RequiredFailures = New-Object System.Collections.Generic.List[string]

function Add-Assertion {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][bool]$Ok,
        [string]$Detail = '',
        [bool]$Required = $true
    )
    $script:Results.Add([pscustomobject]@{
        name = $Name
        ok = $Ok
        required = $Required
        detail = $Detail
    })
    if ($Required -and -not $Ok) {
        $script:RequiredFailures.Add("${Name}: $Detail")
    }
    $mark = if ($Ok) { 'PASS' } else { 'FAIL' }
    $kind = if ($Required) { 'required' } else { 'advisory' }
    Write-Host ("[{0}] ({1}) {2} {3}" -f $mark, $kind, $Name, $Detail)
}

function Write-Step {
    param([string]$Text)
    Write-Host ''
    Write-Host "=== $Text ==="
}

function Get-QaNow {
    (Get-Date).ToUniversalTime().ToString('o')
}

function Test-QaPlaceholder {
    param([string]$Value)
    return [string]::IsNullOrWhiteSpace($Value) -or ($Value -match 'REPLACE|PIN_LATER|TODO')
}

function Write-QaFailureEvidence {
    param([string]$Reason)
    if ([string]::IsNullOrWhiteSpace($OutRoot)) { return }
    try {
        New-Item -ItemType Directory -Force -Path $OutRoot | Out-Null
        $payload = [pscustomobject]@{
            harness = 'clipper-0911-progress-qa'
            generated = Get-QaNow
            behavior_status = 'fail'
            visual_status = 'unverified'
            reason = $Reason
            assertions = $script:Results.ToArray()
            required_failures = $script:RequiredFailures.ToArray()
        }
        $payload | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $OutRoot 'evidence.json') -Encoding UTF8
        ($script:Results | ForEach-Object {
            "[{0}] {1} :: {2}" -f $(if ($_.ok) { 'PASS' } else { 'FAIL' }), $_.name, $_.detail
        }) | Set-Content -LiteralPath (Join-Path $OutRoot 'summary.txt') -Encoding UTF8
    } catch {
        Write-Host "Could not write failure evidence: $($_.Exception.Message)"
    }
}

# ------------------------------------------------------------ input validation

$setupPath = (Resolve-Path -LiteralPath $Setup).Path
$setupName = [System.IO.Path]::GetFileName($setupPath)
$nameMatch = [regex]::Match($setupName, '^ClipperSetup-(\d+(?:\.\d+){1,3})\.exe$')
if (-not $nameMatch.Success) {
    throw "Candidate must be named ClipperSetup-<version>.exe; got '$setupName'."
}
$versionText = $nameMatch.Groups[1].Value
$candidateVersion = [version]$versionText
if ($candidateVersion -lt [version]'0.9.11') {
    throw "Candidate $versionText predates the attended handshake (needs >= 0.9.11)."
}

foreach ($required in @(
        $ExpectedSha256, $ExpectedPublicKey, $ExpectedRef,
        $ExpectedCandidateCommit, $ExpectedDraftReleaseId)) {
    if (Test-QaPlaceholder -Value $required) {
        throw "Required acceptance constant is missing or still a placeholder: '$required'."
    }
}
if ($ExpectedPublicKey -cnotmatch '^[0-9a-f]{64}$') {
    throw "ExpectedPublicKey must be 64 lowercase hex characters."
}
if ($ExpectedCandidateCommit -cnotmatch '^[0-9a-f]{40}$') {
    throw "ExpectedCandidateCommit must be a full 40-character commit SHA."
}
if ($ExpectedRef -notlike 'refs/heads/*') {
    throw "ExpectedRef must be the exact fully qualified QA branch ref."
}

$sha = (Get-FileHash -LiteralPath $setupPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($sha -cne $ExpectedSha256.ToLowerInvariant()) {
    throw "Candidate SHA-256 mismatch: expected $ExpectedSha256, got $sha."
}

$oldPath = $null
$oldName = ''
$oldSha = ''
if ($OldSetup) {
    if (Test-QaPlaceholder -Value $OldExpectedSha256) {
        throw 'OldSetup requires -OldExpectedSha256 (exact pinned SHA).'
    }
    if (-not $OldChecksumsPath -or -not $OldChecksumsSignaturePath) {
        throw 'OldSetup requires its versioned signed checksums (paths and signature).'
    }
    $oldPath = (Resolve-Path -LiteralPath $OldSetup).Path
    $oldName = [System.IO.Path]::GetFileName($oldPath)
    $oldMatch = [regex]::Match($oldName, '^ClipperSetup-(\d+(?:\.\d+){1,3})\.exe$')
    if (-not $oldMatch.Success) {
        throw "Old installer must be named ClipperSetup-<version>.exe; got '$oldName'."
    }
    $oldVersion = [version]$oldMatch.Groups[1].Value
    if ($oldVersion -ge [version]'0.9.11') {
        throw "Old installer is $($oldMatch.Groups[1].Value); the before-semantics check needs a pre-0.9.11 build."
    }
    $oldSha = (Get-FileHash -LiteralPath $oldPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($oldSha -cne $OldExpectedSha256.ToLowerInvariant()) {
        throw "Old installer SHA-256 mismatch: expected $OldExpectedSha256, got $oldSha."
    }
}

$provenanceFull = (Resolve-Path -LiteralPath $ProvenancePath).Path
$checksumsFull = (Resolve-Path -LiteralPath $ChecksumsPath).Path
$checksumsSigFull = (Resolve-Path -LiteralPath $ChecksumsSignaturePath).Path
if ([System.IO.Path]::GetFileName($checksumsFull) -cne "SHA256SUMS-$versionText.txt") {
    throw "Versioned checksums must be SHA256SUMS-$versionText.txt; got $([System.IO.Path]::GetFileName($checksumsFull))."
}
if ([System.IO.Path]::GetFileName($checksumsSigFull) -cne ([System.IO.Path]::GetFileName($checksumsFull) + '.sig')) {
    throw 'Checksums signature must be the detached .sig next to the versioned sums.'
}
$oldChecksumsFull = ''
$oldChecksumsSigFull = ''
if ($oldPath) {
    $oldChecksumsFull = (Resolve-Path -LiteralPath $OldChecksumsPath).Path
    $oldChecksumsSigFull = (Resolve-Path -LiteralPath $OldChecksumsSignaturePath).Path
    $oldVersionText = [regex]::Match($oldName, '^ClipperSetup-(.+)\.exe$').Groups[1].Value
    if ([System.IO.Path]::GetFileName($oldChecksumsFull) -cne "SHA256SUMS-$oldVersionText.txt") {
        throw "Old versioned checksums must be SHA256SUMS-$oldVersionText.txt."
    }
}

$installDir = Join-Path $env:LOCALAPPDATA 'Programs\Clipper'
$launcherDir = Join-Path (Split-Path -Parent $installDir) 'ClipperLauncher'
if (-not $env:RUNNER_TEMP) {
    throw 'RUNNER_TEMP is not set; refusing to choose an output root outside the runner temp area.'
}
if (-not $OutRoot) {
    $OutRoot = Join-Path $env:RUNNER_TEMP 'clipper-progress-qa'
}
$outFull = [System.IO.Path]::GetFullPath($OutRoot)
$OutRoot = $outFull
$workRoot = Join-Path $outFull 'work'
$tempRoot = Join-Path $outFull 'temp'

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    throw 'Python is required for the release-sums and helper checks (accept image provides it).'
}
$sourceFull = (Resolve-Path -LiteralPath $SourceRoot).Path
if (-not (Test-Path -LiteralPath (Join-Path $sourceFull 'src\clipper\update.py'))) {
    throw "SourceRoot does not contain src\clipper\update.py: $sourceFull"
}

# ------------------------------------------------------------- runtime gate

Write-Step 'Runtime gate (read-only, before any local write)'
$checksumsSha = (Get-FileHash -LiteralPath $checksumsFull -Algorithm SHA256).Hash.ToLowerInvariant()
$checksumsSigSha = (Get-FileHash -LiteralPath $checksumsSigFull -Algorithm SHA256).Hash.ToLowerInvariant()

$gate = Invoke-QaRuntimeGate `
    -ExpectedRepository $ExpectedRepository `
    -ExpectedRef $ExpectedRef `
    -ExpectedCandidateCommit $ExpectedCandidateCommit `
    -ExpectedDraftReleaseId $ExpectedDraftReleaseId `
    -ProvenancePath $provenanceFull `
    -OutRoot $outFull -WorkRoot $workRoot -TempRoot $tempRoot `
    -SetupName $setupName -SetupSha256 $sha `
    -OldSetupName $oldName -OldSetupSha256 $oldSha `
    -ChecksumsName ([System.IO.Path]::GetFileName($checksumsFull)) `
    -ChecksumsSha256 $checksumsSha `
    -SignatureName ([System.IO.Path]::GetFileName($checksumsSigFull)) `
    -SignatureSha256 $checksumsSigSha `
    -InstallDir $installDir -LauncherDir $launcherDir

foreach ($check in @($gate.checks)) {
    Add-Assertion -Name $check.name -Ok ([bool]$check.ok) -Detail ([string]$check.detail)
}
$gateOk = -not ($script:RequiredFailures.Count -gt 0)
if (-not $gateOk) {
    Write-Step 'Gate refused the accept stage'
    if (($gate.checks | Where-Object { $_.name -eq 'gate_out_containment' -and $_.ok }).Count -gt 0) {
        Write-QaFailureEvidence -Reason 'runtime gate failed; no install or harness write was attempted'
    }
    Write-Host 'Acceptance aborted before any local write.'
    exit 2
}

# ------------------------------------------- signed sums + pinned key (still read-only)

Write-Step 'Versioned Ed25519 checksums (read-only, pinned key)'
$env:PYTHONDONTWRITEBYTECODE = '1'
$sumsVerifier = Join-Path $PSScriptRoot 'verify_release_sums.py'
$sumsRaw = & $python.Source -B $sumsVerifier `
    --source $sourceFull `
    --sums $checksumsFull `
    --signature $checksumsSigFull `
    --asset $setupName `
    --sha256 $sha `
    --public-key $ExpectedPublicKey 2>&1
$sumsExit = $LASTEXITCODE
$sumsReport = $null
if ($sumsExit -eq 0) {
    try { $sumsReport = ($sumsRaw -join "`n") | ConvertFrom-Json } catch { }
}
Add-Assertion -Name 'sums_candidate_valid' `
    -Ok ($sumsExit -eq 0 -and $null -ne $sumsReport -and $sumsReport.ok -eq $true) `
    -Detail ("exit={0}; {1}" -f $sumsExit, (($sumsRaw -join ' ').Trim()))
if ($sumsReport) {
    foreach ($check in @($sumsReport.checks)) {
        Add-Assertion -Name ("sums_candidate_" + $check.name) -Ok ([bool]$check.ok) -Detail ([string]$check.detail)
    }
}

$oldSumsReport = $null
if ($oldPath) {
    $oldRaw = & $python.Source -B $sumsVerifier `
        --source $sourceFull `
        --sums $oldChecksumsFull `
        --signature $oldChecksumsSigFull `
        --asset $oldName `
        --sha256 $oldSha `
        --public-key $ExpectedPublicKey 2>&1
    $oldExit = $LASTEXITCODE
    if ($oldExit -eq 0) {
        try { $oldSumsReport = ($oldRaw -join "`n") | ConvertFrom-Json } catch { }
    }
    Add-Assertion -Name 'sums_old_valid' `
        -Ok ($oldExit -eq 0 -and $null -ne $oldSumsReport -and $oldSumsReport.ok -eq $true) `
        -Detail ("exit={0}; {1}" -f $oldExit, (($oldRaw -join ' ').Trim()))
}
$sumsOk = -not ($script:RequiredFailures.Count -gt 0)
if (-not $sumsOk) {
    Write-Step 'Signed checksums refused'
    Write-QaFailureEvidence -Reason 'versioned signed checksums did not verify against the pinned key'
    exit 2
}

# ------------------------------------------------------ local setup (only now)

Write-Step 'Local workspace'
New-Item -ItemType Directory -Force -Path $outFull, $workRoot, $tempRoot | Out-Null
$shotRoot = Join-Path $outFull 'screenshots'
New-Item -ItemType Directory -Force -Path $shotRoot | Out-Null
$env:TEMP = $tempRoot
$env:TMP = $tempRoot

$updateWork = Join-Path $tempRoot 'clipper-update-qa'
New-Item -ItemType Directory -Force -Path $updateWork | Out-Null
$workSetup = Join-Path $updateWork $setupName
Copy-Item -LiteralPath $setupPath -Destination $workSetup -Force
if ((Get-FileHash -LiteralPath $workSetup -Algorithm SHA256).Hash.ToLowerInvariant() -cne $sha) {
    throw 'Work copy hash differs from the candidate.'
}
$workOld = $null
if ($oldPath) {
    $workOld = Join-Path $updateWork $oldName
    Copy-Item -LiteralPath $oldPath -Destination $workOld -Force
    if ((Get-FileHash -LiteralPath $workOld -Algorithm SHA256).Hash.ToLowerInvariant() -cne $oldSha) {
        throw 'Old installer work copy hash differs from the pinned value.'
    }
}

$authenticode = Get-AuthenticodeSignature -FilePath $setupPath
Add-Assertion -Name 'authenticode_informational' -Ok $true -Required $false `
    -Detail ("Clipper releases use Ed25519 checksums; Authenticode status={0} subject={1}" -f $authenticode.Status, $authenticode.SignerCertificate.Subject)

if ($SelfTest) {
    Initialize-QaNative
    $null = [ClipperQa.Native]::Snapshot([IntPtr]::Zero, 0)
    $selfTest = [pscustomobject]@{
        self_test = 'pass'
        generated = Get-QaNow
        gate = 'pass'
        sums = 'pass'
        candidate = $workSetup
        sha256 = $sha
        version = $versionText
        out_root = $outFull
    }
    $selfTest | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $outFull 'self-test.json') -Encoding UTF8
    Write-Host 'self-test passed: gate, signed sums, native helpers, candidate copy.'
    exit 0
}

# ---------------------------------------------------------------- evidence utils

function Get-QaInstallState {
    $entryList = @()
    if (Test-Path -LiteralPath $launcherDir) {
        $entryList = @(Get-ChildItem -LiteralPath $launcherDir -Force | Sort-Object Name | ForEach-Object {
            $hash = if ($_.PSIsContainer) { 'dir' } else { (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
            [pscustomobject]@{ name = $_.Name; hash = $hash }
        })
    }
    $registry = $null
    try {
        $values = Get-ItemProperty -Path 'HKCU:\Software\Clipper' -ErrorAction Stop
        $registry = [pscustomobject]@{
            install_dir = [string]$values.InstallDir
            version = [string]$values.Version
            stable_launcher_dir = [string]$values.StableLauncherDir
        }
    } catch {
    }
    [pscustomobject]@{
        install_dir = $installDir
        install_dir_exists = [bool](Test-Path -LiteralPath $installDir)
        app_exe_exists = [bool](Test-Path -LiteralPath (Join-Path $installDir 'Clipper.exe'))
        launcher_dir = $launcherDir
        launcher_dir_exists = [bool](Test-Path -LiteralPath $launcherDir)
        launcher_entries = $entryList
        registry = $registry
    }
}

function Test-QaStateEqual {
    param($Before, $After)
    (ConvertTo-Json -InputObject $Before -Depth 8 -Compress) -eq (ConvertTo-Json -InputObject $After -Depth 8 -Compress)
}

function Format-QaStateDiff {
    param($Before, $After)
    "before=$((ConvertTo-Json -InputObject $Before -Depth 8 -Compress)) after=$((ConvertTo-Json -InputObject $After -Depth 8 -Compress))"
}

function Invoke-QaRun {
    param(
        [Parameter(Mandatory = $true)][string]$Scenario,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string]$Arguments = '',
        [IntPtr]$Desktop = [IntPtr]::Zero,
        [string]$DesktopName = '',
        [int]$Timeout = 900,
        [string]$DismissMarker = '',
        [switch]$AllowDismiss,
        [switch]$DismissCompletion
    )
    $shotDir = Join-Path $shotRoot $Scenario
    New-Item -ItemType Directory -Force -Path $shotDir | Out-Null
    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    $launch = [ClipperQa.Native]::Launch($FilePath, $Arguments, $DesktopName, (Split-Path -Parent $FilePath))
    $runPid = [int]$launch.Pid
    $windows = New-Object System.Collections.Generic.List[object]
    $windowObjects = @{}
    $retriedShots = @{}
    $seen = @{}
    $dismissed = New-Object System.Collections.Generic.List[object]
    $markerDismissed = $false
    $deadline = (Get-Date).AddSeconds($Timeout)
    while ((Get-Date) -lt $deadline) {
        if ([ClipperQa.Native]::HasExited($launch.Handle)) { break }
        foreach ($snap in @(Get-QaWindows -Desktop $Desktop -ProcessId $runPid)) {
            $key = [string]$snap.Hwnd
            if (-not $seen.ContainsKey($key)) {
                $seen[$key] = $true
                Start-Sleep -Milliseconds 180
                $shotPath = Join-Path $shotDir ("w{0}.png" -f $snap.Hwnd)
                $shot = Save-QaShot -Hwnd $snap.Hwnd -Path $shotPath
                $window = [pscustomobject]@{
                    scenario = $Scenario
                    hwnd = $snap.Hwnd
                    pid = $snap.Pid
                    class = $snap.ClassName
                    title = $snap.Title
                    visible = $snap.Visible
                    rect = @($snap.Left, $snap.Top, $snap.Right, $snap.Bottom)
                    texts = @($snap.Texts)
                    child_classes = @($snap.ChildClasses)
                    uia = @(Get-QaUia -Hwnd $snap.Hwnd)
                    screenshot = $shot
                    observed_ms = $stopwatch.ElapsedMilliseconds
                }
                $windows.Add($window)
                $windowObjects[$key] = $window
                if (-not ($shot.saved -and $shot.non_blank)) {
                    # First paint can race PrintWindow; retry once while it lives.
                    $retriedShots[$key] = $false
                }
            } elseif (
                $retriedShots.ContainsKey($key) -and
                (-not $retriedShots[$key]) -and
                (($stopwatch.ElapsedMilliseconds - $windowObjects[$key].observed_ms) -ge 700)
            ) {
                $again = Save-QaShot -Hwnd $snap.Hwnd -Path (Join-Path $shotDir ("w{0}.png" -f $snap.Hwnd))
                if ($again.saved -and $again.non_blank) {
                    $windowObjects[$key].screenshot = $again
                }
                $retriedShots[$key] = $true
            }
            $joined = (@($snap.Texts) -join "`n")
            if ($AllowDismiss -and $DismissMarker) {
                $shotReady = [bool]($windowObjects[$key].screenshot -and $windowObjects[$key].screenshot.non_blank)
                $retryDone = $retriedShots.ContainsKey($key) -and $retriedShots[$key]
                if ($snap.ClassName -eq '#32770' -and $joined -like "*$DismissMarker*" -and ($shotReady -or $retryDone)) {
                    $already = $dismissed | Where-Object { $_.hwnd -eq $snap.Hwnd }
                    if (-not $already) {
                        $method = Close-QaDialog -Hwnd $snap.Hwnd
                        if ($method -ne 'unresolved') {
                            $dismissed.Add([pscustomobject]@{
                                hwnd = $snap.Hwnd
                                method = $method
                                kind = 'dialog'
                                at_ms = $stopwatch.ElapsedMilliseconds
                            })
                            $markerDismissed = $true
                        }
                    }
                }
            }
            if ($DismissCompletion -and $markerDismissed -and $snap.ClassName -eq '#32770' -and $joined -notlike "*$DismissMarker*") {
                # NSIS leaves an aborted instfiles page up after the refusal dialog.
                # A user clicks its Close button; record that click explicitly.
                $already = $dismissed | Where-Object { $_.hwnd -eq $snap.Hwnd }
                if (-not $already) {
                    $method = Close-QaDialog -Hwnd $snap.Hwnd
                    if ($method -ne 'unresolved') {
                        $dismissed.Add([pscustomobject]@{
                            hwnd = $snap.Hwnd
                            method = $method
                            kind = 'completion'
                            at_ms = $stopwatch.ElapsedMilliseconds
                        })
                    }
                }
            }
        }
        Start-Sleep -Milliseconds 90
    }
    $timedOut = -not [ClipperQa.Native]::HasExited($launch.Handle)
    if ($timedOut) {
        foreach ($snap in @(Get-QaWindows -Desktop $Desktop -ProcessId $runPid)) {
            $null = Close-QaDialog -Hwnd $snap.Hwnd
        }
        Start-Sleep -Milliseconds 400
        if (-not [ClipperQa.Native]::HasExited($launch.Handle)) {
            try { Stop-Process -Id $runPid -Force -ErrorAction Stop } catch { }
        }
    }
    $exitCode = $null
    try { $exitCode = [ClipperQa.Native]::ExitCode($launch.Handle) } catch { }
    $duration = $stopwatch.ElapsedMilliseconds
    try { $null = [ClipperQa.Native]::CloseHandle($launch.Handle) } catch { }
    [pscustomobject]@{
        scenario = $Scenario
        method = 'direct CreateProcess'
        arguments = $Arguments
        pid = $runPid
        exit_code = $exitCode
        timed_out = $timedOut
        duration_ms = $duration
        windows = $windows.ToArray()
        dismissed = $dismissed.ToArray()
    }
}

function Wait-QaHelperRun {
    param(
        [Parameter(Mandatory = $true)][string]$Scenario,
        [Parameter(Mandatory = $true)][string]$ProcessName,
        [IntPtr]$Desktop = [IntPtr]::Zero,
        [int]$Timeout = 300,
        [string]$DismissMarker = ''
    )
    $shotDir = Join-Path $shotRoot $Scenario
    New-Item -ItemType Directory -Force -Path $shotDir | Out-Null
    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    $deadline = (Get-Date).AddSeconds(120)
    $process = $null
    while ((Get-Date) -lt $deadline) {
        $process = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($process) { break }
        Start-Sleep -Milliseconds 200
    }
    if (-not $process) {
        Add-Assertion -Name 'helper_setup_process_started' -Ok $false -Detail "no $ProcessName process appeared within 120s"
        return [pscustomobject]@{
            scenario = $Scenario
            method = 'source helper (ShellExecute)'
            exit_code = $null
            timed_out = $true
            duration_ms = $stopwatch.ElapsedMilliseconds
            windows = @()
            dismissed = @()
            process_seen = $false
        }
    }
    Add-Assertion -Name 'helper_setup_process_started' -Ok $true -Detail "pid=$($process.Id)"
    $runPid = [int]$process.Id
    $windows = New-Object System.Collections.Generic.List[object]
    $seen = @{}
    $dismissed = New-Object System.Collections.Generic.List[object]
    $markerDismissed = $false
    $deadline = (Get-Date).AddSeconds($Timeout)
    while ((Get-Date) -lt $deadline) {
        if ($null -eq (Get-Process -Id $runPid -ErrorAction SilentlyContinue)) { break }
        foreach ($snap in @(Get-QaWindows -Desktop $Desktop -ProcessId $runPid)) {
            $key = [string]$snap.Hwnd
            if (-not $seen.ContainsKey($key)) {
                $seen[$key] = $true
                Start-Sleep -Milliseconds 180
                $shotPath = Join-Path $shotDir ("w{0}.png" -f $snap.Hwnd)
                $shot = Save-QaShot -Hwnd $snap.Hwnd -Path $shotPath
                $windows.Add([pscustomobject]@{
                    scenario = $Scenario
                    hwnd = $snap.Hwnd
                    pid = $snap.Pid
                    class = $snap.ClassName
                    title = $snap.Title
                    visible = $snap.Visible
                    rect = @($snap.Left, $snap.Top, $snap.Right, $snap.Bottom)
                    texts = @($snap.Texts)
                    child_classes = @($snap.ChildClasses)
                    uia = @(Get-QaUia -Hwnd $snap.Hwnd)
                    screenshot = $shot
                    observed_ms = $stopwatch.ElapsedMilliseconds
                })
            }
            if ($DismissMarker) {
                $joined = (@($snap.Texts) -join "`n")
                if ($snap.ClassName -eq '#32770' -and $joined -like "*$DismissMarker*") {
                    $already = $dismissed | Where-Object { $_.hwnd -eq $snap.Hwnd }
                    if (-not $already) {
                        $method = Close-QaDialog -Hwnd $snap.Hwnd
                        if ($method -ne 'unresolved') {
                            $dismissed.Add([pscustomobject]@{ hwnd = $snap.Hwnd; method = $method; kind = 'dialog'; at_ms = $stopwatch.ElapsedMilliseconds })
                            $markerDismissed = $true
                        }
                    }
                }
                if ($markerDismissed -and $snap.ClassName -eq '#32770' -and $joined -notlike "*$DismissMarker*") {
                    $already = $dismissed | Where-Object { $_.hwnd -eq $snap.Hwnd }
                    if (-not $already) {
                        $method = Close-QaDialog -Hwnd $snap.Hwnd
                        if ($method -ne 'unresolved') {
                            $dismissed.Add([pscustomobject]@{ hwnd = $snap.Hwnd; method = $method; kind = 'completion'; at_ms = $stopwatch.ElapsedMilliseconds })
                        }
                    }
                }
            }
        }
        Start-Sleep -Milliseconds 90
    }
    $timedOut = $null -ne (Get-Process -Id $runPid -ErrorAction SilentlyContinue)
    if ($timedOut) {
        try { Stop-Process -Id $runPid -Force -ErrorAction Stop } catch { }
    }
    [pscustomobject]@{
        scenario = $Scenario
        method = 'source helper (ShellExecute)'
        exit_code = $null
        timed_out = $timedOut
        duration_ms = $stopwatch.ElapsedMilliseconds
        windows = $windows.ToArray()
        dismissed = $dismissed.ToArray()
        process_seen = $true
    }
}

function Get-QaScenarioWindows {
    param($Run, [string]$Marker = '')
    if (-not $Marker) { return @($Run.windows) }
    return @($Run.windows | Where-Object { ((@($_.texts) -join "`n") -like "*$Marker*") })
}

function Get-QaVisibleWindows {
    param($Run)
    return @($Run.windows | Where-Object { $_.visible })
}

function Get-QaSetupUiWindows {
    param($Run)
    # NSIS shows its own "verifying installer: N%" splash even for /S. That is
    # the integrity check, not Setup's progress page or a refusal dialog.
    return @($Run.windows | Where-Object {
        $_.visible -and $_.class -eq '#32770' -and $_.title -notlike 'verifying installer:*'
    })
}

function Write-QaWindowDump {
    param($Run)
    Write-Host "windows for $($Run.scenario): count=$($Run.windows.Count)"
    foreach ($w in $Run.windows) {
        $width = [Math]::Abs($w.rect[2] - $w.rect[0])
        $height = [Math]::Abs($w.rect[3] - $w.rect[1])
        Write-Host ("  hwnd={0} class='{1}' title='{2}' visible={3} {4}x{5} texts=[{6}]" -f `
            $w.hwnd, $w.class, $w.title, $w.visible, $width, $height, ((@($w.texts) -join ' | ')))
    }
}

# ---------------------------------------------------------------- desktop probe

Write-Step 'Render / desktop probe'
$probe = [pscustomobject]@{ window_seen = $false; non_blank = $false; screenshot = $null; error = '' }
try {
    Initialize-QaNative
    $probeScript = @'
Add-Type -AssemblyName System.Windows.Forms
$form = New-Object System.Windows.Forms.Form
$form.Text = 'Clipper QA Probe'
$form.Width = 340
$form.Height = 180
$form.Show()
$deadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $deadline) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 100
}
'@
    $probeFile = Join-Path $outFull 'probe.ps1'
    Set-Content -LiteralPath $probeFile -Value $probeScript -Encoding UTF8
    $powershell = if ($PSVersionTable.PSEdition -eq 'Desktop') {
        Join-Path $PSHOME 'powershell.exe'
    } else {
        (Get-Command powershell.exe -ErrorAction Stop).Source
    }
    $probeProcess = Start-Process -FilePath $powershell `
        -ArgumentList @('-NoProfile', '-Sta', '-ExecutionPolicy', 'Bypass', '-File', $probeFile) -PassThru
    $deadline = (Get-Date).AddSeconds(12)
    $probeWindow = $null
    while ((Get-Date) -lt $deadline -and -not $probeWindow) {
        foreach ($snap in @(Get-QaWindows -Desktop ([IntPtr]::Zero) -ProcessId $probeProcess.Id)) {
            if ($snap.Title -eq 'Clipper QA Probe') {
                $probeWindow = $snap
                break
            }
        }
        Start-Sleep -Milliseconds 150
    }
    if ($probeWindow) {
        $probe.window_seen = $true
        $probeShot = Save-QaShot -Hwnd $probeWindow.Hwnd -Path (Join-Path $outFull 'probe.png')
        $probe.non_blank = [bool]$probeShot.non_blank
        $probe.screenshot = $probeShot
    }
    try { Stop-Process -Id $probeProcess.Id -Force -ErrorAction Stop } catch { }
} catch {
    $probe.error = $_.Exception.Message
}
Add-Assertion -Name 'runner_window_probe' -Ok $probe.window_seen -Required $false `
    -Detail ("window_seen={0}; screenshot_non_blank={1}" -f $probe.window_seen, $probe.non_blank)

$mode = 'interactive'
$desktopHandle = [IntPtr]::Zero
$desktopName = ''
if ($DesktopMode -eq 'PrivateDesktop' -or (
        $DesktopMode -eq 'Auto' -and -not ($probe.window_seen -and $probe.non_blank))) {
    try {
        Initialize-QaNative
        $desktopName = 'ClipperQA-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
        $desktopHandle = [ClipperQa.Native]::CreatePrivateDesktop($desktopName)
        $mode = 'private'
        Add-Assertion -Name 'isolated_private_desktop' -Ok $true -Detail $desktopName
    } catch {
        if ($DesktopMode -eq 'PrivateDesktop') {
            throw "Private desktop creation was requested but failed: $($_.Exception.Message)"
        }
        $mode = 'interactive'
        Add-Assertion -Name 'isolated_private_desktop' -Ok $false -Required $false `
            -Detail "private desktop unavailable, using interactive enumeration: $($_.Exception.Message)"
    }
}
Write-Host "desktop mode: $mode ($desktopName)"
$desktopEvidence = [pscustomobject]@{
    mode = $mode
    private_desktop_name = $desktopName
    interactive_probe = $probe
    session_id = (Get-Process -Id $PID).SessionId
}

# ---------------------------------------------------------------- scenarios

$failureMarker = 'Nothing was written to that folder'
$behaviorRuns = @()

Write-Step 'S1 attended blocked launcher folder'
$launcherParent = Split-Path -Parent $launcherDir
New-Item -ItemType Directory -Force -Path $launcherParent | Out-Null
New-Item -ItemType Directory -Force -Path $launcherDir | Out-Null
Set-Content -LiteralPath (Join-Path $launcherDir 'notes.txt') -Value 'Not a Clipper launcher folder' -NoNewline
$beforeS1 = Get-QaInstallState
$runS1 = Invoke-QaRun -Scenario 'attended-blocked' -FilePath $workSetup -Arguments '/CLIPPERPROGRESS' `
    -Desktop $desktopHandle -DesktopName $desktopName -Timeout ([Math]::Min($TimeoutSeconds, 300)) `
    -DismissMarker $failureMarker -AllowDismiss -DismissCompletion
$afterS1 = Get-QaInstallState
$behaviorRuns += $runS1
Write-QaWindowDump -Run $runS1

$s1Visible = Get-QaVisibleWindows -Run $runS1
$dialogWindows = @(Get-QaScenarioWindows -Run $runS1 -Marker $failureMarker | Where-Object { $_.visible })
$dialogText = if ($dialogWindows.Count -gt 0) { (@($dialogWindows[0].texts) -join "`n") } else { '' }
Add-Assertion -Name 'S1_exit_code_4' -Ok ($runS1.exit_code -eq 4) -Detail "exit=$($runS1.exit_code)"
Add-Assertion -Name 'S1_not_timed_out' -Ok (-not $runS1.timed_out) -Detail "timed_out=$($runS1.timed_out)"
Add-Assertion -Name 'S1_attended_window_observed' -Ok ($s1Visible.Count -gt 0) `
    -Detail "visible_windows=$($s1Visible.Count); all_windows=$($runS1.windows.Count)"
Add-Assertion -Name 'S1_dialog_observed' -Ok ($dialogWindows.Count -gt 0) `
    -Detail "visible_dialogs=$($dialogWindows.Count)"
Add-Assertion -Name 'S1_dialog_names_exact_folder' -Ok ($dialogText -like "*$launcherDir*") -Detail "dialog text: $dialogText"
Add-Assertion -Name 'S1_dialog_explains_retry' -Ok (($dialogText -like '*backup*') -and ($dialogText -like '*run Setup again*')) -Detail "dialog text: $dialogText"
$dialogShot = if ($dialogWindows.Count -gt 0) { $dialogWindows[0].screenshot } else { $null }
$dialogCaptured = [bool]($dialogShot -and $dialogShot.saved -and $dialogShot.non_blank)
Add-Assertion -Name 'S1_dialog_screenshot' -Ok $dialogCaptured `
    -Detail ("saved={0}; non_blank={1}; path={2}" -f $dialogShot.saved, $dialogShot.non_blank, $dialogShot.path)
Add-Assertion -Name 'S1_dialog_dismissed_by_harness' -Ok ($runS1.dismissed.Count -ge 1) -Required $false `
    -Detail ("methods={0}" -f (($runS1.dismissed | ForEach-Object { $_.method }) -join ','))
Add-Assertion -Name 'S1_state_unchanged' -Ok (Test-QaStateEqual -Before $beforeS1 -After $afterS1) `
    -Detail (Format-QaStateDiff -Before $beforeS1 -After $afterS1)

Write-Step 'S2 /S wins over /CLIPPERPROGRESS in the same blocked state'
$beforeS2 = Get-QaInstallState
$runS2 = Invoke-QaRun -Scenario 'silent-blocked' -FilePath $workSetup -Arguments '/S /CLIPPERPROGRESS' `
    -Desktop $desktopHandle -DesktopName $desktopName -Timeout 180
$afterS2 = Get-QaInstallState
$behaviorRuns += $runS2
Write-QaWindowDump -Run $runS2
$silenceIsAuthoritative = ($mode -eq 'private') -or ($probe.window_seen -and $probe.non_blank)
Add-Assertion -Name 'S2_exit_code_4' -Ok ($runS2.exit_code -eq 4) -Detail "exit=$($runS2.exit_code)"
$s2Ui = @(Get-QaSetupUiWindows -Run $runS2).Count
$s2Verify = @($runS2.windows | Where-Object { $_.visible -and $_.title -like 'verifying installer:*' }).Count
Add-Assertion -Name 'S2_no_setup_window' -Ok ($s2Ui -eq 0) -Required $silenceIsAuthoritative `
    -Detail "setup_ui_windows=$s2Ui; verification_splash=$s2Verify; all_windows=$($runS2.windows.Count); authoritative=$silenceIsAuthoritative"
Add-Assertion -Name 'S2_state_unchanged' -Ok (Test-QaStateEqual -Before $beforeS2 -After $afterS2) `
    -Detail (Format-QaStateDiff -Before $beforeS2 -After $afterS2)

Write-Step 'S3 rename the blocker aside and install attended'
Rename-Item -LiteralPath $launcherDir -NewName ((Split-Path -Leaf $launcherDir) + '.blocked')
$runS3 = Invoke-QaRun -Scenario 'attended-success' -FilePath $workSetup -Arguments '/CLIPPERPROGRESS' `
    -Desktop $desktopHandle -DesktopName $desktopName -Timeout $TimeoutSeconds
$behaviorRuns += $runS3
Write-QaWindowDump -Run $runS3
$afterS3 = Get-QaInstallState
$s3Visible = Get-QaVisibleWindows -Run $runS3
$progressWindows = @($s3Visible | Where-Object {
    $_.class -eq '#32770' -or (@($_.child_classes) -contains 'msctls_progress32')
})
$progressShot = $null
foreach ($candidateWindow in $progressWindows) {
    if ($candidateWindow.screenshot -and $candidateWindow.screenshot.saved -and $candidateWindow.screenshot.non_blank) {
        $progressShot = $candidateWindow.screenshot
        break
    }
}
$progressCaptured = $null -ne $progressShot
$progressBarSeen = @($progressWindows | Where-Object { @($_.child_classes) -contains 'msctls_progress32' }).Count -gt 0
Add-Assertion -Name 'S3_exit_code_0' -Ok ($runS3.exit_code -eq 0) -Detail "exit=$($runS3.exit_code)"
Add-Assertion -Name 'S3_no_extra_click' -Ok (($runS3.dismissed.Count -eq 0) -and (-not $runS3.timed_out)) `
    -Detail ("dismissed={0}; timed_out={1}" -f $runS3.dismissed.Count, $runS3.timed_out)
Add-Assertion -Name 'S3_progress_window_observed' -Ok ($progressWindows.Count -gt 0) `
    -Detail "visible_progress_windows=$($progressWindows.Count); progress_bar_child=$progressBarSeen"
Add-Assertion -Name 'S3_progress_screenshot' -Ok $progressCaptured `
    -Detail ("captured={0}; path={1}" -f $progressCaptured, $(if ($progressShot) { $progressShot.path } else { '<none>' }))
$launcherEntries = @($afterS3.launcher_entries | ForEach-Object { $_.name })
Add-Assertion -Name 'S3_launcher_recreated' `
    -Ok (($launcherEntries -contains 'ClipperLauncher.exe') -and ($launcherEntries -contains 'launcher.json') -and ($launcherEntries -contains 'ClipperLauncher.build.json')) `
    -Detail ("entries={0}" -f ($launcherEntries -join ','))
Add-Assertion -Name 'S3_app_installed' -Ok ($afterS3.app_exe_exists -and ($null -ne $afterS3.registry) -and ($afterS3.registry.version -eq $versionText)) `
    -Detail ("exe={0}; registry_version={1}" -f $afterS3.app_exe_exists, $(if ($afterS3.registry) { $afterS3.registry.version } else { '<none>' }))

Write-Step 'S4 silent upgrade with /S /CLIPPERPROGRESS'
$runS4 = Invoke-QaRun -Scenario 'silent-success' -FilePath $workSetup -Arguments '/S /CLIPPERPROGRESS' `
    -Desktop $desktopHandle -DesktopName $desktopName -Timeout $TimeoutSeconds
$behaviorRuns += $runS4
Write-QaWindowDump -Run $runS4
$afterS4 = Get-QaInstallState
Add-Assertion -Name 'S4_exit_code_0' -Ok ($runS4.exit_code -eq 0) -Detail "exit=$($runS4.exit_code)"
$s4Ui = @(Get-QaSetupUiWindows -Run $runS4).Count
$s4Verify = @($runS4.windows | Where-Object { $_.visible -and $_.title -like 'verifying installer:*' }).Count
Add-Assertion -Name 'S4_no_setup_window' -Ok ($s4Ui -eq 0) -Required $silenceIsAuthoritative `
    -Detail "setup_ui_windows=$s4Ui; verification_splash=$s4Verify; all_windows=$($runS4.windows.Count); authoritative=$silenceIsAuthoritative"
Add-Assertion -Name 'S4_install_intact' -Ok ($afterS4.app_exe_exists -and ($null -ne $afterS4.registry)) `
    -Detail "exe=$($afterS4.app_exe_exists)"

# ---------------------------------------------------------------- source helper

$helperSemantics = $null
$helperE2E = $null

Write-Step 'S5 helper semantics from the runtime source (no install)'
$semanticsPath = Join-Path $outFull 'helper-semantics.json'
$semanticsArgs = @(
    (Join-Path $PSScriptRoot 'helper_semantics.py'),
    '--source', $sourceFull,
    '--candidate', $workSetup,
    '--out', $semanticsPath
)
if ($workOld) { $semanticsArgs += @('--old', $workOld) }
& $python.Source @semanticsArgs
$semanticsExit = $LASTEXITCODE
if (Test-Path -LiteralPath $semanticsPath) {
    $helperSemantics = Get-Content -LiteralPath $semanticsPath -Raw | ConvertFrom-Json
}
Add-Assertion -Name 'S5_helper_semantics_exit' -Ok ($semanticsExit -eq 0) -Detail "exit=$semanticsExit"
if ($helperSemantics) {
    Add-Assertion -Name 'S5_candidate_attended_mode' `
        -Ok ($helperSemantics.candidate.attended.attended -and $helperSemantics.candidate.attended.progress_args -eq '/CLIPPERPROGRESS' -and $helperSemantics.candidate.attended.split) `
        -Detail (ConvertTo-Json -InputObject $helperSemantics.candidate.attended -Compress)
    Add-Assertion -Name 'S5_candidate_cli_stays_silent' `
        -Ok ($helperSemantics.candidate.silent.progress_args -eq '/S') `
        -Detail (ConvertTo-Json -InputObject $helperSemantics.candidate.silent -Compress)
    if ($helperSemantics.old) {
        Add-Assertion -Name 'S5_old_installer_stays_silent' `
            -Ok ((-not $helperSemantics.old.attended) -and $helperSemantics.old.progress_args -eq '/S' -and (-not $helperSemantics.old.split)) `
            -Detail (ConvertTo-Json -InputObject $helperSemantics.old -Compress)
    }
    Add-Assertion -Name 'S5_exit4_text' `
        -Ok (($helperSemantics.messages.exit4 -like '*ClipperLauncher*') -and ($helperSemantics.messages.exit4 -like '*Nothing was written to that folder*') -and ($helperSemantics.messages.exit4 -notlike '*installer failed*')) `
        -Detail $helperSemantics.messages.exit4
    Add-Assertion -Name 'S5_exit5_text' `
        -Ok ($helperSemantics.messages.exit5 -like '*launcher step*') `
        -Detail $helperSemantics.messages.exit5
}

Write-Step 'S6 helper end-to-end on the trusted candidate (interactive desktop only)'
if ($mode -ne 'interactive') {
    Add-Assertion -Name 'S6_helper_end_to_end' -Ok $false -Required $false `
        -Detail 'skipped: the detached helper uses ShellExecute and is only observable on an interactive desktop'
} else {
    Rename-Item -LiteralPath $launcherDir -NewName ((Split-Path -Leaf $launcherDir) + '.saved')
    New-Item -ItemType Directory -Force -Path $launcherDir | Out-Null
    Set-Content -LiteralPath (Join-Path $launcherDir 'notes.txt') -Value 'Not a Clipper launcher folder' -NoNewline
    $beforeS6 = Get-QaInstallState

    $helperStdout = Join-Path $outFull 'helper-launch.out.txt'
    $helperStderr = Join-Path $outFull 'helper-launch.err.txt'
    $launchProc = Start-Process -FilePath $python.Source `
        -ArgumentList @(
            (Join-Path $PSScriptRoot 'helper_launch.py'),
            '--source', $sourceFull,
            '--installer', $workSetup,
            '--expected-sha256', $sha,
            '--log', (Join-Path $outFull 'helper-launch.json')
        ) -PassThru -NoNewWindow `
        -RedirectStandardOutput $helperStdout -RedirectStandardError $helperStderr
    $helperExited = $launchProc.WaitForExit(120000)
    $starterExit = if ($helperExited) { [string]$launchProc.ExitCode } else { 'still-running' }
    Add-Assertion -Name 'S6_helper_launch_starter' -Ok $helperExited -Detail "starter_exit=$starterExit"

    $runS6 = Wait-QaHelperRun -Scenario 'helper-blocked' -ProcessName ([System.IO.Path]::GetFileNameWithoutExtension($workSetup)) `
        -Desktop ([IntPtr]::Zero) -Timeout $HelperTimeoutSeconds -DismissMarker $failureMarker
    $helperE2E = $runS6
Write-QaWindowDump -Run $runS6
    $afterS6 = Get-QaInstallState

    $statusPath = Join-Path $env:LOCALAPPDATA 'Clipper\update-result.json'
    $statusDeadline = (Get-Date).AddSeconds(45)
    $statusResult = $null
    while ((Get-Date) -lt $statusDeadline -and -not $statusResult) {
        if (Test-Path -LiteralPath $statusPath) {
            try { $statusResult = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json } catch { }
        }
        if (-not $statusResult) { Start-Sleep -Milliseconds 250 }
    }
    $helperE2E | Add-Member -NotePropertyName status_result -NotePropertyValue $statusResult -Force

    Add-Assertion -Name 'S6_helper_dialog_observed' -Ok (@(Get-QaScenarioWindows -Run $runS6 -Marker $failureMarker | Where-Object { $_.visible }).Count -ge 1) `
        -Detail "windows=$($runS6.windows.Count)"
    Add-Assertion -Name 'S6_helper_status_recorded' `
        -Ok ($null -ne $statusResult -and $statusResult.outcome -eq 'installer-failed' -and $statusResult.detail -eq 'installer failed: 4') `
        -Detail $(if ($statusResult) { ConvertTo-Json -InputObject $statusResult -Compress } else { 'no update-result.json' })
    Add-Assertion -Name 'S6_helper_left_install_untouched' -Ok (Test-QaStateEqual -Before $beforeS6 -After $afterS6) `
        -Detail (Format-QaStateDiff -Before $beforeS6 -After $afterS6)

    if (Test-Path -LiteralPath $launcherDir) { Remove-Item -LiteralPath $launcherDir -Recurse -Force }
    Rename-Item -LiteralPath ($launcherDir + '.saved') -NewName (Split-Path -Leaf $launcherDir)
}

# ---------------------------------------------------------------- summary

$progressRequired = [bool]($progressCaptured -and (@($progressWindows | Where-Object { $_.visible }).Count -gt 0))
$dialogRequired = [bool]($dialogCaptured -and ($dialogWindows.Count -gt 0))
$behaviorFailed = $script:RequiredFailures.Count -gt 0
Add-Assertion -Name 'visual_evidence_complete' -Ok ($progressRequired -and $dialogRequired) `
    -Detail ("progress_visible_capture={0}; dialog_visible_capture={1}" -f $progressRequired, $dialogRequired)

$visualStatus = if ($progressRequired -and $dialogRequired) { 'verified' } else { 'unverified' }
$behaviorStatus = if ($behaviorFailed) { 'fail' } else { 'pass' }

$evidence = [pscustomobject]@{
    harness = 'clipper-0911-progress-qa'
    generated = Get-QaNow
    runner = [pscustomobject]@{
        name = $env:RUNNER_NAME
        environment = $env:RUNNER_ENVIRONMENT
        os = $env:RUNNER_OS
        image = $env:ImageOS
        user = $env:USERNAME
        session_id = (Get-Process -Id $PID).SessionId
    }
    gate = [pscustomobject]@{
        checks = @($gate.checks)
        provenance = $gate.provenance
    }
    sums = [pscustomobject]@{
        candidate = $sumsReport
        old = $oldSumsReport
    }
    candidate = [pscustomobject]@{
        path = $setupPath
        work_copy = $workSetup
        sha256 = $sha
        version = $versionText
        authenticode = [pscustomobject]@{
            informational = $true
            status = [string]$authenticode.Status
            subject = [string]$authenticode.SignerCertificate.Subject
        }
    }
    old_candidate = if ($oldPath) {
        [pscustomobject]@{ path = $oldPath; sha256 = $oldSha; version = [string]$oldVersion }
    } else { $null }
    desktop = $desktopEvidence
    scenarios = $behaviorRuns
    helper = [pscustomobject]@{
        semantics = $helperSemantics
        end_to_end = $helperE2E
    }
    assertions = $script:Results.ToArray()
    behavior_status = $behaviorStatus
    visual_status = $visualStatus
    visual_evidence = [pscustomobject]@{
        progress_visible_capture = $progressRequired
        dialog_visible_capture = $dialogRequired
    }
    required_failures = $script:RequiredFailures.ToArray()
    limitations = @(
        'Pre-0.9.11 clients always pass /S; attended feedback for that transition cannot be observed without faking capability.',
        'A detached helper (ShellExecute) is only observable on an interactive desktop; the end-to-end step is skipped otherwise.',
        'Authenticode is informational only: Clipper releases are Ed25519-signed via SHA256SUMS.'
    )
}

$evidencePath = Join-Path $outFull 'evidence.json'
$evidence | ConvertTo-Json -Depth 16 | Set-Content -LiteralPath $evidencePath -Encoding UTF8

$summary = New-Object System.Collections.Generic.List[string]
$summary.Add("harness: clipper-0911-progress-qa")
$summary.Add("generated: $($evidence.generated)")
$summary.Add("runner: $($env:RUNNER_NAME) env=$($env:RUNNER_ENVIRONMENT) user=$($env:USERNAME) session=$($evidence.runner.session_id) image=$($env:ImageOS)")
$summary.Add("candidate: $setupName sha256=$sha version=$versionText authenticode=$($authenticode.Status) (informational)")
$summary.Add("signed sums: candidate=$($sumsReport.ok) old=$(if ($oldSumsReport) { $oldSumsReport.ok } else { 'n/a' })")
$summary.Add("desktop: $mode $desktopName (probe window_seen=$($probe.window_seen) non_blank=$($probe.non_blank))")
$summary.Add("behavior: $behaviorStatus")
$summary.Add("visual: $visualStatus (progress_visible_capture=$progressRequired dialog_visible_capture=$dialogRequired)")
foreach ($result in $script:Results) {
    $state = if ($result.ok) { 'PASS' } else { 'FAIL' }
    $summary.Add(("[{0}] {1} :: {2}" -f $state, $result.name, $result.detail))
}
if ($script:RequiredFailures.Count -gt 0) {
    $summary.Add('required failures:')
    foreach ($failure in $script:RequiredFailures) { $summary.Add("  - $failure") }
}
$summaryPath = Join-Path $outFull 'summary.txt'
$summary | Set-Content -LiteralPath $summaryPath -Encoding UTF8
$summary | ForEach-Object { Write-Host $_ }
Write-Host ''
Write-Host "evidence: $evidencePath"

if ($desktopHandle -ne [IntPtr]::Zero) {
    try { $null = [ClipperQa.Native]::CloseDesktop($desktopHandle) } catch { }
}

if ($script:RequiredFailures.Count -eq 0 -and $visualStatus -eq 'verified') { exit 0 }
exit 2
