# Closes Clipper before an upgrade/uninstall. Used by the NSIS installer.
#
# The installer may run this script from a temporary directory so a failed
# upgrade never overwrites the live install. That means the install directory
# must be passed explicitly with -InstallDir. When the parameter is omitted,
# the helper only trusts its own directory, and only if Clipper.exe is there.
#
# Exit codes:
#   0  no Clipper process from the expected executable remains
#   1  a process from the expected path may still be running, or a Clipper.exe
#      process whose path cannot be read remains. Nothing unverified was killed.
#   2  the expected executable cannot be determined (bad or relocated call)
[CmdletBinding()]
param(
    [string]$InstallDir = '',
    [string]$LogPath = ''
)

$ErrorActionPreference = 'SilentlyContinue'

if ($LogPath) { $env:CLIPPER_CLOSE_LOG = $LogPath }

function Write-CloseLog([string]$message) {
    if ($env:CLIPPER_CLOSE_LOG) {
        Add-Content -LiteralPath $env:CLIPPER_CLOSE_LOG -Value "$(Get-Date -Format o) $message"
    }
}

function Get-NormalizedPath([string]$path) {
    if (-not $path) { return '' }
    try {
        return [System.IO.Path]::GetFullPath($path.Trim().Trim('"'))
    } catch {
        return $path.Trim().Trim('"')
    }
}

function Test-AbsoluteWindowsPath([string]$path) {
    # Path.IsPathRooted also accepts drive-relative "C:foo" and current-drive
    # "\foo" on PowerShell 5.1. Neither is a trustworthy target for an
    # installer, so require a drive-absolute or UNC form.
    if (-not $path) { return $false }
    if ($path -match '^[A-Za-z]:[\\/]') { return $true }
    if ($path -match '^\\\\[^\\/]+[\\/][^\\/]+') { return $true }
    return $false
}

$explicitInstallDir = $PSBoundParameters.ContainsKey('InstallDir')
if ($explicitInstallDir -and [string]::IsNullOrWhiteSpace($InstallDir)) {
    Write-CloseLog 'invalid call: -InstallDir was empty'
    exit 2
}
if (-not $explicitInstallDir) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'Clipper.exe') -PathType Leaf)) {
        Write-CloseLog "no -InstallDir and no Clipper.exe beside $PSScriptRoot"
        exit 2
    }
    $InstallDir = $PSScriptRoot
}
$installArg = $InstallDir.Trim().Trim('"')
if (-not (Test-AbsoluteWindowsPath $installArg)) {
    Write-CloseLog "InstallDir is not an absolute drive or UNC path: $InstallDir"
    exit 2
}
try {
    $installFull = [System.IO.Path]::GetFullPath($installArg)
} catch {
    Write-CloseLog "invalid InstallDir: $InstallDir"
    exit 2
}
try {
    $expectedFull = [System.IO.Path]::GetFullPath((Join-Path $installFull 'Clipper.exe'))
} catch {
    Write-CloseLog "could not derive Clipper.exe from $installFull"
    exit 2
}

$taskkill = Join-Path $env:SystemRoot 'System32\taskkill.exe'

function Get-ProcessPath([int]$ProcessId) {
    # CIM is not subject to the WOW64 limitation that can hide the Path of a
    # 64-bit process from a 32-bit PowerShell. Use it first, then Get-Process
    # only as a best-effort fallback.
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if ($cim -and $cim.ExecutablePath) { return [string]$cim.ExecutablePath }
    $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($process -and $process.Path) { return [string]$process.Path }
    return ''
}

function Get-ClipperSnapshot {
    # Only an exact executable path is a positive identity match. A Clipper.exe
    # whose path cannot be read is recorded as unknown; it is never guessed to
    # be this install and it is never terminated. QueryFailed means the process
    # list could not be read at all, which must never become a false all-clear.
    $verified = @()
    $unknown = @()
    $queryFailed = $false
    $items = @()
    try {
        $items = @(Get-CimInstance Win32_Process -Filter "Name = 'Clipper.exe'" -ErrorAction Stop)
    } catch {
        $cimFailed = $true
    }

    if ($cimFailed) {
        Write-CloseLog 'CIM process query failed; falling back to Get-Process'
        # Enumerate all processes: requesting a missing name throws, which would
        # be indistinguishable from an enumeration failure.
        $all = @(Get-Process -ErrorAction SilentlyContinue)
        if ($all.Count -eq 0) {
            Write-CloseLog 'Get-Process fallback returned no processes; cannot confirm close'
            return [pscustomobject]@{
                Verified = @()
                Unknown = @()
                QueryFailed = $true
            }
        }
        foreach ($process in @($all | Where-Object { $_.ProcessName -ieq 'Clipper' })) {
            $path = ''
            try { $path = [string]$process.Path } catch { $path = '' }
            if (-not $path) {
                $unknown += [pscustomobject]@{
                    Id = [int]$process.Id
                    CreationDate = $null
                    Path = ''
                }
                continue
            }
            $normalized = Get-NormalizedPath $path
            if ($normalized -ieq $expectedFull) {
                $verified += [pscustomobject]@{
                    Id = [int]$process.Id
                    CreationDate = $null
                    Path = $normalized
                }
            }
            # A readable path that differs belongs to another program.
        }
        return [pscustomobject]@{
            Verified = @($verified)
            Unknown = @($unknown)
            QueryFailed = $false
        }
    }

    foreach ($item in $items) {
        $path = [string]$item.ExecutablePath
        if (-not $path) { $path = Get-ProcessPath ([int]$item.ProcessId) }
        $normalized = Get-NormalizedPath $path
        if (-not $normalized) {
            $unknown += [pscustomobject]@{
                Id = [int]$item.ProcessId
                CreationDate = $item.CreationDate
                Path = ''
            }
            continue
        }
        if ($normalized -ieq $expectedFull) {
            $verified += [pscustomobject]@{
                Id = [int]$item.ProcessId
                CreationDate = $item.CreationDate
                Path = $normalized
            }
        }
        # A readable path that differs belongs to another program.
    }
    return [pscustomobject]@{
        Verified = @($verified)
        Unknown = @($unknown)
        QueryFailed = $false
    }
}

