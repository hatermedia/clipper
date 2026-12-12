# Packaged QA harness for the future manual release pipeline.
#
# This harness is executed by the unprivileged, read-only `signed-qa` job on a
# disposable GitHub-hosted Windows runner. It never builds, signs, downloads,
# uploads, tags, or publishes anything. The workflow downloads the exact signed
# artifact and (for compact mode) the exact public base assets read-only; this
# script authenticates those bytes and then exercises the packaged product:
#
#   full-only: exact signed target install, installed version/commit, offscreen
#              smoke test, installed+portable payload parity, stable-launcher
#              parity, silent uninstall that preserves user sentinels.
#   compact:   the same installed/parity/uninstall checks, authentication of the
#              exact public base installer/manifest, and the packaged runtime
#              proof: real apply/relaunch, a forced first-rename refusal with the
#              signed base intact, the launcher relaunching the prior app, one
#              automatic signed full-installer handoff, and the final target app
#              with payload parity and user sentinels. Static verification is
#              never substituted for that runtime proof.
#
# The report is written even on failure so the caller can upload evidence. Any
# failed or inconclusive check exits non-zero and never reports `passed: true`.

param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$ReleaseTag,
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string]$BaseAssetsRoot = '',
    [string]$StaticQaReport = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

. (Join-Path $PSScriptRoot '..\release-common.ps1')
. (Join-Path $PSScriptRoot 'compact.ps1')

$script:Failures = New-Object System.Collections.ArrayList
$script:Guard = $null
$script:Cleanup = $null
$script:UninstallAttempted = $false
$script:InstallAttempted = $false
$script:CleanupComplete = $false

$script:Checks = [ordered]@{
    install              = $false
    smoke_test           = $false
    uninstall            = $false
    payload_parity       = $false
    launcher_parity      = $false
    portable_parity      = $false
    sentinels_preserved  = $false
    base_authenticated          = $null
    compact_runtime             = $null
    compact_apply_relaunch      = $null
    automatic_full_fallback     = $null
    fallback_once               = $null
    fallback_no_manual_restart  = $null
}

$script:PlanSha256 = $null
$script:BuildReportSha256 = $null
$script:SigningReportSha256 = $null
$script:TargetManifestSha256 = $null
$script:PayloadSha256 = $null
$script:EnvelopeSha256 = $null
$script:BaseManifestSha256 = $null
$script:BaseInstallerSha256 = $null
$script:BaseChecksumsSha256 = $null
$script:BaseSignatureSha256 = $null
$script:BasePortableSha256 = $null

function Write-QaLog {
    param([string]$Message)
    $line = ('{0} {1}' -f ([DateTime]::UtcNow.ToString('o')), $Message)
    Write-Host $line
    try { Add-Content -LiteralPath (Join-Path $script:ResolvedOutDir 'qa-packaged.log') -Value $line } catch { }
}

function Add-QaFailure {
    param([string]$Message)
    [void]$script:Failures.Add($Message)
    Write-QaLog ('FAIL: ' + $Message)
}

function Wait-ForExit {
    param([System.Diagnostics.Process]$Process, [int]$TimeoutSeconds, [string]$What)
    if (-not $Process.WaitForExit($TimeoutSeconds * 1000)) {
        try { & taskkill.exe /PID $Process.Id /T /F | Out-Null } catch { try { $Process.Kill() } catch { } }
        throw "$What did not finish within $TimeoutSeconds seconds."
    }
}

function Test-BuildInfoLine {
    param([string]$Path, [string]$Expected)
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    foreach ($line in (Get-Content -LiteralPath $Path)) {
        if ($line.TrimEnd() -ceq $Expected) { return $true }
    }
    return $false
}

function Invoke-SilentInstaller {
    param([string]$Path, [string]$Label)
    Write-QaLog "Running ${Label} silently: $Path /S"
    # In compact mode the verified in-box Windows Desktop module path is scoped
    # only around installer creation so the installed app tree inherits it. In
    # full-only mode the compact preflight never ran and this is a no-op.
    $savedModulePath = $null
    if ($script:CompactCleanPSModulePath) {
        $savedModulePath = $env:PSModulePath
        $env:PSModulePath = [string]$script:CompactCleanPSModulePath
    }
    try {
        $proc = Start-Process -FilePath $Path -ArgumentList '/S' -PassThru
    }
    finally {
        if ($null -ne $savedModulePath) { $env:PSModulePath = $savedModulePath }
    }
    Wait-ForExit $proc 900 $Label
    if ($proc.ExitCode -ne 0) { throw "$Label exited with code $($proc.ExitCode)." }
    Write-QaLog "$Label exit code 0"
}

function Assert-InstalledVersion {
    param([string]$Expected, [string]$Label, [string]$ExpectedCommit = '')
    if (-not (Test-Path -LiteralPath $script:InstallExe)) { throw "$Label did not create $script:InstallExe." }
    $info = (Get-Item -LiteralPath $script:InstallExe).VersionInfo
    if ($info.FileVersion -ne $Expected -or $info.ProductVersion -ne $Expected) {
        throw "$Label reports FileVersion '$($info.FileVersion)' / ProductVersion '$($info.ProductVersion)', expected $Expected."
    }
    if (-not (Test-Path -LiteralPath $script:UninstallKey)) { throw "$Label did not write the uninstall registry entry." }
    $entry = Get-ItemProperty -LiteralPath $script:UninstallKey
    if ($entry.DisplayVersion -ne $Expected) {
        throw "$Label DisplayVersion is '$($entry.DisplayVersion)', expected $Expected."
    }
    if ($entry.InstallLocation -ne $script:InstallDir) {
        throw "$Label InstallLocation is '$($entry.InstallLocation)', expected $script:InstallDir."
    }
    if (-not (Test-Path -LiteralPath $script:PrimaryKey)) { throw "$Label did not write the Software\Clipper registry entry." }
    $primary = Get-ItemProperty -LiteralPath $script:PrimaryKey
    if ($primary.Version -ne $Expected) {
        throw "$Label Software\Clipper Version is '$($primary.Version)', expected $Expected."
    }
    if (-not (Test-Path -LiteralPath $script:AppPathsKey)) { throw "$Label did not write the App Paths entry." }
    $buildInfo = Join-Path $script:InstallDir 'BUILD_INFO.txt'
    if (-not (Test-Path -LiteralPath $buildInfo)) { throw "$Label did not install BUILD_INFO.txt." }
    if (-not (Test-BuildInfoLine $buildInfo "Clipper $Expected")) {
        throw "$Label BUILD_INFO.txt does not report Clipper $Expected."
    }
    if ($ExpectedCommit) {
        if (-not (Test-BuildInfoLine $buildInfo "Commit: $ExpectedCommit")) {
            throw "$Label BUILD_INFO.txt commit does not match $ExpectedCommit."
        }
    }
    Write-QaLog "$Label verified: Clipper $Expected at $script:InstallDir"
}

