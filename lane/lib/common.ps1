# common.ps1 - shared helpers for the Clipper 0.9.11 production compact lane.
# ASCII only. PowerShell 5.1 compatible. No product code is imported here.

$script:DetailDir = if ($env:RUNNER_TEMP) { Join-Path $env:RUNNER_TEMP 'clipper-common' } else { [IO.Path]::GetTempPath() }
$script:OutDir    = $script:DetailDir
$script:LogDir    = Join-Path $script:DetailDir 'logs'
$script:WorkDir   = $null
$script:CleanPSModulePath = $null
$script:RunId     = 'unknown'
$script:Results   = New-Object System.Collections.ArrayList
$script:Failures  = New-Object System.Collections.ArrayList
$script:Defects   = New-Object System.Collections.ArrayList
$script:Blocked   = New-Object System.Collections.ArrayList

function Now-Utc { return ([DateTime]::UtcNow.ToString('o')) }

function Initialize-Output {
    param([string]$RunId)
    $script:RunId = $RunId
    New-Item -ItemType Directory -Force -Path $script:DetailDir | Out-Null
    New-Item -ItemType Directory -Force -Path $script:LogDir | Out-Null
}

function Write-Log {
    param([string]$Message)
    $line = ('{0} {1}' -f (Now-Utc), $Message)
    $log = Join-Path $script:OutDir 'phases.log'
    try {
        if (Test-Path -LiteralPath $log) {
            if ((Get-Item -LiteralPath $log).Length -gt 4MB) {
                Move-Item -LiteralPath $log -Destination ($log + '.1') -Force
            }
        }
    } catch { }
    try { Add-Content -LiteralPath $log -Value $line -Encoding Ascii } catch { }
    Write-Host $line
}

function Write-ProgressSnapshot {
    param([string]$Phase, [string]$Name, [string]$Status, [string]$Detail)
    $target = Join-Path $script:OutDir 'progress.json'
    $text = [string]$Detail
    if ($text.Length -gt 500) { $text = $text.Substring(0, 500) }
    $snap = [ordered]@{
        run_id  = $script:RunId
        time    = (Now-Utc)
        phase   = $Phase
        name    = $Name
        status  = $Status
        detail  = ($text -replace "`r?`n", ' ')
        results = $script:Results.Count
    }
    try {
        $enc = New-Object System.Text.UTF8Encoding($false)
        $json = $snap | ConvertTo-Json -Compress -Depth 4
        $partial = $target + '.part'
        [IO.File]::WriteAllText($partial, $json, $enc)
        Move-Item -LiteralPath $partial -Destination $target -Force
    } catch { }
}

function Add-Result {
    param(
        [string]$Phase,
        [string]$Name,
        [string]$Status,
        [string]$Detail = '',
        [hashtable]$Data = @{}
    )
    $rec = [ordered]@{
        run_id = $script:RunId
        time   = (Now-Utc)
        phase  = $Phase
        name   = $Name
        status = $Status
        detail = $Detail
        data   = $Data
    }
    [void]$script:Results.Add($rec)
    try {
        $json = $rec | ConvertTo-Json -Depth 8 -Compress
        $enc = New-Object System.Text.UTF8Encoding($false)
        [IO.File]::AppendAllText((Join-Path $script:OutDir 'results.jsonl'), ($json + "`n"), $enc)
    } catch { }
    Write-Log ('[{0}] {1} :: {2} :: {3}' -f $Phase, $Name, $Status, $Detail)
    Write-ProgressSnapshot -Phase $Phase -Name $Name -Status $Status -Detail $Detail
    if ($Status -eq 'FAIL')     { [void]$script:Failures.Add(('{0}::{1} {2}' -f $Phase, $Name, $Detail)) }
    if ($Status -eq 'OBSERVED') { [void]$script:Defects.Add(('{0}::{1} {2}' -f $Phase, $Name, $Detail)) }
    if ($Status -eq 'BLOCKED')  { [void]$script:Blocked.Add(('{0}::{1} {2}' -f $Phase, $Name, $Detail)) }
}

function Read-Json {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try { return (Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json) } catch { return $null }
}

function Write-Json {
    param([string]$Path, [object]$Value, [int]$Depth = 14)
    $json = $Value | ConvertTo-Json -Depth $Depth
    $enc = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($Path, $json, $enc)
}

function Get-Sha256 {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() } catch { return $null }
}

