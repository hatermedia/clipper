# process_watch.ps1 - sampled process evidence for one compact QA window.
# Records every distinct matching process, its parent and command line, and the
# maximum concurrent count. Read-only: it never starts or stops anything.

param(
    [Parameter(Mandatory = $true)][string]$OutFile,
    [string]$NamePattern = '^ClipperSetup',
    [int]$DurationSeconds = 1800,
    [int]$IntervalMs = 200,
    [string]$StopFile = ''
)

$ErrorActionPreference = 'Continue'
$distinct = @{}
$maxConcurrent = 0
$deadline = (Get-Date).AddSeconds($DurationSeconds)

while ((Get-Date) -lt $deadline) {
    if ($StopFile -and (Test-Path -LiteralPath $StopFile)) { break }
    $items = @()
    try {
        $items = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object { $_.Name -match $NamePattern })
    }
    catch {
        $items = @()
    }
    $pids = @($items | ForEach-Object { [int]$_.ProcessId })
    if ($pids.Count -gt $maxConcurrent) { $maxConcurrent = $pids.Count }
    foreach ($item in $items) {
        $key = [string]$item.ProcessId
        if (-not $distinct.ContainsKey($key)) {
            $createdUtc = $null
            try { $createdUtc = ([datetime]$item.CreationDate).ToUniversalTime().ToString('o') } catch { }
            $distinct[$key] = [ordered]@{
                pid = [int]$item.ProcessId
                parent_process_id = [int]$item.ParentProcessId
                name = [string]$item.Name
                command_line = [string]$item.CommandLine
                creation_utc = $createdUtc
                executable_path = [string]$item.ExecutablePath
                first_seen = (Get-Date).ToUniversalTime().ToString('o')
            }
        }
    }
    Start-Sleep -Milliseconds $IntervalMs
}

$result = [ordered]@{
    ok = $true
    name_pattern = $NamePattern
    max_concurrent = $maxConcurrent
    distinct_count = $distinct.Count
    distinct = @($distinct.Values)
}
$result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $OutFile -Encoding utf8NoBOM
Write-Host ('process-watch distinct=' + $distinct.Count + ' max=' + $maxConcurrent)
exit 0
