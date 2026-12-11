# setup_window_probe.ps1 - capture Setup's own progress window.
# QA-only, read-only: it enumerates top-level windows owned by a ClipperSetup*
# process, records title/class/rect and saves a PNG. It never clicks or closes it.

param(
    [Parameter(Mandatory = $true)][string]$OutputDir,
    [string]$ProcessNamePattern = '^ClipperSetup',
    [int]$DurationSeconds = 900,
    [string]$StopFile = ''
)

$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$jsonPath = Join-Path $OutputDir 'setup-window.json'
$pngDir = Join-Path $OutputDir 'png'
New-Item -ItemType Directory -Force -Path $pngDir | Out-Null

if (-not ('QaSetupWin32' -as [type])) {
    Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class QaSetupWin32
{
    public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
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
Add-Type -AssemblyName System.Drawing

function Get-Text([IntPtr]$Handle) {
    $sb = New-Object System.Text.StringBuilder 1024
    [void][QaSetupWin32]::GetWindowText($Handle, $sb, $sb.Capacity)
    return $sb.ToString()
}
function Get-Class([IntPtr]$Handle) {
    $sb = New-Object System.Text.StringBuilder 256
    [void][QaSetupWin32]::GetClassName($Handle, $sb, $sb.Capacity)
    return $sb.ToString()
}
function Save-Png([IntPtr]$Handle, [string]$Path) {
    $rect = [QaSetupWin32+RECT]::new()
    if (-not [QaSetupWin32]::GetWindowRect($Handle, [ref]$rect)) { return $false }
    $w = $rect.Right - $rect.Left; $h = $rect.Bottom - $rect.Top
    if ($w -le 0 -or $h -le 0) { return $false }
    $dc = [QaSetupWin32]::GetWindowDC($Handle)
    $mem = [QaSetupWin32]::CreateCompatibleDC($dc)
    $bmp = [QaSetupWin32]::CreateCompatibleBitmap($dc, $w, $h)
    $old = [QaSetupWin32]::SelectObject($mem, $bmp)
    try {
        [void][QaSetupWin32]::PrintWindow($Handle, $mem, 2)
        $img = [System.Drawing.Image]::FromHbitmap($bmp)
        try { $img.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png) } finally { $img.Dispose() }
        return $true
    } finally {
        [void][QaSetupWin32]::SelectObject($mem, $old)
        [void][QaSetupWin32]::DeleteObject($bmp)
        [void][QaSetupWin32]::DeleteDC($mem)
        [void][QaSetupWin32]::ReleaseDC($Handle, $dc)
    }
}

$windows = New-Object System.Collections.ArrayList
$pngs = New-Object System.Collections.ArrayList
$deadline = (Get-Date).AddSeconds($DurationSeconds)
$lastCapture = [DateTime]::MinValue
while ((Get-Date) -lt $deadline) {
    if ($StopFile -and (Test-Path -LiteralPath $StopFile)) { break }
    $script:hits = New-Object System.Collections.ArrayList
    $callback = [QaSetupWin32+EnumProc]{
        param([IntPtr]$hwnd, [IntPtr]$lparam)
        if (-not [QaSetupWin32]::IsWindowVisible($hwnd)) { return $true }
        $procId = [uint32]0
        [void][QaSetupWin32]::GetWindowThreadProcessId($hwnd, [ref]$procId)
        $proc = Get-Process -Id ([int]$procId) -ErrorAction SilentlyContinue
        if ($null -eq $proc -or $proc.ProcessName -notmatch $ProcessNamePattern) { return $true }
        $rect = [QaSetupWin32+RECT]::new()
        [void][QaSetupWin32]::GetWindowRect($hwnd, [ref]$rect)
        [void]$script:hits.Add([ordered]@{
            hwnd = [long]$hwnd
            pid = [int]$procId
            process = $proc.ProcessName
            title = (Get-Text $hwnd)
            class_name = (Get-Class $hwnd)
            rect = [ordered]@{ left = $rect.Left; top = $rect.Top; width = $rect.Right - $rect.Left; height = $rect.Bottom - $rect.Top }
            time = (Get-Date).ToUniversalTime().ToString('o')
        })
        return $true
    }
    [void][QaSetupWin32]::EnumWindows($callback, [IntPtr]::Zero)
    foreach ($hit in $script:hits) {
        [void]$windows.Add($hit)
        if (((Get-Date) - $lastCapture).TotalSeconds -ge 1) {
            $png = Join-Path $pngDir ('setup-{0:yyyyMMddTHHmmssfff}.png' -f (Get-Date))
            if (Save-Png ([IntPtr]$hit.hwnd) $png) { [void]$pngs.Add($png); $lastCapture = Get-Date }
        }
    }
    Start-Sleep -Milliseconds 250
}

$result = [ordered]@{
    ok = ($windows.Count -gt 0)
    process_pattern = $ProcessNamePattern
    windows = @($windows)
    pngs = @($pngs)
    note = 'Read-only capture of Setup-owned windows; no click, no close, no product write.'
}
$result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $jsonPath -Encoding utf8NoBOM
Write-Host ('setup windows=' + $windows.Count + ' pngs=' + $pngs.Count)
if ($windows.Count -gt 0) { exit 0 } else { exit 2 }