function Test-SameProcess($entry) {
    # Re-check identity immediately before every destructive action. This
    # narrows the PID-reuse window to as small as practical.
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $($entry.Id)" -ErrorAction SilentlyContinue
    if ($cim) {
        if ($cim.Name -ine 'Clipper.exe') { return $false }
        $path = [string]$cim.ExecutablePath
        if (-not $path) { $path = Get-ProcessPath ([int]$entry.Id) }
        if (-not $path) { return $false }
        if ((Get-NormalizedPath $path) -ine $expectedFull) { return $false }
        if ($entry.CreationDate -and $cim.CreationDate -and
            ([datetime]$entry.CreationDate -ne [datetime]$cim.CreationDate)) {
            return $false
        }
        return $true
    }

    # CIM no longer sees the PID. Verify through Get-Process, but only when a
    # readable path positively identifies the expected executable.
    $process = Get-Process -Id $entry.Id -ErrorAction SilentlyContinue
    if (-not $process) { return $false }
    $path = ''
    try { $path = [string]$process.Path } catch { $path = '' }
    if (-not $path) { return $false }
    return (Get-NormalizedPath $path) -ieq $expectedFull
}

$snapshot = Get-ClipperSnapshot
$verified = @($snapshot.Verified)
$unknown = @($snapshot.Unknown)
Write-CloseLog "root=$PSScriptRoot install=$installFull expected=$expectedFull verified=$($verified.Count) unknown=$($unknown.Count) queryFailed=$($snapshot.QueryFailed)"

if ($snapshot.QueryFailed) {
    # Neither CIM nor Get-Process could list processes. Reporting "cleared"
    # here would be a false all-clear.
    Write-CloseLog 'process state could not be read; close cannot be confirmed'
    exit 1
}
if ($verified.Count -eq 0) {
    if ($unknown.Count -gt 0) {
        Write-CloseLog 'a Clipper.exe with an unreadable path remains; close cannot be confirmed'
        exit 1
    }
    Write-CloseLog 'no matching Clipper process is running'
    exit 0
}

foreach ($entry in $verified) {
    if (-not (Test-SameProcess $entry)) {
        Write-CloseLog "skipping CloseMainWindow pid=$($entry.Id); identity changed"
        continue
    }
    $process = Get-Process -Id $entry.Id -ErrorAction SilentlyContinue
    if ($process) {
        $process.Refresh()
        $closed = $process.CloseMainWindow()
        Write-CloseLog "CloseMainWindow pid=$($entry.Id) result=$closed"
    }
}

$deadline = (Get-Date).AddSeconds(8)
while ((Get-Date) -lt $deadline) {
    $snapshot = Get-ClipperSnapshot
    if (@($snapshot.Verified).Count -eq 0) { break }
    Start-Sleep -Milliseconds 250
}
Write-CloseLog "after graceful wait verified=$(@($snapshot.Verified).Count) unknown=$(@($snapshot.Unknown).Count)"

# CloseMainWindow can report a zero main-window handle for a just-started
# PyInstaller process. Give the OS one more graceful WM_CLOSE attempt before
# resorting to /F. Every PID is re-verified first.
foreach ($entry in @($snapshot.Verified)) {
    if (-not (Test-SameProcess $entry)) {
        Write-CloseLog "skipping graceful taskkill pid=$($entry.Id); identity changed"
        continue
    }
    Write-CloseLog "graceful taskkill pid=$($entry.Id)"
    & $taskkill /PID $entry.Id /T | Out-Null
}
Start-Sleep -Seconds 3

$snapshot = Get-ClipperSnapshot
foreach ($entry in @($snapshot.Verified)) {
    if (-not (Test-SameProcess $entry)) {
        Write-CloseLog "skipping force taskkill pid=$($entry.Id); identity changed"
        continue
    }
    Write-CloseLog "force taskkill pid=$($entry.Id)"
    & $taskkill /F /PID $entry.Id /T | Out-Null
}
Start-Sleep -Seconds 1

# A failed query must not be mistaken for "everything closed". QueryFailed in
# the final snapshot also keeps us from looping on an unreadable process list.
$deadline = (Get-Date).AddSeconds(3)
while ((Get-Date) -lt $deadline) {
    $snapshot = Get-ClipperSnapshot
    if ($snapshot.QueryFailed) { break }
    if (@($snapshot.Verified).Count -eq 0 -and @($snapshot.Unknown).Count -eq 0) { break }
    Start-Sleep -Milliseconds 250
}

$finalVerified = @($snapshot.Verified).Count
$finalUnknown = @($snapshot.Unknown).Count
if ($snapshot.QueryFailed) {
    Write-CloseLog 'final process state could not be read; close cannot be confirmed'
    exit 1
}
if ($finalVerified -gt 0 -or $finalUnknown -gt 0) {
    Write-CloseLog "close not confirmed verified=$finalVerified unknown=$finalUnknown"
    exit 1
}
Write-CloseLog 'closed'
# Give Windows a moment to unload the app's DLLs before the installer removes
# _internal. Without this, a just-closed Clipper can leave locked files behind.
Start-Sleep -Seconds 2
exit 0