function Invoke-Bounded {
    param(
        [string]$File,
        [string]$ArgStr = '',
        [int]$TimeoutSec = 300,
        [string]$Cwd = $null,
        [switch]$KillOnTimeout,
        [switch]$CleanProductEnvironment
    )
    $leaf = [IO.Path]::GetFileNameWithoutExtension($File)
    $tag = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $o = Join-Path $script:LogDir ('{0}-{1}.out.txt' -f $leaf, $tag)
    $e = Join-Path $script:LogDir ('{0}-{1}.err.txt' -f $leaf, $tag)
    $sp = @{
        FilePath               = $File
        PassThru               = $true
        NoNewWindow            = $true
        RedirectStandardOutput = $o
        RedirectStandardError  = $e
    }
    if ($ArgStr) { $sp['ArgumentList'] = $ArgStr }
    if (-not $Cwd -and $script:WorkDir -and (Test-Path -LiteralPath $script:WorkDir)) { $Cwd = $script:WorkDir }
    if ($Cwd)    { $sp['WorkingDirectory'] = $Cwd }
    # Scoped only around CreateProcess: the product tree inherits the verified
    # Windows Desktop module path, while the pwsh harness keeps its own path.
    $savedModulePath = $null
    if ($CleanProductEnvironment -and $script:CleanPSModulePath) {
        $savedModulePath = $env:PSModulePath
        $env:PSModulePath = [string]$script:CleanPSModulePath
    }
    try {
        $p = Start-Process @sp
    } finally {
        if ($null -ne $savedModulePath) { $env:PSModulePath = $savedModulePath }
    }
    $exited = $p.WaitForExit($TimeoutSec * 1000)
    if (-not $exited -and $KillOnTimeout) {
        try { & taskkill.exe /PID $p.Id /T /F | Out-Null } catch { try { $p.Kill() } catch { } }
        $exited = $p.WaitForExit(5000)
    }
    $code = $null
    if ($exited) { try { $code = $p.ExitCode } catch { } }
    $stdout = ''
    $stderr = ''
    foreach ($pair in @(@($o, 'stdout'), @($e, 'stderr'))) {
        $lf = $pair[0]
        try {
            if (Test-Path -LiteralPath $lf) {
                $info = Get-Item -LiteralPath $lf
                if ($info.Length -le 2MB) {
                    $text = Get-Content -LiteralPath $lf -Raw
                } else {
                    $text = (Get-Content -LiteralPath $lf -Tail 200) -join "`n"
                    [IO.File]::WriteAllText($lf, $text, (New-Object System.Text.UTF8Encoding($false)))
                }
                if ($pair[1] -eq 'stdout') { $stdout = $text } else { $stderr = $text }
            }
        } catch { }
    }
    return [pscustomobject]@{
        exit      = $code
        timed_out = (-not $exited)
        stdout    = $stdout
        stderr    = $stderr
        pid       = $p.Id
    }
}

function Get-RegValue {
    param([string]$Key, [string]$Name)
    try {
        $v = Get-ItemProperty -LiteralPath $Key -Name $Name -ErrorAction Stop
        return [string]$v.$Name
    } catch { return $null }
}

function Test-RegKey {
    param([string]$Key)
    return (Test-Path -LiteralPath $Key)
}

function Get-BuildInfoVersion {
    param([string]$Root)
    $p = Join-Path $Root 'BUILD_INFO.txt'
    if (-not (Test-Path -LiteralPath $p)) { return $null }
    $first = Get-Content -LiteralPath $p -TotalCount 1
    if ($first -match '^Clipper\s+(\S+)') { return $matches[1] }
    return $null
}

function Get-ExeVersion {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try { return (Get-Item -LiteralPath $Path).VersionInfo.FileVersion } catch { return $null }
}

function Copy-Tree {
    param([string]$Source, [string]$Dest)
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    Copy-Item -Path (Join-Path $Source '*') -Destination $Dest -Recurse -Force -ErrorAction Stop
}

function Remove-Tree {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $true }
    for ($i = 0; $i -lt 6; $i++) {
        try {
            Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop
            return $true
        } catch { Start-Sleep -Seconds 1 }
    }
    return (-not (Test-Path -LiteralPath $Path))
}

function Get-SentinelMap {
    param([string]$Root, [string[]]$Relative)
    $map = @{}
    foreach ($r in $Relative) {
        $p = Join-Path $Root ($r -replace '/', '\')
        $map[$r] = (Get-Sha256 $p)
    }
    return $map
}

function Compare-SentinelMap {
    param([string]$Root, [hashtable]$Expected)
    $missing = @()
    $changed = @()
    foreach ($k in $Expected.Keys) {
        $p = Join-Path $Root ($k -replace '/', '\')
        if (-not (Test-Path -LiteralPath $p)) { $missing += $k; continue }
        if ((Get-Sha256 $p) -ne $Expected[$k]) { $changed += $k }
    }
    return [pscustomobject]@{
        ok      = (($missing.Count -eq 0) -and ($changed.Count -eq 0))
        missing = $missing
        changed = $changed
    }
}

function Get-ClipperProcesses {
    param([string]$Name = 'Clipper.exe')
    return @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq ([IO.Path]::GetFileNameWithoutExtension($Name)) })
}

function Stop-ClipperProcesses {
    $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Clipper' })
    foreach ($proc in $procs) {
        try { $proc.CloseMainWindow() | Out-Null } catch { }
    }
    Start-Sleep -Milliseconds 800
    $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Clipper' })
    foreach ($proc in $procs) { try { Stop-Process -Id $proc.Id -Force } catch { } }
}
