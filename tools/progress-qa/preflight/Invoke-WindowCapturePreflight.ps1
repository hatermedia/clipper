#requires -Version 5.1
<#
.SYNOPSIS
    Synthetic native-window capture preflight for the 0.9.11 progress harness.

.DESCRIPTION
    Proves whether a GitHub-hosted Windows runner can enumerate and capture a
    GUI process's windows (progress page + modal dialog) with the same C#/Win32
    helpers the acceptance harness uses. The synthetic fixture is a WinForms
    process, NOT Clipper Setup: this preflight makes no claim about Setup
    behaviour, signed bytes, or product UI.

    Two routes, both bounded:
      * default desktop: child started normally, enumerated with EnumWindows.
      * private desktop: CreateDesktop + STARTUPINFO.lpDesktop, enumerated with
        EnumDesktopWindows (the harness fallback when no interactive desktop).

    Capture ladder per window: PrintWindow(PW_RENDERFULLCONTENT) via the real
    ClipperQa.Native helper, then PrintWindow(0), then a window-DC BitBlt route.
    Process/thread DPI awareness is set to per-monitor v2 before capture. Every
    result (saved, non-blank, dimensions, mode) is written to preflight.json.

.PARAMETER OutRoot
    Artifact root; defaults under RUNNER_TEMP.
#>
[CmdletBinding()]
param(
    [string]$OutRoot = '',
    [int]$TimeoutSeconds = 90
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $PSCommandPath
$lib = Join-Path (Split-Path -Parent $here) 'lib'
. (Join-Path $lib 'Evidence.ps1')

if (-not $OutRoot) {
    $OutRoot = Join-Path $env:RUNNER_TEMP 'clipper-preflight'
}
$outFull = [System.IO.Path]::GetFullPath($OutRoot)
$shotRoot = Join-Path $outFull 'screenshots'
$childScript = Join-Path $outFull 'synthetic-fixture.ps1'

New-Item -ItemType Directory -Force -Path $outFull, $shotRoot | Out-Null

Add-Type -AssemblyName System.Drawing -ErrorAction Stop
$drawing = [System.Drawing.Bitmap].Assembly.Location
$system = [System.Uri].Assembly.Location

$dpiSource = @'
using System;
using System.Runtime.InteropServices;

namespace ClipperPreflight
{
    public static class Dpi
    {
        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        [DllImport("user32.dll")]
        private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);

        public static bool MakeProcessAware() { return SetProcessDPIAware(); }

        // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        public static IntPtr MakeThreadPerMonitorV2()
        {
            return SetThreadDpiAwarenessContext(new IntPtr(-4));
        }
    }
}
'@
Add-Type -TypeDefinition $dpiSource -ErrorAction Stop
$null = [ClipperPreflight.Dpi]::MakeProcessAware()
$null = [ClipperPreflight.Dpi]::MakeThreadPerMonitorV2()

$gdiSource = @'
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

namespace ClipperPreflight
{
    public static class Gdi
    {
        [DllImport("user32.dll")]
        private static extern IntPtr GetWindowDC(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);

        [DllImport("gdi32.dll")]
        private static extern bool BitBlt(IntPtr dest, int x, int y, int width, int height,
                                          IntPtr source, int sx, int sy, int rop);

        public static bool Capture(long hwnd, int width, int height, string path, out bool nonBlank)
        {
            nonBlank = false;
            using (Bitmap bitmap = new Bitmap(width, height, PixelFormat.Format32bppArgb))
            using (Graphics graphics = Graphics.FromImage(bitmap))
            {
                IntPtr destination = graphics.GetHdc();
                IntPtr source = GetWindowDC(new IntPtr(hwnd));
                bool copied;
                try
                {
                    copied = BitBlt(destination, 0, 0, width, height, source, 0, 0, 0x00CC0020);
                }
                finally
                {
                    ReleaseDC(new IntPtr(hwnd), source);
                    graphics.ReleaseHdc(destination);
                }

                HashSet<int> colors = new HashSet<int>();
                for (int y = 0; y < height; y += 17)
                {
                    for (int x = 0; x < width; x += 17)
                    {
                        colors.Add(bitmap.GetPixel(x, y).ToArgb());
                        if (colors.Count > 1) { break; }
                    }
                    if (colors.Count > 1) { break; }
                }
                nonBlank = colors.Count > 1;
                bitmap.Save(path, ImageFormat.Png);
                return copied;
            }
        }
    }
}
'@
Add-Type -TypeDefinition $gdiSource -ReferencedAssemblies @($system, $drawing) -ErrorAction Stop
Initialize-QaNative