function Invoke-SmokeTest {
    param([string]$Exe, [string]$WorkingDirectory, [string]$Label)
    $savedQpa = $env:QT_QPA_PLATFORM
    $env:QT_QPA_PLATFORM = 'offscreen'
    $savedFfmpeg = $env:CLIPPER_FFMPEG
    $savedFfmpegPath = $env:FFMPEG_PATH
    $savedFfmpegDir = $env:CLIPPER_FFMPEG_DIR
    try {
        Remove-Item Env:\CLIPPER_FFMPEG -ErrorAction SilentlyContinue
        Remove-Item Env:\FFMPEG_PATH -ErrorAction SilentlyContinue
        Remove-Item Env:\CLIPPER_FFMPEG_DIR -ErrorAction SilentlyContinue
        Write-QaLog "Smoke testing ${Label} with CLIPPER_FFMPEG cleared: $Exe --smoke-test (QT_QPA_PLATFORM=offscreen)"
        $proc = Start-Process -FilePath $Exe -ArgumentList '--smoke-test' -WorkingDirectory $WorkingDirectory -PassThru
        Wait-ForExit $proc 300 "smoke test ($Label)"
        if ($proc.ExitCode -ne 0) { throw "$Label --smoke-test exited with code $($proc.ExitCode)." }
        Write-QaLog "$Label --smoke-test exit code 0"
    }
    finally {
        if ($null -ne $savedFfmpeg) { $env:CLIPPER_FFMPEG = $savedFfmpeg }
        if ($null -ne $savedFfmpegPath) { $env:FFMPEG_PATH = $savedFfmpegPath }
        if ($null -ne $savedFfmpegDir) { $env:CLIPPER_FFMPEG_DIR = $savedFfmpegDir }
        if ($null -ne $savedQpa) { $env:QT_QPA_PLATFORM = $savedQpa } else { Remove-Item Env:\QT_QPA_PLATFORM -ErrorAction SilentlyContinue }
    }
}

