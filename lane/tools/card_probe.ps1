# card_probe.ps1 - observe the real ClipperUpdateCard while a compact apply runs.
# QA-only. It never clicks, never launches the app and never writes product state.
# It polls Win32 windows belonging to the launcher/app process, reads the two
# native STATIC lines (IDs 103/104) and the progress bar, and saves PNGs.

param(
    [Parameter(Mandatory = $true)][string]$OutputDir,
    [int]$ProcessId = 0,
    [int]$DurationSeconds = 300,
    [int]$IntervalMs = 250,
    [string]$Title = 'Clipper update',
    [string]$StopFile = ''
)

$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$jsonPath = Join-Path $OutputDir 'card-samples.json'
$pngDir = Join-Path $OutputDir 'png'
New-Item -ItemType Directory -Force -Path $pngDir | Out-Null

if (-not ('QaCardWin32' -as [type])) {
    Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Runtime.InteropServices;

public static class QaCardWin32
{
    public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr parent, EnumProc cb, IntPtr lParam);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr h, int id);
    [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
    [DllImport("user32.dll")] public static extern IntPtr GetWindowDC(IntPtr h);
    [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr h, IntPtr dc);
    [DllImport("gdi32.dll")] public static extern IntPtr CreateCompatibleDC(IntPtr dc);
    [DllImport("gdi32.dll")] public static extern IntPtr CreateCompatibleBitmap(IntPtr dc, int w, int h);
    [DllImport("gdi32.dll")] public static extern IntPtr SelectObject(IntPtr dc, IntPtr obj);
    [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr obj);
    [DllImport("gdi32.dll")] public static extern bool DeleteDC(IntPtr dc);
}
"@
}

function Get-Text([IntPtr]$Handle) {
    if ($Handle -eq [IntPtr]::Zero) { return '' }
    $sb = New-Object System.Text.StringBuilder 1024
    [void][QaCardWin32]::GetWindowText($Handle, $sb, $sb.Capacity)
    return $sb.ToString()
}

function Get-Class([IntPtr]$Handle) {
    $sb = New-Object System.Text.StringBuilder 256
    [void][QaCardWin32]::GetClassName($Handle, $sb, $sb.Capacity)
    return $sb.ToString()
}

function Get-ProcessId([IntPtr]$Handle) {
    $pidValue = [uint32]0
    [void][QaCardWin32]::GetWindowThreadProcessId($Handle, [ref]$pidValue)
    return [int]$pidValue
}

function Find-Card([int]$WantedPid, [string]$WantedTitle) {
    $script:found = [IntPtr]::Zero
    $callback = [QaCardWin32+EnumProc]{
        param([IntPtr]$hwnd, [IntPtr]$lparam)
        if (-not [QaCardWin32]::IsWindowVisible($hwnd)) { return $true }
        $text = Get-Text $hwnd
        if ($text -ne $WantedTitle) { return $true }
        if ($WantedPid -gt 0 -and (Get-ProcessId $hwnd) -ne $WantedPid) { return $true }
        $script:found = $hwnd
        return $false
    }
    [void][QaCardWin32]::EnumWindows($callback, [IntPtr]::Zero)
    return $script:found
}

function Get-Progress([IntPtr]$Card) {
    $script:bar = [IntPtr]::Zero
    $callback = [QaCardWin32+EnumProc]{
        param([IntPtr]$hwnd, [IntPtr]$lparam)
        if ((Get-Class $hwnd) -ieq 'msctls_progress32') { $script:bar = $hwnd; return $false }
        return $true
    }
    [void][QaCardWin32]::EnumChildWindows($Card, $callback, [IntPtr]::Zero)
    if ($script:bar -eq [IntPtr]::Zero) {
        return [ordered]@{ present = $false; position = 0; minimum = 0; maximum = 0; determinate = $false }
    }
    $pos = [int][QaCardWin32]::SendMessage($script:bar, 0x0408, [IntPtr]::Zero, [IntPtr]::Zero)
    $min = [int][QaCardWin32]::SendMessage($script:bar, 0x0400, [IntPtr]::Zero, [IntPtr]::Zero)
    $max = [int][QaCardWin32]::SendMessage($script:bar, 0x0400, [IntPtr]1, [IntPtr]::Zero)
    return [ordered]@{
        present = $true
        hwnd = [long]$script:bar
        position = $pos
        minimum = $min
        maximum = $max
        determinate = (($max -gt $min) -and ($pos -gt $min) -and ($pos -lt $max))
    }
}