$fixture = @'
param()
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
namespace ClipperPreflightFixture {
    public static class Dpi {
        [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    }
}
"@
$null = [ClipperPreflightFixture.Dpi]::SetProcessDPIAware()
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.Text = 'Clipper Preflight Progress'
$form.Width = 640
$form.Height = 360
$form.StartPosition = 'CenterScreen'
$label = New-Object System.Windows.Forms.Label
$label.Text = 'Synthetic progress evidence (not Clipper Setup)'
$label.Left = 40
$label.Top = 60
$label.Width = 560
$label.Height = 40
$bar = New-Object System.Windows.Forms.ProgressBar
$bar.Left = 40
$bar.Top = 160
$bar.Width = 540
$bar.Height = 32
$bar.Minimum = 0
$bar.Maximum = 100
$bar.Value = 37
$form.Controls.Add($label)
$form.Controls.Add($bar)
$form.Show()
$progressUntil = (Get-Date).AddSeconds(6)
while ((Get-Date) -lt $progressUntil) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 100
}
$form.Close()
$form.Dispose()

$dialog = New-Object System.Windows.Forms.Form
$dialog.Text = 'Clipper Preflight Dialog'
$dialog.Width = 640
$dialog.Height = 240
$dialog.StartPosition = 'CenterScreen'
$dialogLabel = New-Object System.Windows.Forms.Label
$dialogLabel.Text = 'Synthetic modal dialog for capture evidence. Nothing was written to that folder.'
$dialogLabel.Left = 20
$dialogLabel.Top = 40
$dialogLabel.Width = 590
$dialogLabel.Height = 80
$ok = New-Object System.Windows.Forms.Button
$ok.Text = 'OK'
$ok.Left = 270
$ok.Top = 140
$ok.Width = 80
$ok.Add_Click({ $dialog.Close() })
$dialog.Controls.Add($dialogLabel)
$dialog.Controls.Add($ok)
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 25000
$timer.Add_Tick({ $dialog.Close() })
$timer.Start()
[void]$dialog.ShowDialog()
$timer.Stop()
$dialog.Dispose()
'@
Set-Content -LiteralPath $childScript -Value $fixture -Encoding UTF8

$routes = New-Object System.Collections.Generic.List[object]
$results = New-Object System.Collections.Generic.List[object]

function Add-Result {
    param([string]$Name, [bool]$Ok, [string]$Detail)
    $results.Add([pscustomobject]@{ name = $Name; ok = $Ok; detail = $Detail })
    Write-Host ("[{0}] {1} {2}" -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail)
}

function Get-PreflightDims {
    param($Rect)
    $width = [int]([Math]::Abs($Rect[2] - $Rect[0]))
    $height = [int]([Math]::Abs($Rect[3] - $Rect[1]))
    if ($width -lt 40) { $width = 40 }
    if ($height -lt 30) { $height = 30 }
    if ($width -gt 8000) { $width = 8000 }
    if ($height -gt 8000) { $height = 8000 }
    return @($width, $height)
}

function Measure-PreflightPng {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return [pscustomobject]@{ exists = $false; width = 0; height = 0; bytes = 0 }
    }
    $image = [System.Drawing.Image]::FromFile($Path)
    try {
        return [pscustomobject]@{
            exists = $true
            width = [int]$image.Width
            height = [int]$image.Height
            bytes = (Get-Item -LiteralPath $Path).Length
        }
    } finally {
        $image.Dispose()
    }
}

function Save-PrintWindowVariant {
    param([long]$Hwnd, [uint32]$Flags, [string]$Path, [int]$Width, [int]$Height)
    $bitmap = New-Object System.Drawing.Bitmap $Width, $Height
    try {
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        try {
            $hdc = $graphics.GetHdc()
            try {
                $null = [ClipperQa.Native]::PrintWindow([IntPtr]::new($Hwnd), $hdc, $Flags)
            } finally {
                $graphics.ReleaseHdc($hdc)
            }
        } finally {
            $graphics.Dispose()
        }
        $colors = New-Object System.Collections.Generic.HashSet[int]
        for ($y = 0; $y -lt $Height; $y += 17) {
            for ($x = 0; $x -lt $Width; $x += 17) {
                $colors.Add($bitmap.GetPixel($x, $y).ToArgb()) | Out-Null
                if ($colors.Count -gt 1) { break }
            }
            if ($colors.Count -gt 1) { break }
        }
        $bitmap.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
        return [pscustomobject]@{ saved = $true; non_blank = ($colors.Count -gt 1) }
    } catch {
        return [pscustomobject]@{ saved = $false; non_blank = $false; error = $_.Exception.Message }
    } finally {
        $bitmap.Dispose()
    }
}