function Get-Sha256OrNull {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Assert-PayloadParity {
    param([string]$Manifest, [string]$Installed, [string]$Label)
    Write-QaLog "Verifying $Label tree against $Manifest"
    & $script:Python (Join-Path $script:RepoRoot 'packaging\check_payload_parity.py') verify `
        --manifest $Manifest --installed $Installed
    if ($LASTEXITCODE -ne 0) { throw "$Label payload does not match the signed manifest (exit code $LASTEXITCODE)." }
}

# Returns the payload-managed files described by the authenticated target
# manifest that still exist under $Root. $ManifestPath is a path, never a parsed
# object: read the exact bytes whose SHA-256 was authenticated above and validate
# them with the updater's constrained loader (schema, sorted/unique Windows-safe
# relative paths, sizes and hashes). An empty or unrelated manifest is a hard
# failure, not an empty leftover set. Only Uninstall.exe, the single
# installer-generated file, is excluded from the managed set.
function Get-ManifestLeftovers {
    param(
        [Parameter(Mandatory = $true)][string]$ManifestPath,
        [Parameter(Mandatory = $true)][string]$ExpectedSha256,
        [Parameter(Mandatory = $true)][string]$ExpectedVersion,
        [Parameter(Mandatory = $true)][string]$Root
    )
    Assert-True (Test-Path -LiteralPath $ManifestPath -PathType Leaf) "The authenticated payload manifest is missing: $ManifestPath"
    Assert-Hex64 $ExpectedSha256 'TargetManifestSha256'
    Assert-True (Test-Path -LiteralPath $Root -PathType Container) "The uninstall proof root is missing: $Root"

    # Keep the program free of double quotes so Windows PowerShell 5.1 and
    # PowerShell 7 both pass it to python -c as one unchanged argument.
    $program = @'
import hashlib, json, sys
from pathlib import Path

def emit_error(message):
    print(json.dumps({'error': str(message)}, separators=(',', ':'), ensure_ascii=True))
    raise SystemExit(2)

try:
    sys.path.insert(0, sys.argv[3])
    from clipper.update_manifest import load_manifest_bytes, manifest_digest
    raw = Path(sys.argv[1]).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    expected = sys.argv[2].lower()
    if digest != expected:
        emit_error('manifest bytes changed after authentication: expected %s, found %s' % (expected, digest))
    manifest = load_manifest_bytes(raw)
    if manifest_digest(manifest) != digest:
        emit_error('manifest is not in canonical form')
    files = manifest['files']
    print(json.dumps({
        'schema': manifest['schema'],
        'product': manifest.get('product'),
        'version': manifest.get('version'),
        'file_count': manifest.get('file_count'),
        'total_bytes': manifest.get('total_bytes'),
        'size_sum': sum(entry['size'] for entry in files),
        'manifest_digest': digest,
        'paths': [entry['path'] for entry in files],
    }, separators=(',', ':'), ensure_ascii=True))
except SystemExit:
    raise
except BaseException as exc:
    emit_error(exc)
'@
    $raw = & $script:Python -c $program $ManifestPath $ExpectedSha256 (Join-Path $script:RepoRoot 'src')
    $exitCode = $LASTEXITCODE
    $text = (@($raw | ForEach-Object { [string]$_ })) -join "`n"
    if ($exitCode -ne 0) {
        $detail = $text.Trim()
        try {
            $readerError = $text | ConvertFrom-Json
            if ($readerError.error) { $detail = [string]$readerError.error }
        }
        catch { }
        if (-not $detail) { $detail = "manifest reader exited with code $exitCode and no diagnostic" }
        throw "The authenticated payload manifest cannot prove uninstall: $detail"
    }
    try {
        $manifestData = $text | ConvertFrom-Json
    }
    catch {
        throw "The authenticated payload manifest reader returned unreadable JSON: $($_.Exception.Message)"
    }
    Assert-True ([int]$manifestData.schema -eq 1) 'The authenticated payload manifest has an unsupported schema.'
    Assert-True ([string]$manifestData.product -ceq 'Clipper') 'The authenticated payload manifest is not a Clipper payload manifest.'
    Assert-True ([string]$manifestData.version -ceq $ExpectedVersion) "The authenticated payload manifest is for version '$($manifestData.version)', not $ExpectedVersion."
    $paths = @($manifestData.paths)
    Assert-True ([int]$manifestData.file_count -ge 1) 'The authenticated payload manifest is empty; refusing to treat it as an uninstall proof.'
    Assert-True ($paths.Count -eq [int]$manifestData.file_count) 'The authenticated payload manifest file count does not match its file list.'
    Assert-True ([int64]$manifestData.total_bytes -eq [int64]$manifestData.size_sum) 'The authenticated payload manifest byte total does not match its file list.'
    Assert-True ([string]$manifestData.manifest_digest -ceq $ExpectedSha256) 'The authenticated payload manifest digest changed before the uninstall proof.'
    $managed = @($paths | Where-Object { $_ -cne 'Uninstall.exe' })
    Assert-True ($managed.Count -gt 0) 'The authenticated payload manifest lists no managed files; refusing to pass uninstall vacuously.'
    $remaining = @()
    foreach ($relative in $managed) {
        if (Test-Path -LiteralPath (Join-Path $Root ($relative -replace '/', '\'))) {
            $remaining += $relative
        }
    }
    return $remaining
}

function Get-SentinelMap {
    param([string[]]$Relative, [string]$Root)
    $map = @{}
    foreach ($r in $Relative) {
        $p = Join-Path $Root ($r -replace '/', '\')
        $map[$r] = (Get-Sha256OrNull $p)
    }
    return $map
}

function Assert-SentinelMap {
    param([hashtable]$Expected, [string]$Root, [string]$Label)
    $missing = @()
    $changed = @()
    foreach ($key in $Expected.Keys) {
        $p = Join-Path $Root ($key -replace '/', '\')
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { $missing += $key; continue }
        if ((Get-Sha256OrNull $p) -ne $Expected[$key]) { $changed += $key }
    }
    if ($missing.Count -gt 0 -or $changed.Count -gt 0) {
        throw "$Label did not preserve user sentinels (missing: $($missing -join ', '); changed: $($changed -join ', '))."
    }
}

function Remove-RegistryKeyIfPresent {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) {
        try { Remove-Item -LiteralPath $Path -Recurse -Force } catch { }
    }
}

# Runs once, at the end of the script, and leaves the disposable runner clean.
# It never deletes a tree the harness did not install: `InstallAttempted` is only
# set after the clean-profile guard has passed.
function Invoke-Cleanup {
    if ($script:CleanupComplete) { return }
    $script:CleanupComplete = $true
    $result = [ordered]@{
        attempted = $script:InstallAttempted
        uninstaller_rerun = $false
        processes_stopped = 0
        install_root_removed = $false
        launcher_root_removed = $false
        user_state_removed = $false
        portable_removed = $false
        problems = @()
    }
    $problems = New-Object System.Collections.ArrayList

    if (-not $script:InstallAttempted) {
        $script:Cleanup = $result
        return
    }

    try {
        $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -in @('Clipper', 'ClipperLauncher', 'Uninstall', 'Au_') })
        foreach ($proc in $procs) {
            try { Stop-Process -Id $proc.Id -Force -ErrorAction Stop } catch { }
        }
        $result.processes_stopped = $procs.Count
    }
    catch { [void]$problems.Add('process cleanup: ' + $_.Exception.Message) }

    try {
        $uninstaller = Join-Path $script:InstallDir 'Uninstall.exe'
        if ((-not $script:UninstallAttempted) -and (Test-Path -LiteralPath $uninstaller -PathType Leaf)) {
            Write-QaLog 'Cleanup: running the uninstaller for an install that aborted before the uninstall check'
            $proc = Start-Process -FilePath $uninstaller -ArgumentList '/S' -PassThru
            try { [void]$proc.WaitForExit(180000) } catch { }
            $result.uninstaller_rerun = $true
            Start-Sleep -Seconds 5
        }
    }
    catch { [void]$problems.Add('uninstaller rerun: ' + $_.Exception.Message) }

    try {
        # Remove only the sentinels this harness planted, then the residual tree.
        foreach ($sentinel in @('keep-me.txt', 'userdata\notes.txt', 'bin\user-sentinel.txt', 'licenses\user-sentinel.txt')) {
            $p = Join-Path $script:InstallDir $sentinel
            if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue }
        }
        if (Test-Path -LiteralPath $script:InstallDir) {
            Remove-Item -LiteralPath $script:InstallDir -Recurse -Force -ErrorAction Stop
        }
        $result.install_root_removed = -not (Test-Path -LiteralPath $script:InstallDir)
    }
    catch { [void]$problems.Add('install root: ' + $_.Exception.Message) }

    try {
        if (Test-Path -LiteralPath $script:LauncherDir) {
            Remove-Item -LiteralPath $script:LauncherDir -Recurse -Force -ErrorAction Stop
        }
        $result.launcher_root_removed = -not (Test-Path -LiteralPath $script:LauncherDir)
    }
    catch { [void]$problems.Add('launcher root: ' + $_.Exception.Message) }

    try {
        if (Test-Path -LiteralPath $script:TxnRoot) {
            Remove-Item -LiteralPath $script:TxnRoot -Recurse -Force -ErrorAction Stop
        }
        $result.user_state_removed = -not (Test-Path -LiteralPath $script:TxnRoot)
    }
    catch { [void]$problems.Add('user state: ' + $_.Exception.Message) }

    try {
        Remove-RegistryKeyIfPresent $script:UninstallKey
        Remove-RegistryKeyIfPresent $script:AppPathsKey
        Remove-RegistryKeyIfPresent $script:PrimaryKey
    }
    catch { [void]$problems.Add('registry: ' + $_.Exception.Message) }

    try {
        $portable = Join-Path $script:ResolvedOutDir 'portable'
        if (Test-Path -LiteralPath $portable) { Remove-Item -LiteralPath $portable -Recurse -Force -ErrorAction Stop }
        $result.portable_removed = -not (Test-Path -LiteralPath $portable)
    }
    catch { [void]$problems.Add('portable: ' + $_.Exception.Message) }

    $result.problems = @($problems)
    $script:Cleanup = $result
    foreach ($problem in $problems) { Add-QaFailure ('cleanup: ' + $problem) }
}

function Write-QaReportAndExit {
    $required = @('install', 'smoke_test', 'uninstall', 'payload_parity', 'launcher_parity', 'portable_parity', 'sentinels_preserved')
    if ($Mode -ceq 'compact') {
        $required += @(
            'base_authenticated',
            'compact_runtime',
            'compact_apply_relaunch',
            'automatic_full_fallback',
            'fallback_once',
            'fallback_no_manual_restart'
        )
    }
    $ok = ($script:Failures.Count -eq 0)
    foreach ($name in $required) {
        if ($script:Checks[$name] -ne $true) { $ok = $false }
    }
    $reason = ''
    if ($script:Failures.Count -gt 0) {
        $reason = [string]$script:Failures[0]
    }
    elseif (-not $ok) {
        $reason = 'One or more packaged checks did not pass.'
    }

    $report = [ordered]@{
        schema             = 1
        kind               = 'clipper-packaged-qa'
        repository         = 'hatermedia/clipper'
        passed             = $ok
        version            = $Version
        mode               = $Mode
        base_version       = $(if ($Mode -ceq 'compact') { $BaseVersion } else { $null })
        source_commit      = $SourceCommit
        release_tag        = $ReleaseTag
        public_key         = $ExpectedPublicKey
        plan_sha256        = $script:PlanSha256
        build_report_sha256 = $script:BuildReportSha256
        signing_report_sha256 = $script:SigningReportSha256
        installer_sha256   = $script:InstallerSha256
        portable_sha256    = $script:PortableSha256
        manifest_sha256    = $script:TargetManifestSha256
        payload_sha256     = $script:PayloadSha256
        envelope_sha256    = $script:EnvelopeSha256
        base_manifest_sha256 = $script:BaseManifestSha256
        base_installer_sha256 = $script:BaseInstallerSha256
        base_checksums_sha256 = $script:BaseChecksumsSha256
        base_signature_sha256 = $script:BaseSignatureSha256
        base_portable_sha256 = $script:BasePortableSha256
        checks             = $script:Checks
        compact_evidence   = $(if ($Mode -ceq 'compact') { $script:CompactEvidence } else { $null })
        guard              = $script:Guard
        cleanup            = $script:Cleanup
        failures           = @($script:Failures)
        reason             = $reason
        completed_at_utc   = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    $reportPath = Join-Path $script:ResolvedOutDir 'qa-packaged-report.json'
    try {
        Write-JsonFile $reportPath $report
    }
    catch {
        Write-Host ('::error::Could not write the packaged QA report: ' + $_.Exception.Message)
        try { Stop-Transcript | Out-Null } catch { }
        exit 1
    }
    Write-QaLog ('Packaged QA ' + $(if ($ok) { 'PASSED' } else { 'FAILED' }) + ': ' + $reportPath)
    try { Stop-Transcript | Out-Null } catch { }
    if ($ok) { exit 0 } else { exit 1 }
}

# --- Output directory and transcript ---------------------------------------
$script:ResolvedOutDir = [IO.Path]::GetFullPath($OutDir)
New-Item -ItemType Directory -Force -Path $script:ResolvedOutDir | Out-Null
try {
    $info = Get-Item -LiteralPath $script:ResolvedOutDir
    if ($info.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "OutDir is a reparse point: $script:ResolvedOutDir"
    }
}
catch {
    Write-Host ('::error::' + $_.Exception.Message)
    exit 1
}
try { Start-Transcript -Path (Join-Path $script:ResolvedOutDir 'transcript.txt') -Force | Out-Null } catch { }
Write-QaLog "=== Clipper packaged QA $Version ($Mode) from $SourceCommit ==="

$script:InstallerSha256 = $null
$script:PortableSha256 = $null
$script:RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$script:Python = $null
# Set only by the compact runtime proof after the Windows PowerShell 5.1
# preflight proves the inherited pwsh module path needs a scoped in-box Desktop
# replacement; remains $null for full-only mode and for an already-clean host.
$script:CompactCleanPSModulePath = $null

try {
    # --- Guard: hosted, read-only context, no credentials, clean profile ----
    Write-QaLog 'Guard: hosted Windows runner, no credentials, clean profile'
    Assert-ReleaseContext -ForbidSigningKey
    Assert-FullCommit $SourceCommit 'SourceCommit'
    Assert-Hex64 $ExpectedPublicKey 'ExpectedPublicKey'
    Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Invalid version '$Version'."
    Assert-True ($Mode -cin @('full-only', 'compact')) "Invalid mode '$Mode'."
    Assert-True ($ReleaseTag -ceq "v$Version") "ReleaseTag must be v$Version."
    Assert-True ($env:RUNNER_ARCH -ceq 'X64') "RUNNER_ARCH is '$env:RUNNER_ARCH', not X64."
    if ($Mode -ceq 'compact') {
        Assert-True ($BaseVersion -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "compact mode requires BaseVersion."
    }
    else {
        Assert-True (-not $BaseVersion) 'full-only mode must not pass a base version.'
        Assert-True (-not $BaseAssetsRoot) 'full-only mode must not pass base assets.'
    }
    foreach ($name in @('GH_TOKEN', 'GITHUB_TOKEN', 'CLIPPER_SIGNING_KEY', 'CLIPPER_SIGN_KEY_PATH', 'CLIPPER_SIGN_SOURCE')) {
        Assert-True (-not (Get-EnvValue $name)) "Credential variable $name is present in the packaged QA environment."
    }

    Assert-True ([bool]$env:LOCALAPPDATA) 'LOCALAPPDATA is not set.'
    $local = [string]$env:LOCALAPPDATA
    $script:InstallDir = Join-Path $local 'Programs\Clipper'
    $script:LauncherDir = Join-Path $local 'Programs\ClipperLauncher'
    $script:TxnRoot = Join-Path $local 'Clipper'
    $script:InstallExe = Join-Path $script:InstallDir 'Clipper.exe'
    $script:UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper'
    $script:PrimaryKey = 'HKCU:\Software\Clipper'
    $script:AppPathsKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe'

    $cleanProblems = New-Object System.Collections.ArrayList
    foreach ($key in @($script:UninstallKey, $script:PrimaryKey, $script:AppPathsKey)) {
        if (Test-Path -LiteralPath $key) { [void]$cleanProblems.Add('existing registry key ' + $key) }
    }
    foreach ($dir in @($script:InstallDir, $script:LauncherDir, $script:TxnRoot)) {
        if (Test-Path -LiteralPath $dir) { [void]$cleanProblems.Add('existing path ' + $dir) }
    }
    foreach ($name in @('Clipper', 'ClipperLauncher', 'Uninstall', 'Au_')) {
        if (@(Get-Process -Name $name -ErrorAction SilentlyContinue).Count -gt 0) {
            [void]$cleanProblems.Add('existing process ' + $name)
        }
    }
    if ($cleanProblems.Count -gt 0) {
        throw ('The hosted runner is not clean: ' + ($cleanProblems -join ' | '))
    }

    $python = Get-Command python -ErrorAction SilentlyContinue
    Assert-True ([bool]$python) 'python is not available on the runner.'
    $script:Python = $python.Source

    $script:Guard = [ordered]@{
        hosted_runner    = $true
        repository       = $env:GITHUB_REPOSITORY
        ref              = $env:GITHUB_REF
        event            = $env:GITHUB_EVENT_NAME
        runner           = $env:RUNNER_ENVIRONMENT
        os               = $env:RUNNER_OS
        arch             = $env:RUNNER_ARCH
        credentials      = 'absent'
        clean_profile    = $true
    }

    # --- Authenticate the exact signed target ------------------------------
    $releaseDir = Join-Path $SignedRoot 'release'
    $evidenceDir = Join-Path $SignedRoot 'evidence'
    $plan = Read-JsonFile (Join-Path $evidenceDir 'release-plan.json')
    Assert-True ([string]$plan.source_commit -ceq $SourceCommit) 'The signed plan is for a different source commit.'
    Assert-True ([string]$plan.version -ceq $Version) 'The signed plan is for a different version.'
    Assert-True ([string]$plan.mode -ceq $Mode) 'The signed plan is for a different mode.'
    Assert-True ([string]$plan.release_tag -ceq $ReleaseTag) 'The signed plan is for a different release tag.'
    Assert-True ([string]$plan.public_key -ceq $ExpectedPublicKey) 'The signed plan is for a different release key.'

    if (-not $StaticQaReport) { throw 'StaticQaReport is required; packaged QA must follow signed static QA.' }
    $static = Read-JsonFile $StaticQaReport
    Assert-True ([string]$static.kind -ceq 'clipper-signed-static-qa') 'The static QA report is not a signed static QA report.'
    Assert-True ($static.passed -eq $true) 'Signed static QA did not pass.'
    Assert-True ([string]$static.source_commit -ceq $SourceCommit) 'Signed static QA is for a different source commit.'
    Assert-True ([string]$static.version -ceq $Version) 'Signed static QA is for a different version.'
    Assert-True ([string]$static.mode -ceq $Mode) 'Signed static QA is for a different mode.'
    Assert-True ([string]$static.release_tag -ceq $ReleaseTag) 'Signed static QA is for a different release tag.'
    Assert-True ([string]$static.packaged_qa -ceq 'not_run') 'Signed static QA already claims packaged QA.'

    # Bind this report to the exact signed envelope bytes, not just to strings the
    # static report carries. The publisher re-checks these fields when present.
    $planPath = Join-Path $evidenceDir 'release-plan.json'
    $buildReportPath = Join-Path $evidenceDir 'build-report.json'
    $signingReportPath = Join-Path $evidenceDir 'signing-report.json'
    $script:PlanSha256 = Get-Sha256 $planPath
    $script:BuildReportSha256 = Get-Sha256 $buildReportPath
    $script:SigningReportSha256 = Get-Sha256 $signingReportPath
    Assert-Hex64 $script:PlanSha256 'plan_sha256'
    Assert-Hex64 $script:BuildReportSha256 'build_report_sha256'
    Assert-Hex64 $script:SigningReportSha256 'signing_report_sha256'
    Assert-True ([string]$static.plan_sha256 -ceq $script:PlanSha256) 'Signed static QA is not bound to the signed release plan bytes.'
    Assert-True ([string]$static.build_report_sha256 -ceq $script:BuildReportSha256) 'Signed static QA is not bound to the signed build report bytes.'
    Assert-True ([string]$static.signing_report_sha256 -ceq $script:SigningReportSha256) 'Signed static QA is not bound to the signed signing report bytes.'

    $versionedSums = Join-Path $releaseDir "SHA256SUMS-$Version.txt"
    $sums = Read-ChecksumMap $versionedSums
    $setup = Join-Path $releaseDir "ClipperSetup-$Version.exe"
    $portable = Join-Path $releaseDir "clipper-$Version-windows-x64-native.zip"
    $manifest = Join-Path $releaseDir "ClipperManifest-$Version.json"
    foreach ($artifact in @($setup, $portable, $manifest)) {
        $name = Split-Path $artifact -Leaf
        Assert-True ($sums.ContainsKey($name)) "SHA256SUMS-$Version.txt has no entry for $name."
        Assert-True (Test-Path -LiteralPath $artifact -PathType Leaf) "Release artifact is missing: $artifact"
        $actual = Get-Sha256 $artifact
        Assert-True ($actual -ceq $sums[$name]) "SHA-256 mismatch for ${name}: signed file says $($sums[$name]), the file is $actual."
        if ($name -ceq "ClipperSetup-$Version.exe") { $script:InstallerSha256 = $actual }
        if ($name -ceq "clipper-$Version-windows-x64-native.zip") { $script:PortableSha256 = $actual }
        if ($name -ceq "ClipperManifest-$Version.json") { $script:TargetManifestSha256 = $actual }
        if ($static.assets -and $static.assets.PSObject.Properties[$name]) {
            Assert-True ([string]$static.assets.PSObject.Properties[$name].Value.sha256 -ceq $actual) "Packaged QA target $name does not match the static QA asset digest."
        }
    }
    if ($Mode -ceq 'compact') {
        foreach ($pair in @(
            @("ClipperPayload-$Version.zip", 'PayloadSha256'),
            @("ClipperPayload-$Version.json", 'EnvelopeSha256'),
            @("ClipperManifest-$BaseVersion.json", 'BaseManifestSha256')
        )) {
            $name = [string]$pair[0]
            $path = Join-Path $releaseDir $name
            Assert-True ($sums.ContainsKey($name)) "SHA256SUMS-$Version.txt has no entry for $name."
            Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Release artifact is missing: $path"
            $actual = Get-Sha256 $path
            Assert-True ($actual -ceq $sums[$name]) "SHA-256 mismatch for ${name}: signed file says $($sums[$name]), the file is $actual."
            if ($static.assets -and $static.assets.PSObject.Properties[$name]) {
                Assert-True ([string]$static.assets.PSObject.Properties[$name].Value.sha256 -ceq $actual) "Packaged QA asset $name does not match the static QA digest."
            }
            Set-Variable -Scope Script -Name ([string]$pair[1]) -Value $actual
        }
    }

    Write-QaLog 'Re-running the signed-release gate over the exact target bytes'
    & $script:Python (Join-Path $script:RepoRoot 'packaging\verify_release.py') `
        --release-dir $releaseDir --version $Version --public-key $ExpectedPublicKey `
        --require-portable --require-manifest
    Assert-True ($LASTEXITCODE -eq 0) "packaging/verify_release.py failed ($LASTEXITCODE)."

    # --- Install, smoke, parity -------------------------------------------
    Write-QaLog 'Installing the exact signed target'
    $script:InstallAttempted = $true
    Invoke-SilentInstaller $setup "candidate installer $Version"
    Assert-InstalledVersion $Version "candidate installer $Version" $SourceCommit
    $script:Checks['install'] = $true

    Invoke-SmokeTest $script:InstallExe $script:InstallDir 'installed candidate'
    $script:Checks['smoke_test'] = $true

    Assert-PayloadParity $manifest $script:InstallDir 'installed'
    $script:Checks['payload_parity'] = $true

    Write-QaLog 'Verifying stable-launcher provisioning and exact bundle parity'
    $launcherMetaPath = Join-Path $evidenceDir 'ClipperLauncher.build.json'
    $launcherMeta = Read-JsonFile $launcherMetaPath
    Assert-True ([int]$launcherMeta.schema -eq 1) 'Unsupported launcher metadata schema.'
    Assert-True ([string]$launcherMeta.entry -ceq 'ClipperLauncher.exe') 'Launcher metadata has an unexpected entry point.'
    $launcherKeys = @($launcherMeta.pinned_public_keys | ForEach-Object { ([string]$_).ToLowerInvariant() })
    Assert-True ($launcherKeys.Count -eq 1 -and $launcherKeys[0] -ceq $ExpectedPublicKey) 'The launcher does not pin the release key.'
    $installedLauncherExe = Join-Path $script:LauncherDir 'ClipperLauncher.exe'
    $installedLauncherConfig = Join-Path $script:LauncherDir 'launcher.json'
    $installedLauncherMeta = Join-Path $script:LauncherDir 'ClipperLauncher.build.json'
    foreach ($path in @($installedLauncherExe, $installedLauncherConfig, $installedLauncherMeta)) {
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "The provisioned launcher is missing $path."
    }
    Assert-True ((Get-Sha256 $installedLauncherMeta) -ceq (Get-Sha256 $launcherMetaPath)) 'The installed launcher build metadata differs from the signed evidence.'
    $expectedLauncherFiles = @{}
    foreach ($file in @($launcherMeta.files)) {
        $relative = [string]$file.path
        $expectedLauncherFiles[(($relative -replace '\\', '/').ToLowerInvariant())] = $true
        $path = Join-Path $script:LauncherDir ($relative -replace '/', '\')
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "The installed launcher is missing $relative."
        Assert-True ([int64](Get-Item -LiteralPath $path).Length -eq [int64]$file.bytes) "Installed launcher size mismatch for $relative."
        Assert-True ((Get-Sha256 $path) -ceq ([string]$file.sha256).ToLowerInvariant()) "Installed launcher hash mismatch for $relative."
    }
    foreach ($item in @(Get-ChildItem -LiteralPath $script:LauncherDir -Recurse -File -Force)) {
        $relative = $item.FullName.Substring($script:LauncherDir.Length).TrimStart('\').Replace('\', '/')
        if ($relative -cin @('launcher.json', 'ClipperLauncher.build.json')) { continue }
        Assert-True ($expectedLauncherFiles.ContainsKey($relative.ToLowerInvariant())) "The installed launcher has an unexpected file: $relative"
    }
    $launcherConfig = Read-JsonFile $installedLauncherConfig
    Assert-True ([string]$launcherConfig.install_dir -ieq $script:InstallDir) 'launcher.json does not point at the install directory.'
    Assert-True ([string]$launcherConfig.transaction_root -ieq $script:TxnRoot) 'launcher.json does not point at the user state root.'
    $script:Checks['launcher_parity'] = $true

    Write-QaLog 'Verifying the portable tree against the same signed manifest'
    $portableRoot = Join-Path $script:ResolvedOutDir 'portable'
    Remove-Item -LiteralPath $portableRoot -Recurse -Force -ErrorAction SilentlyContinue
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($portable, $portableRoot)
    $portableExe = Join-Path $portableRoot 'Clipper.exe'
    Assert-True (Test-Path -LiteralPath $portableExe -PathType Leaf) 'Portable zip does not contain Clipper.exe at its root.'
    $portableInfo = (Get-Item -LiteralPath $portableExe).VersionInfo
    Assert-True ($portableInfo.FileVersion -eq $Version -and $portableInfo.ProductVersion -eq $Version) "Portable Clipper.exe reports '$($portableInfo.FileVersion)' / '$($portableInfo.ProductVersion)', expected $Version."
    $portableBuild = Join-Path $portableRoot 'BUILD_INFO.txt'
    Assert-True (Test-BuildInfoLine $portableBuild "Clipper $Version") 'Portable BUILD_INFO.txt does not report the exact version.'
    Assert-True (Test-BuildInfoLine $portableBuild "Commit: $SourceCommit") 'Portable BUILD_INFO.txt does not report the exact source commit.'
    Assert-PayloadParity $manifest $portableRoot 'portable'
    $script:Checks['portable_parity'] = $true
    Remove-Item -LiteralPath $portableRoot -Recurse -Force -ErrorAction SilentlyContinue

    # --- Uninstall with user sentinels ------------------------------------
    Write-QaLog 'Planting unrelated user sentinels and verifying silent uninstall'
    $enc = New-Object System.Text.UTF8Encoding($false)
    $sentinelRelative = @(
        'keep-me.txt',
        'userdata\notes.txt',
        'bin\user-sentinel.txt',
        'licenses\user-sentinel.txt'
    )
    $now = [DateTime]::UtcNow.ToString('o')
    New-Item -ItemType Directory -Force -Path (Join-Path $script:InstallDir 'userdata') | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $script:InstallDir 'bin') | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $script:InstallDir 'licenses') | Out-Null
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'keep-me.txt'), "user sentinel $now`n", $enc)
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'userdata\notes.txt'), "notes sentinel $now`n", $enc)
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'bin\user-sentinel.txt'), "bin sentinel $now`n", $enc)
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'licenses\user-sentinel.txt'), "license sentinel $now`n", $enc)
    $installSentinelMap = Get-SentinelMap -Relative $sentinelRelative -Root $script:InstallDir

    $txnSentinelRelative = @('qacheck-user-state\sentinel.bin')
    New-Item -ItemType Directory -Force -Path (Join-Path $script:TxnRoot 'qacheck-user-state') | Out-Null
    [IO.File]::WriteAllBytes((Join-Path $script:TxnRoot 'qacheck-user-state\sentinel.bin'), [byte[]](1..64))
    $txnSentinelMap = Get-SentinelMap -Relative $txnSentinelRelative -Root $script:TxnRoot

    $uninstaller = Join-Path $script:InstallDir 'Uninstall.exe'
    Assert-True (Test-Path -LiteralPath $uninstaller -PathType Leaf) "Uninstaller missing: $uninstaller"
    Write-QaLog "Running $uninstaller /S"
    $script:UninstallAttempted = $true
    $proc = Start-Process -FilePath $uninstaller -ArgumentList '/S' -PassThru
    try {
        if (-not $proc.WaitForExit(120000)) {
            Write-QaLog 'Uninstaller launcher did not exit within 120s; verifying removal state instead.'
        }
        else {
            Write-QaLog "Uninstaller launcher exit code: $($proc.ExitCode)"
        }
    }
    catch {
        Write-QaLog "Could not read the uninstaller launcher exit state ($($_.Exception.Message)); verifying removal state instead."
    }
    finally {
        try { $proc.Dispose() } catch { }
    }

    $deadline = (Get-Date).AddSeconds(300)
    do {
        Start-Sleep -Milliseconds 500
        $leftover = @()
        if (Test-Path -LiteralPath $script:InstallExe) { $leftover += 'Clipper.exe' }
        if (Test-Path -LiteralPath $uninstaller) { $leftover += 'Uninstall.exe' }
        if (Test-Path -LiteralPath (Join-Path $script:InstallDir '_internal')) { $leftover += '_internal' }
        if (Test-Path -LiteralPath $script:UninstallKey) { $leftover += 'uninstall registry key' }
        if (Test-Path -LiteralPath $script:PrimaryKey) { $leftover += 'Software\Clipper registry key' }
        if (Test-Path -LiteralPath $script:AppPathsKey) { $leftover += 'App Paths registry entry' }
        if (Test-Path -LiteralPath $script:LauncherDir) { $leftover += 'stable launcher directory' }
        $uninstallProcs = @(Get-Process -Name 'Uninstall', 'Au_*' -ErrorAction SilentlyContinue)
    } while (($leftover.Count -gt 0 -or $uninstallProcs.Count -gt 0) -and (Get-Date) -lt $deadline)

    if ($leftover.Count -gt 0) {
        throw "Uninstall of Clipper $Version did not remove: $($leftover -join ', ')."
    }
    if ($uninstallProcs.Count -gt 0) {
        throw "An uninstaller process was still running after 300 seconds: $($uninstallProcs[0].ProcessName)."
    }
    Write-QaLog 'Verifying no payload-managed file survived uninstall (constrained signed manifest)'
    $remaining = @(Get-ManifestLeftovers -ManifestPath $manifest -ExpectedSha256 $script:TargetManifestSha256 -ExpectedVersion $Version -Root $script:InstallDir)
    if ($remaining.Count -gt 0) {
        throw "Uninstall left payload-managed files behind: $($remaining | Select-Object -First 5 | ForEach-Object { $_ })"
    }
    Assert-SentinelMap -Expected $installSentinelMap -Root $script:InstallDir -Label 'Uninstall'
    Assert-SentinelMap -Expected $txnSentinelMap -Root $script:TxnRoot -Label 'Uninstall'
    $script:Checks['uninstall'] = $true
    $script:Checks['sentinels_preserved'] = $true
    Write-QaLog 'Uninstall verified: app-owned files, registry entries and launcher removed; user sentinels preserved'

    # --- Compact: authenticate the exact public base and prove the runtime --
    if ($Mode -ceq 'compact') {
        Write-QaLog "Authenticating the exact public compact base $BaseVersion"
        $base = $plan.base
        Assert-True ($null -ne $base) 'The signed plan has no compact base pins.'
        Assert-True ([string]$base.version -ceq $BaseVersion) 'The signed plan base version does not match BaseVersion.'
        Assert-True ([string]$base.release_tag -ceq "v$BaseVersion") 'The signed plan base tag does not match BaseVersion.'
        Assert-True ([bool]$BaseAssetsRoot) 'BaseAssetsRoot is required for compact mode.'
        Assert-True (Test-Path -LiteralPath $BaseAssetsRoot -PathType Container) "Base assets are missing: $BaseAssetsRoot"

        $baseSetup = Join-Path $BaseAssetsRoot "ClipperSetup-$BaseVersion.exe"
        $baseManifest = Join-Path $BaseAssetsRoot "ClipperManifest-$BaseVersion.json"
        $baseSums = Join-Path $BaseAssetsRoot "SHA256SUMS-$BaseVersion.txt"
        $baseSig = Join-Path $BaseAssetsRoot "SHA256SUMS-$BaseVersion.txt.sig"
        $basePortable = Join-Path $BaseAssetsRoot "clipper-$BaseVersion-windows-x64-native.zip"
        foreach ($path in @($baseSetup, $baseManifest, $baseSums, $baseSig, $basePortable)) {
            Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Base asset is missing: $path"
        }
        Assert-True ((Get-Sha256 $baseManifest) -ceq ([string]$base.manifest_sha256).ToLowerInvariant()) 'Base manifest does not match the dispatch pin.'
        Assert-True ((Get-Sha256 $baseSums) -ceq ([string]$base.checksums_sha256).ToLowerInvariant()) 'Base checksum file does not match the dispatch pin.'
        Assert-True ((Get-Sha256 $baseSig) -ceq ([string]$base.signature_sha256).ToLowerInvariant()) 'Base signature does not match the dispatch pin.'
        Assert-True ((Get-Sha256 $basePortable) -ceq ([string]$base.portable_sha256).ToLowerInvariant()) 'Base portable does not match the dispatch pin.'

        $signedBaseManifest = Join-Path $releaseDir "ClipperManifest-$BaseVersion.json"
        Assert-True (Test-Path -LiteralPath $signedBaseManifest -PathType Leaf) 'The signed compact release does not contain the base manifest.'
        Assert-True ((Get-Sha256 $signedBaseManifest) -ceq (Get-Sha256 $baseManifest)) 'The signed release base manifest differs from the public base manifest.'

        $basePayload = Join-Path $script:ResolvedOutDir 'base-payload'
        Remove-Item -LiteralPath $basePayload -Recurse -Force -ErrorAction SilentlyContinue
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($basePortable, $basePayload)

        $baseReportPath = Join-Path $script:ResolvedOutDir 'base-authenticate.json'
        $baseArgs = @(
            (Join-Path $PSScriptRoot 'verify_base_assets.py'),
            '--base-version', $BaseVersion,
            '--base-manifest', $baseManifest,
            '--base-payload', $basePayload,
            '--base-checksums', $baseSums,
            '--base-signature', $baseSig,
            '--base-portable', $basePortable,
            '--base-installer', $baseSetup,
            '--public-key', $ExpectedPublicKey,
            '--out', $baseReportPath
        )
        & $script:Python @baseArgs
        Assert-True ($LASTEXITCODE -eq 0) "Base authentication failed ($LASTEXITCODE)."
        $baseReport = Read-JsonFile $baseReportPath
        Assert-True ($baseReport.ok -eq $true) 'The base authentication report did not pass.'
        Assert-True ($baseReport.authenticated -eq $true) 'The public base checksums are not signed by the release key.'
        $script:Checks['base_authenticated'] = $true
        $script:BaseManifestSha256 = [string]$baseReport.manifest_sha256
        $script:BaseInstallerSha256 = [string]$baseReport.installer_sha256
        $script:BaseChecksumsSha256 = [string]$baseReport.checksums_sha256
        $script:BaseSignatureSha256 = [string]$baseReport.signature_sha256
        $script:BasePortableSha256 = [string]$baseReport.portable_sha256
        Assert-Hex64 $script:BaseManifestSha256 'base_manifest_sha256'
        Assert-Hex64 $script:BaseInstallerSha256 'base_installer_sha256'
        Assert-Hex64 $script:BaseChecksumsSha256 'base_checksums_sha256'
        Assert-Hex64 $script:BaseSignatureSha256 'base_signature_sha256'
        Assert-Hex64 $script:BasePortableSha256 'base_portable_sha256'
        Remove-Item -LiteralPath $basePayload -Recurse -Force -ErrorAction SilentlyContinue

        Invoke-CompactRuntimeProof `
            -ReleaseDir $releaseDir `
            -EvidenceDir $evidenceDir `
            -BaseAssetsRoot $BaseAssetsRoot `
            -BaseVersion $BaseVersion `
            -Version $Version `
            -SourceCommit $SourceCommit `
            -ReleaseTag $ReleaseTag `
            -ExpectedPublicKey $ExpectedPublicKey `
            -Repository $env:GITHUB_REPOSITORY `
            -StaticQa $static `
            -BaseReport $baseReport `
            -PlanBase $base
        if ($script:Checks['compact_runtime'] -ne $true) {
            Add-QaFailure 'Compact packaged runtime proof did not establish every required runtime check.'
        }
    }

    # --- Finish -----------------------------------------------------------
    Invoke-Cleanup
}
catch {
    $message = $_.Exception.Message
    if (-not $message) { $message = [string]$_ }
    Add-QaFailure ('Packaged QA aborted: ' + $message)
}
finally {
    try { Invoke-Cleanup } catch { Add-QaFailure ('cleanup threw: ' + $_.Exception.Message) }
}

Write-QaReportAndExit
