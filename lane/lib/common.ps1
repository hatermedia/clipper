# common.ps1 - shared helpers for the Clipper external acceptance harness.
# ASCII only. PowerShell 5.1 compatible. No product code is imported.

$script:InDir    = 'C:\input'
$script:ShareDir = 'C:\output'
$script:DetailDir = 'C:\e2e-local'
$script:OutDir   = $script:DetailDir
$script:LogDir   = Join-Path $script:DetailDir 'logs'
$script:RunId    = 'unknown'
$script:Results  = New-Object System.Collections.ArrayList
$script:Failures = New-Object System.Collections.ArrayList
$script:Defects  = New-Object System.Collections.ArrayList
$script:Blocked  = New-Object System.Collections.ArrayList
$script:MirrorPid = $null

function Stop-CheckpointMirror {
    if ($script:MirrorPid) {
        try { Stop-Process -Id $script:MirrorPid -Force -ErrorAction SilentlyContinue } catch { }
        $script:MirrorPid = $null
    }
}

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
    param([string]$Path, [object]$Value, [int]$Depth = 12)
    $json = $Value | ConvertTo-Json -Depth $Depth
    $enc = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($Path, $json, $enc)
}

function Publish-ShareSummary {
    param([object]$Value)
    try {
        $json = $Value | ConvertTo-Json -Depth 12
        if ($json.Length -gt 131072) {
            $json = $json.Substring(0, 131072)
        }
        $enc = New-Object System.Text.UTF8Encoding($false)
        $target = Join-Path $script:ShareDir 'summary.json'
        $partial = $target + '.part'
        [IO.File]::WriteAllText($partial, $json, $enc)
        Move-Item -LiteralPath $partial -Destination $target -Force
    } catch { }
}

function Get-Sha256 {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLower() } catch { return $null }
}

function Invoke-Bounded {
    param(
        [string]$File,
        [string]$ArgStr = '',
        [int]$TimeoutSec = 300,
        [string]$Cwd = $null,
        [switch]$KillOnTimeout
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
    $p = Start-Process @sp
    $exited = $p.WaitForExit($TimeoutSec * 1000)
    if (-not $exited -and $KillOnTimeout) {
        try { $p.Kill() } catch { }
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

function Test-NetworkReachable {
    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $task = $client.ConnectAsync('1.1.1.1', 443)
        if ($task.Wait(2500)) { return $true }
        return $false
    } catch {
        return $false
    } finally {
        if ($client) { try { $client.Close() } catch { } }
    }
}

function Invoke-ContextGate {
    param([string]$RunId)
    $fail = New-Object System.Collections.ArrayList
    $warn = New-Object System.Collections.ArrayList

    if ($env:USERNAME -ne 'WDAGUtilityAccount') { [void]$fail.Add("account is '$env:USERNAME', expected WDAGUtilityAccount") }
    if (-not $env:USERPROFILE -or -not ($env:USERPROFILE -like 'C:\Users\WDAGUtilityAccount*')) {
        [void]$fail.Add("user profile is '$env:USERPROFILE'")
    }

    $ctx = Read-Json (Join-Path $script:InDir 'CONTEXT.json')
    if (-not $ctx) {
        [void]$fail.Add('CONTEXT.json missing or unreadable')
    } elseif ([string]$ctx.run_id -ne $RunId) {
        [void]$fail.Add("CONTEXT.run_id '$($ctx.run_id)' does not match '$RunId'")
    }

    $roProbe = Join-Path $script:InDir '__ro_write_probe'
    $roWrote = $false
    try {
        [IO.File]::WriteAllText($roProbe, 'probe')
        $roWrote = $true
    } catch { $roWrote = $false }
    if ($roWrote) {
        [void]$fail.Add('C:\input is writable; expected a read-only mount')
        try { Remove-Item -LiteralPath $roProbe -Force } catch { }
    }

    $rwProbe = Join-Path $script:ShareDir '__rw_write_probe'
    $rwOk = $false
    try {
        [IO.File]::WriteAllText($rwProbe, 'probe')
        $rwOk = (Test-Path -LiteralPath $rwProbe)
        Remove-Item -LiteralPath $rwProbe -Force
    } catch { $rwOk = $false }
    if (-not $rwOk) { [void]$fail.Add('C:\output is not writable') }

    $detailProbe = Join-Path $script:DetailDir '__detail_write_probe'
    $detailOk = $false
    try {
        [IO.File]::WriteAllText($detailProbe, 'probe')
        $detailOk = (Test-Path -LiteralPath $detailProbe)
        Remove-Item -LiteralPath $detailProbe -Force
    } catch { $detailOk = $false }
    if (-not $detailOk) { [void]$fail.Add('guest-local detail path C:\e2e-local is not writable') }
    $detailLower = $script:DetailDir.ToLowerInvariant()
    if ($detailLower.StartsWith('c:\input') -or $detailLower.StartsWith('c:\output')) {
        [void]$fail.Add('guest-local detail path overlaps a mapped folder: ' + $script:DetailDir)
    }

    if (Test-Path -LiteralPath 'C:\Users\ADMIN') { [void]$fail.Add('host user profile is visible: C:\Users\ADMIN') }
    # Extra share-style paths are recorded, not a hard block: the harness never
    # reads or writes them. An unrelated share must not prevent the run.
    foreach ($p in @('C:\share-in', 'C:\share-out', 'C:\host', 'C:\host-share')) {
        if (Test-Path -LiteralPath $p) { [void]$warn.Add("share-like path is visible but unused: $p") }
    }

    $drives = @(Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue |
        Where-Object { $_.Root -match '^[A-Za-z]:\\$' } |
        ForEach-Object { $_.Root.ToUpperInvariant() })
    $extra = @($drives | Where-Object { $_ -ne 'C:\' })
    if ($extra.Count -gt 0) { [void]$fail.Add(('unexpected filesystem drives: {0}' -f ($extra -join ','))) }

    $lock = Join-Path $script:ShareDir 'session.lock'
    if (Test-Path -LiteralPath $lock) { [void]$fail.Add('session.lock already exists; this is not a first run') }

    $net = Test-NetworkReachable
    if ($net) { [void]$fail.Add('outbound TCP 443 succeeded; networking must be disabled') }

    return [pscustomobject]@{
        ok       = ($fail.Count -eq 0)
        failures = @($fail)
        warnings = @($warn)
        network  = $net
        drives   = $drives
    }
}

function Write-Refused {
    param([string]$Reason, [object]$Gate = $null)
    $payload = [ordered]@{
        run_id   = $script:RunId
        refused  = $true
        reason   = $Reason
        gate     = $Gate
        time     = (Now-Utc)
    }
    try { Write-Json (Join-Path $script:DetailDir 'REFUSED.json') $payload } catch { }
    try { Write-Json (Join-Path $script:ShareDir 'REFUSED.json') $payload } catch { }
    try {
        $enc = New-Object System.Text.UTF8Encoding($false)
        [IO.File]::WriteAllText((Join-Path $script:ShareDir 'session.lock'), ('REFUSED ' + (Now-Utc)), $enc)
    } catch { }
}