function Capture-PreflightWindow {
    param(
        [long]$Hwnd,
        [string]$Directory,
        [string]$Label,
        [int]$Width,
        [int]$Height
    )
    $modes = New-Object System.Collections.Generic.List[object]
    $best = $null

    $printTwoPath = Join-Path $Directory "$Label-printwindow-2.png"
    $shot = Save-QaShot -Hwnd $Hwnd -Path $printTwoPath
    $modes.Add([pscustomobject]@{
        mode = 'PrintWindow(2)'
        saved = [bool]$shot.saved
        non_blank = [bool]$shot.non_blank
        path = $shot.path
        png = Measure-PreflightPng -Path $printTwoPath
    })
    if ($shot.saved -and $shot.non_blank) { $best = $modes[$modes.Count - 1] }

    if ($null -eq $best) {
        $printZeroPath = Join-Path $Directory "$Label-printwindow-0.png"
        $zero = Save-PrintWindowVariant -Hwnd $Hwnd -Flags 0 -Path $printZeroPath -Width $Width -Height $Height
        $modes.Add([pscustomobject]@{
            mode = 'PrintWindow(0)'
            saved = [bool]$zero.saved
            non_blank = [bool]$zero.non_blank
            path = if ($zero.saved) { $printZeroPath } else { $null }
            png = Measure-PreflightPng -Path $printZeroPath
            error = $zero.error
        })
        if ($zero.saved -and $zero.non_blank) { $best = $modes[$modes.Count - 1] }
    }

    if ($null -eq $best) {
        $bitbltPath = Join-Path $Directory "$Label-bitblt.png"
        $nonBlank = $false
        $copied = $false
        try {
            $copied = [ClipperPreflight.Gdi]::Capture($Hwnd, $Width, $Height, $bitbltPath, [ref]$nonBlank)
        } catch {
            $nonBlank = $false
        }
        $modes.Add([pscustomobject]@{
            mode = 'BitBlt(window DC)'
            saved = (Test-Path -LiteralPath $bitbltPath)
            non_blank = [bool]$nonBlank
            path = if (Test-Path -LiteralPath $bitbltPath) { $bitbltPath } else { $null }
            png = Measure-PreflightPng -Path $bitbltPath
            copied = [bool]$copied
        })
        if ($nonBlank) { $best = $modes[$modes.Count - 1] }
    }

    [pscustomobject]@{
        best = $best
        modes = $modes.ToArray()
    }
}