function Save-CardPng([IntPtr]$Card, [string]$Path) {
    $rect = [QaCardWin32+RECT]::new()
    if (-not [QaCardWin32]::GetWindowRect($Card, [ref]$rect)) { return $false }
    $width = $rect.Right - $rect.Left
    $height = $rect.Bottom - $rect.Top
    if ($width -le 0 -or $height -le 0) { return $false }
    $screenDc = [QaCardWin32]::GetWindowDC($Card)
    $memDc = [QaCardWin32]::CreateCompatibleDC($screenDc)
    $bitmap = [QaCardWin32]::CreateCompatibleBitmap($screenDc, $width, $height)
    $old = [QaCardWin32]::SelectObject($memDc, $bitmap)
    try {
        [void][QaCardWin32]::PrintWindow($Card, $memDc, 2)
        $image = [System.Drawing.Image]::FromHbitmap($bitmap)
        try { $image.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png) } finally { $image.Dispose() }
        return $true
    } finally {
        [void][QaCardWin32]::SelectObject($memDc, $old)
        [void][QaCardWin32]::DeleteObject($bitmap)
        [void][QaCardWin32]::DeleteDC($memDc)
        [void][QaCardWin32]::ReleaseDC($Card, $screenDc)
    }
}

Add-Type -AssemblyName System.Drawing
$samples = New-Object System.Collections.ArrayList
$pngs = New-Object System.Collections.ArrayList
$phaseValues = New-Object System.Collections.ArrayList
$percentValues = New-Object System.Collections.ArrayList
$determinateCount = 0
$seenWindow = $false
$deadline = (Get-Date).AddSeconds($DurationSeconds)
$lastPhase = $null
$lastPng = [DateTime]::MinValue

while ((Get-Date) -lt $deadline) {
    if ($StopFile -and (Test-Path -LiteralPath $StopFile)) { break }
    $card = Find-Card -WantedPid $ProcessId -WantedTitle $Title
    if ($card -ne [IntPtr]::Zero) {
        $seenWindow = $true
        $phase = Get-Text ([QaCardWin32]::GetDlgItem($card, 103))
        $status = Get-Text ([QaCardWin32]::GetDlgItem($card, 104))
        $progress = Get-Progress $card
        $percent = $null
        if ($status -match '(?<pct>\d{1,3})\s*%') { $percent = [int]$matches['pct'] }
        $ownerPid = Get-ProcessId $card
        $owner = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
        $sample = [ordered]@{
            time = (Get-Date).ToUniversalTime().ToString('o')
            hwnd = [long]$card
            pid = $ownerPid
            process_name = $(if ($owner) { [string]$owner.ProcessName } else { '' })
            executable_path = $(if ($owner -and $owner.Path) { [string]$owner.Path } else { '' })
            title = (Get-Text $card)
            class_name = (Get-Class $card)
            phase_id = 103
            phase = $phase
            status_id = 104
            status = $status
            status_percent = $percent
            progress = $progress
        }
        [void]$samples.Add($sample)
        if ($phase -and -not ($phaseValues -contains $phase)) { [void]$phaseValues.Add($phase) }
        if ($null -ne $percent) {
            if (-not ($percentValues -contains $percent)) { [void]$percentValues.Add($percent) }
            if ($percent -gt 0 -and $percent -lt 100) { $determinateCount++ }
        }
        if ($progress.determinate) { $determinateCount++ }
        if (($phase -ne $lastPhase) -or ((Get-Date) - $lastPng).TotalSeconds -ge 2) {
            $png = Join-Path $pngDir ('card-{0:yyyyMMddTHHmmssfff}.png' -f (Get-Date))
            if (Save-CardPng $card $png) { [void]$pngs.Add($png); $lastPng = Get-Date }
        }
        $lastPhase = $phase
        # Stop once the card has gone away after being seen.
        Start-Sleep -Milliseconds $IntervalMs
        if ((Find-Card -WantedPid $ProcessId -WantedTitle $Title) -eq [IntPtr]::Zero -and $samples.Count -gt 2) { break }
    } else {
        if ($seenWindow -and $samples.Count -gt 0) { break }
        Start-Sleep -Milliseconds $IntervalMs
    }
}

$result = [ordered]@{
    ok = ($samples.Count -gt 0)
    window_observed = $seenWindow
    samples = @($samples)
    distinct_phases = @($phaseValues)
    distinct_phase_count = $phaseValues.Count
    status_percent_values = @($percentValues)
    determinate_progress_samples = $determinateCount
    pngs = @($pngs)
    note = 'Read-only Win32 observation of the real ClipperUpdateCard. No click, no UIA mutation, no product write.'
}
$result | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $jsonPath -Encoding utf8NoBOM
Write-Host ('card samples=' + $samples.Count + ' phases=' + $phaseValues.Count + ' determinate=' + $determinateCount + ' pngs=' + $pngs.Count)
if ($samples.Count -gt 0) { exit 0 } else { exit 2 }