function Invoke-PreflightRoute {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [IntPtr]$Desktop = [IntPtr]::Zero,
        [string]$DesktopName = '',
        [switch]$Private
    )
    $routeDir = Join-Path $shotRoot $Name
    New-Item -ItemType Directory -Force -Path $routeDir | Out-Null
    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    $windows = New-Object System.Collections.Generic.List[object]
    $seen = @{}
    $progressSeen = $false
    $dialogSeen = $false
    $dismissMethod = ''
    $failure = ''

    $powershell = if ($PSVersionTable.PSEdition -eq 'Desktop') {
        Join-Path $PSHOME 'powershell.exe'
    } else {
        (Get-Command powershell.exe -ErrorAction Stop).Source
    }
    $arguments = @('-NoProfile', '-Sta', '-ExecutionPolicy', 'Bypass', '-File', "`"$childScript`"")

    if (-not $Private) {
        $process = Start-Process -FilePath $powershell -ArgumentList $arguments -PassThru
        $childPid = [int]$process.Id
        $handle = [IntPtr]::Zero
        $hasExited = { $process.HasExited }
    } else {
        $launched = [ClipperQa.Native]::Launch($powershell, ($arguments -join ' '), $DesktopName, $outFull)
        $childPid = [int]$launched.Pid
        $handle = $launched.Handle
        $hasExited = { [ClipperQa.Native]::HasExited($handle) }
    }

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (& $hasExited) { break }
        foreach ($snap in @(Get-QaWindows -Desktop $Desktop -ProcessId $childPid)) {
            $key = [string]$snap.Hwnd
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            Start-Sleep -Milliseconds 220
            $dims = Get-PreflightDims -Rect @($snap.Left, $snap.Top, $snap.Right, $snap.Bottom)
            $capture = Capture-PreflightWindow -Hwnd $snap.Hwnd -Directory $routeDir `
                -Label ("w{0}" -f $snap.Hwnd) -Width $dims[0] -Height $dims[1]
            $entry = [pscustomobject]@{
                hwnd = $snap.Hwnd
                class = $snap.ClassName
                title = $snap.Title
                visible = [bool]$snap.Visible
                rect = @($snap.Left, $snap.Top, $snap.Right, $snap.Bottom)
                width = $dims[0]
                height = $dims[1]
                texts = @($snap.Texts)
                child_classes = @($snap.ChildClasses)
                uia = @(Get-QaUia -Hwnd $snap.Hwnd)
                captures = $capture.modes
                best_capture = $capture.best
                observed_ms = $stopwatch.ElapsedMilliseconds
            }
            $windows.Add($entry)
            if ($snap.Title -eq 'Clipper Preflight Progress') {
                $progressSeen = $true
            }
            if ($snap.Title -eq 'Clipper Preflight Dialog') {
                $dialogSeen = $true
                if (-not $dismissMethod) {
                    $dismissMethod = Close-QaDialog -Hwnd $snap.Hwnd
                }
            }
        }
        if ($dialogSeen -and $progressSeen) { break }
        Start-Sleep -Milliseconds 120
    }

    if (-not (& $hasExited)) {
        try { Stop-Process -Id $childPid -Force -ErrorAction Stop } catch { }
        Start-Sleep -Milliseconds 200
    }
    $exitCode = $null
    if ($handle -ne [IntPtr]::Zero) {
        try { $exitCode = [ClipperQa.Native]::ExitCode($handle) } catch { }
        try { $null = [ClipperQa.Native]::CloseHandle($handle) } catch { }
    } else {
        try {
            $process.Refresh()
            if ($process.HasExited) { $exitCode = $process.ExitCode }
        } catch { }
    }

    $progressCapture = $null
    $dialogCapture = $null
    foreach ($window in $windows) {
        if ($window.title -eq 'Clipper Preflight Progress' -and $window.best_capture) { $progressCapture = $window.best_capture }
        if ($window.title -eq 'Clipper Preflight Dialog' -and $window.best_capture) { $dialogCapture = $window.best_capture }
    }
    $routeOk = [bool](
        $progressSeen -and $dialogSeen -and
        $progressCapture -and $progressCapture.non_blank -and
        $dialogCapture -and $dialogCapture.non_blank
    )
    if (-not $progressSeen) { $failure = 'progress window not observed' }
    elseif (-not $dialogSeen) { $failure = 'modal dialog not observed' }
    elseif (-not $routeOk) { $failure = 'capture saved but blank for progress or dialog' }

    [pscustomobject]@{
        name = $Name
        desktop = [pscustomobject]@{
            mode = if ($Private) { 'private' } else { 'default' }
            private_desktop_name = $DesktopName
        }
        child_pid = $childPid
        duration_ms = $stopwatch.ElapsedMilliseconds
        progress_window_seen = $progressSeen
        dialog_window_seen = $dialogSeen
        dialog_dismiss = $dismissMethod
        windows = $windows.ToArray()
        progress_capture = $progressCapture
        dialog_capture = $dialogCapture
        ok = $routeOk
        failure = $failure
        exit_code = $exitCode
    }
}

New-Item -ItemType Directory -Force -Path $shotRoot | Out-Null
$routeDefault = Invoke-PreflightRoute -Name 'default' -Desktop ([IntPtr]::Zero) -DesktopName ''
$routes.Add($routeDefault)

$desktopHandle = [IntPtr]::Zero
$desktopName = ''
$privateSetup = ''
try {
    $desktopName = 'ClipperPreflight-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
    $desktopHandle = [ClipperQa.Native]::CreatePrivateDesktop($desktopName)
    $privateSetup = 'created'
} catch {
    $privateSetup = "failed: $($_.Exception.Message)"
}
if ($desktopHandle.ToInt64() -ne 0) {
    $routePrivate = Invoke-PreflightRoute -Name 'private' -Desktop $desktopHandle -DesktopName $desktopName -Private
} else {
    $routePrivate = [pscustomobject]@{
        name = 'private'
        desktop = [pscustomobject]@{ mode = 'private'; private_desktop_name = '' }
        child_pid = 0
        duration_ms = 0
        progress_window_seen = $false
        dialog_window_seen = $false
        dialog_dismiss = ''
        windows = @()
        progress_capture = $null
        dialog_capture = $null
        ok = $false
        failure = "private desktop unavailable: $privateSetup"
        exit_code = $null
    }
}
$routes.Add($routePrivate)

$overall = [bool]($routeDefault.ok -or $routePrivate.ok)
$payload = [pscustomobject]@{
    harness = 'clipper-0911-window-preflight'
    claim = 'synthetic WinForms fixture only; not Clipper Setup verification'
    generated = (Get-Date).ToUniversalTime().ToString('o')
    runner = [pscustomobject]@{
        name = $env:RUNNER_NAME
        environment = $env:RUNNER_ENVIRONMENT
        os = $env:RUNNER_OS
        image = $env:ImageOS
        user = $env:USERNAME
        session_id = (Get-Process -Id $PID).SessionId
        winver = [System.Environment]::OSVersion.VersionString
    }
    dpi = [pscustomobject]@{
        process_aware = 'per-monitor-v2 requested'
        thread_aware = 'per-monitor-v2 requested'
    }
    private_desktop_create = $privateSetup
    routes = $routes.ToArray()
    summary = [pscustomobject]@{
        default_ok = [bool]$routeDefault.ok
        private_ok = [bool]$routePrivate.ok
        default_progress = [bool]$routeDefault.progress_window_seen
        default_dialog = [bool]$routeDefault.dialog_window_seen
        private_progress = [bool]$routePrivate.progress_window_seen
        private_dialog = [bool]$routePrivate.dialog_window_seen
        overall_ok = $overall
    }
    ok = $overall
}

$jsonPath = Join-Path $outFull 'preflight.json'
$payload | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $jsonPath -Encoding UTF8

$summary = New-Object System.Collections.Generic.List[string]
$summary.Add('harness: clipper-0911-window-preflight (synthetic WinForms fixture; NOT Setup)')
$summary.Add("generated: $($payload.generated)")
$summary.Add("runner: $($env:RUNNER_NAME) env=$($env:RUNNER_ENVIRONMENT) session=$($payload.runner.session_id) image=$($env:ImageOS)")
$summary.Add("winver: $($payload.runner.winver)")
$summary.Add("private desktop: $privateSetup")
foreach ($route in $routes) {
    $summary.Add(("route {0}: ok={1} progress={2} dialog={3} dismiss={4} duration_ms={5}" -f $route.name, $route.ok, $route.progress_window_seen, $route.dialog_window_seen, $route.dialog_dismiss, $route.duration_ms))
    foreach ($window in $route.windows) {
        $best = $window.best_capture
        $summary.Add(("  window {0} '{1}' {2} {3}x{4} best={5} non_blank={6}" -f $window.hwnd, $window.title, $window.class, $window.width, $window.height, $(if ($best) { $best.mode } else { '<none>' }), $(if ($best) { $best.non_blank } else { $false })))
        foreach ($mode in $window.captures) {
            $png = $mode.png
            $summary.Add(("    {0}: saved={1} non_blank={2} png={3}x{4} bytes={5}" -f $mode.mode, $mode.saved, $mode.non_blank, $png.width, $png.height, $png.bytes))
        }
    }
    if ($route.failure) { $summary.Add("  failure: $($route.failure)") }
}
$summary.Add("overall: $overall")
$summaryPath = Join-Path $outFull 'summary.txt'
$summary | Set-Content -LiteralPath $summaryPath -Encoding UTF8
$summary | ForEach-Object { Write-Host $_ }
Write-Host ''
Write-Host "preflight evidence: $jsonPath"

if ($desktopHandle.ToInt64() -ne 0) {
    try { $null = [ClipperQa.Native]::CloseDesktop($desktopHandle) } catch { }
}

if ($overall) { exit 0 }
exit 1
