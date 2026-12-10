#requires -Version 5.1
<#
.SYNOPSIS
  Starts the live Win32 card probe, holds a failure-safe card open, and inspects
  its UI Automation tree plus the raw Win32 HWND tree.

.DESCRIPTION
  QA-only. This script does not launch Clipper, install anything, or use secrets.
  It starts updater_ui_live_probe.py with a marker/stop handshake, reads the held
  window with UI Automation, writes uia-report.json, then always stops the probe.

  Hard checks (semantic, UIA only): window found, both owner-draw buttons found
  as ControlType.Button, accessible names match the marker, buttons enabled,
  InvokePattern available, and the two native STATIC lines exposed as
  ControlType.Text with matching names.

  Diagnostic evidence (recorded, never substituted for the hard checks):
  * raw/control Win32 walker over the card's child HWNDs, including parent,
    styles, control id, class, text and visibility;
  * AutomationElement.FromHandle for every verified child HWND, so "the card
    exposes no children" and "the child has no provider" are distinguishable;
  * AutomationElement.FromPoint over each button centre;
  * RawViewWalker traversal from the card, bounded in depth and node count;
  * provider-session facts (same Windows session, interactive desktop, UIA
    assembly locations), so a wrong-session probe is visible.

  Focus can be unavailable on a locked/headless hosted session; recorded as
  evidence, not a hard failure.

  uia-report.json is written as UTF-8 without a BOM. Windows PowerShell 5.1's
  Set-Content -Encoding utf8 emits a BOM, which broke strict UTF-8 readers.
#>
param(
    [Parameter(Mandatory = $true)][string]$EvidenceDir,
    [string]$Scales = '1.0,1.5',
    [string]$Version = '0.9.13',
    [int]$HoldSeconds = 180,
    [bool]$RequireLiveWindow = $true
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$scriptRoot = $PSScriptRoot
$probe = Join-Path $scriptRoot 'updater_ui_live_probe.py'
$marker = Join-Path $EvidenceDir 'uia-window.json'
$stop = Join-Path $EvidenceDir 'uia-stop'
$uiaReport = [IO.Path]::GetFullPath((Join-Path $EvidenceDir 'uia-report.json'))
$stdout = Join-Path $EvidenceDir 'live-probe.stdout.log'
$stderr = Join-Path $EvidenceDir 'live-probe.stderr.log'
$probeExit = $null
$proc = $null
$report = [ordered]@{
    status = 'starting'
    generated_at = (Get-Date).ToUniversalTime().ToString('o')
    marker = $null
    window = $null
    buttons = @()
    focus = $null
    text_elements = @()
    checks = [ordered]@{}
    native_children = @()
    diagnosis = $null
    provider_session = $null
    notes = @()
    error = $null
}

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    # [IO.File]::WriteAllText with an explicit UTF8Encoding(false) is the only
    # BOM-free JSON write that works identically on Windows PowerShell 5.1 and
    # PowerShell 7. Set-Content -Encoding utf8 adds a BOM on 5.1.
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $encoding)
}

function Write-UiaReport {
    Write-Utf8NoBom $uiaReport ($report | ConvertTo-Json -Depth 12)
}

function Normalize-UiaText([string]$text) {
    if ($null -eq $text) { return '' }
    return (($text -replace '\s+', ' ').Trim())
}

function Stop-Probe {
    if ($null -eq $proc) { return }
    try {
        New-Item -ItemType File -Path $stop -Force | Out-Null
    } catch { }
    $deadline = (Get-Date).AddSeconds(30)
    while (-not $proc.HasExited -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 200
        $proc.Refresh()
    }
    if (-not $proc.HasExited) {
        try { Stop-Process -Id $proc.Id -Force -ErrorAction Stop } catch { }
        $script:probeExit = 'killed'
    } else {
        $proc.Refresh()
        $script:probeExit = $proc.ExitCode
    }
}

# --- raw Win32 tree -------------------------------------------------------- #

if (-not ('QaUiaWin32' -as [type])) {
    Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Runtime.InteropServices;

public static class QaUiaWin32
{
    public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool EnumChildWindows(IntPtr parent, EnumProc callback, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern IntPtr GetParent(IntPtr hWnd);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetClassName(IntPtr hWnd, StringBuilder text, int count);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);

    [DllImport("user32.dll")]
    public static extern int GetDlgCtrlID(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool IsWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool IsWindowEnabled(IntPtr hWnd);

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")]
    public static extern IntPtr GetWindowLongPtr(IntPtr hWnd, int index);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

    [StructLayout(LayoutKind.Sequential)]
    public struct RECT
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [DllImport("user32.dll")]
    public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
}
"@
}

function Get-NativeWindowInfo([IntPtr]$Handle) {
    $className = New-Object System.Text.StringBuilder 256
    [void][QaUiaWin32]::GetClassName($Handle, $className, $className.Capacity)
    $windowText = New-Object System.Text.StringBuilder 512
    [void][QaUiaWin32]::GetWindowText($Handle, $windowText, $windowText.Capacity)
    $rect = [QaUiaWin32+RECT]::new()
    $hasRect = [QaUiaWin32]::GetWindowRect($Handle, [ref]$rect)
    $processId = [uint32]0
    [void][QaUiaWin32]::GetWindowThreadProcessId($Handle, [ref]$processId)
    $parent = [QaUiaWin32]::GetParent($Handle)
    $rawStyle = [QaUiaWin32]::GetWindowLongPtr($Handle, -16)
    $style = [long]$rawStyle.ToInt64()
    return [ordered]@{
        hwnd = [long]$Handle
        parent_hwnd = $(if ($parent -eq [IntPtr]::Zero) { 0 } else { [long]$parent })
        class_name = $className.ToString()
        text = $windowText.ToString()
        control_id = [int][QaUiaWin32]::GetDlgCtrlID($Handle)
        process_id = [int]$processId
        visible = [bool][QaUiaWin32]::IsWindowVisible($Handle)
        enabled = [bool][QaUiaWin32]::IsWindowEnabled($Handle)
        style = ('0x{0:x8}' -f $style)
        rect = $(if ($hasRect) {
            [ordered]@{
                left = $rect.Left
                top = $rect.Top
                width = $rect.Right - $rect.Left
                height = $rect.Bottom - $rect.Top
            }
        } else { $null })
    }
}

function Get-NativeChildWindows([IntPtr]$Root) {
    $items = New-Object System.Collections.ArrayList
    $callback = [QaUiaWin32+EnumProc]{
        param([IntPtr]$hwnd, [IntPtr]$lparam)
        $info = Get-NativeWindowInfo $hwnd
        $info['is_direct_child'] = ($info['parent_hwnd'] -eq [long]$Root)
        [void]$items.Add($info)
        return $true
    }
    # EnumChildWindows walks the whole descendant HWND tree, not only direct
    # children; is_direct_child records the exact parent relationship.
    [void][QaUiaWin32]::EnumChildWindows($Root, $callback, [IntPtr]::Zero)
    return @($items)
}

# --- UIA element snapshots ------------------------------------------------- #

function Get-UiaElementInfo {
    param(
        $Element,
        [string]$Source = '',
        [int]$MaxChildren = 8
    )
    $info = [ordered]@{
        source = $Source
        name = ''
        class_name = ''
        control_type = ''
        localized_control_type = ''
        framework_id = ''
        process_id = 0
        native_hwnd = 0
        enabled = $null
        offscreen = $null
        keyboard_focusable = $null
        has_keyboard_focus = $null
        is_control_element = $null
        is_content_element = $null
        rect = $null
        patterns = @()
        child_count = $null
        children = @()
        error = $null
        children_error = $null
    }
    if ($null -eq $Element) {
        $info['error'] = 'AutomationElement is null'
        return $info
    }
    try {
        $info['name'] = [string]$Element.Current.Name
        $info['class_name'] = [string]$Element.Current.ClassName
        $info['control_type'] = [string]$Element.Current.ControlType.ProgrammaticName
        $info['localized_control_type'] = [string]$Element.Current.LocalizedControlType
        $info['framework_id'] = [string]$Element.Current.FrameworkId
        $info['process_id'] = [int]$Element.Current.ProcessId
        $info['native_hwnd'] = [long]$Element.Current.NativeWindowHandle
        $info['enabled'] = [bool]$Element.Current.IsEnabled
        $info['offscreen'] = [bool]$Element.Current.IsOffscreen
        $info['keyboard_focusable'] = [bool]$Element.Current.KeyboardFocusable
        $info['has_keyboard_focus'] = [bool]$Element.Current.HasKeyboardFocus
        $info['is_control_element'] = [bool]$Element.Current.IsControlElement
        $info['is_content_element'] = [bool]$Element.Current.IsContentElement
        $r = $Element.Current.BoundingRectangle
        $info['rect'] = [ordered]@{
            left = [double]$r.Left
            top = [double]$r.Top
            width = [double]$r.Width
            height = [double]$r.Height
        }
        try {
            $info['patterns'] = @(
                $Element.GetSupportedPatterns() | ForEach-Object {
                    [string]$_.ProgrammaticName
                }
            )
        } catch {
            $info['patterns_error'] = $_.Exception.Message
        }
    } catch {
        $info['error'] = $_.Exception.Message
        return $info
    }
    try {
        $children = $Element.FindAll(
            [System.Windows.Automation.TreeScope]::Children,
            [System.Windows.Automation.Condition]::TrueCondition
        )
        $info['child_count'] = [int]$children.Count
        $childInfo = @()
        $limit = [Math]::Min($children.Count, $MaxChildren)
        for ($index = 0; $index -lt $limit; $index++) {
            $child = $children.Item($index)
            $childInfo += [ordered]@{
                control_type = [string]$child.Current.ControlType.ProgrammaticName
                name = [string]$child.Current.Name
                class_name = [string]$child.Current.ClassName
                native_hwnd = [long]$child.Current.NativeWindowHandle
            }
        }
        $info['children'] = $childInfo
    } catch {
        $info['children_error'] = $_.Exception.Message
    }
    return $info
}

function Add-UiaRawWalk {
    param(
        $Element,
        [int]$Depth,
        [int]$MaxDepth,
        [int]$MaxNodes,
        [System.Collections.ArrayList]$Nodes,
        [System.Windows.Automation.TreeWalker]$Walker
    )
    if ($null -eq $Element -or $Nodes.Count -ge $MaxNodes) { return }
    $node = Get-UiaElementInfo -Element $Element -Source ('raw-walker:' + $Depth) -MaxChildren 0
    $node['depth'] = $Depth
    [void]$Nodes.Add($node)
    if ($Depth -ge $MaxDepth) { return }
    $child = $Walker.GetFirstChild($Element)
    while ($null -ne $child -and $Nodes.Count -lt $MaxNodes) {
        Add-UiaRawWalk -Element $child -Depth ($Depth + 1) -MaxDepth $MaxDepth `
            -MaxNodes $MaxNodes -Nodes $Nodes -Walker $Walker
        $child = $Walker.GetNextSibling($child)
    }
}

New-Item -ItemType Directory -Force -Path $EvidenceDir | Out-Null
Remove-Item -Force -ErrorAction SilentlyContinue $marker, $stop

try {
    if (-not (Test-Path $probe)) { throw "Live probe not found: $probe" }

    $python = (Get-Command python -ErrorAction Stop).Source
    $arguments = @(
        $probe,
        '--out', $EvidenceDir,
        '--scales', $Scales,
        '--version', $Version,
        '--hold-marker', $marker,
        '--hold-stop', $stop,
        '--hold-seconds', [string]$HoldSeconds
    )
    Write-Host "Starting live probe: $python $($arguments -join ' ')"
    $proc = Start-Process -FilePath $python `
        -ArgumentList $arguments `
        -PassThru `
        -RedirectStandardOutput $stdout `
        -RedirectStandardError $stderr `
        -WindowStyle Hidden

    $deadline = (Get-Date).AddSeconds(180)
    while (-not (Test-Path $marker)) {
        Start-Sleep -Milliseconds 250
        $proc.Refresh()
        if ($proc.HasExited) {
            $tail = ''
            if (Test-Path $stderr) { $tail = (Get-Content $stderr -Tail 60 -ErrorAction SilentlyContinue) -join "`n" }
            throw "Live probe exited before creating the held window (exit $($proc.ExitCode)).$([Environment]::NewLine)$tail"
        }
        if ((Get-Date) -gt $deadline) {
            throw 'Timed out waiting for the live probe to create the held window.'
        }
    }

    $markerJson = Get-Content -Raw $marker | ConvertFrom-Json
    $report.marker = $markerJson
    $report.notes += 'Window marker received from the live probe.'

    # UI Automation is part of the .NET Framework WPF stack. Windows PowerShell
    # 5.1 loads it directly; the LoadFrom path is a fallback for images where
    # Add-Type cannot resolve the assembly name.
    try {
        Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop
    } catch {
        $wpf = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\WPF'
        foreach ($assembly in @('WindowsBase.dll', 'UIAutomationTypes.dll', 'UIAutomationClient.dll')) {
            $assemblyPath = Join-Path $wpf $assembly
            if (Test-Path $assemblyPath) { [Reflection.Assembly]::LoadFrom($assemblyPath) | Out-Null }
        }
    }

    $cardHandle = [IntPtr]([long]$markerJson.hwnd)
    $window = [System.Windows.Automation.AutomationElement]::FromHandle($cardHandle)
    if ($null -eq $window) {
        throw "AutomationElement.FromHandle returned null for hwnd $($markerJson.hwnd)."
    }

    $windowName = ''
    $windowClass = ''
    $windowRect = $null
    $windowNativeHwnd = 0
    $windowProcessId = 0
    $windowFrameworkId = ''
    try {
        $windowName = [string]$window.Current.Name
        $windowClass = [string]$window.Current.ClassName
        $windowNativeHwnd = [long]$window.Current.NativeWindowHandle
        $windowProcessId = [int]$window.Current.ProcessId
        $windowFrameworkId = [string]$window.Current.FrameworkId
        $r = $window.Current.BoundingRectangle
        $windowRect = [ordered]@{
            left = [double]$r.Left
            top = [double]$r.Top
            width = [double]$r.Width
            height = [double]$r.Height
        }
    } catch {
        $report.notes += "Window properties unavailable: $($_.Exception.Message)"
    }
    $report.window = [ordered]@{
        hwnd = [long]$markerJson.hwnd
        name = $windowName
        class_name = $windowClass
        rect = $windowRect
        native_window_handle = $windowNativeHwnd
        process_id = $windowProcessId
        framework_id = $windowFrameworkId
    }

    # --- raw HWND tree and provider session (diagnostic, not a hard check) --- #
    $nativeChildren = @(Get-NativeChildWindows $cardHandle)
    $report.native_children = $nativeChildren
    $nativeButtons = @($nativeChildren | Where-Object { $_.class_name -ieq 'Button' })
    $nativeTexts = @($nativeChildren | Where-Object { $_.class_name -ieq 'Static' -and $_.text })

    $probeProcess = $null
    try {
        $probeProcess = Get-Process -Id ([int]$markerJson.pid) -ErrorAction Stop
    } catch { }
    $report.provider_session = [ordered]@{
        uia_probe_process_id = $PID
        uia_probe_session_id = (Get-Process -Id $PID).SessionId
        probe_process_id = [int]$markerJson.pid
        probe_session_id = $(if ($null -ne $probeProcess) { [int]$probeProcess.SessionId } else { $null })
        same_session = $(if ($null -ne $probeProcess) {
            [bool]((Get-Process -Id $PID).SessionId -eq $probeProcess.SessionId)
        } else { $null })
        user_interactive = [bool][Environment]::UserInteractive
        os_version = [string][Environment]::OSVersion.VersionString
        clr_version = [string][Environment]::Version
        uia_assemblies = @(
            [string][System.Windows.Automation.AutomationElement].Assembly.Location
        )
    }

    $childProbes = @()
    foreach ($native in @($nativeChildren | Where-Object {
        $_.class_name -ieq 'Button' -or $_.class_name -ieq 'Static'
    })) {
        $element = $null
        $fromHandleError = $null
        try {
            $element = [System.Windows.Automation.AutomationElement]::FromHandle(
                [IntPtr]([long]$native.hwnd)
            )
        } catch {
            $fromHandleError = $_.Exception.Message
        }
        $probeInfo = Get-UiaElementInfo -Element $element -Source ('from-handle:' + $native.class_name)
        $probeInfo['native'] = $native
        $probeInfo['from_handle_error'] = $fromHandleError
        $hwndMatches = $false
        if ($null -ne $element) {
            try {
                $hwndMatches = ([long]$element.Current.NativeWindowHandle -eq [long]$native.hwnd)
            } catch { }
        }
        $probeInfo['requested_hwnd'] = [long]$native.hwnd
        $probeInfo['native_hwnd_matches'] = $hwndMatches
        $childProbes += $probeInfo
    }

    $pointHits = @()
    foreach ($native in @($nativeButtons)) {
        if ($null -eq $native.rect) { continue }
        $targetX = $native.rect.left + ($native.rect.width / 2.0)
        $targetY = $native.rect.top + ($native.rect.height / 2.0)
        try {
            $point = New-Object System.Windows.Point -ArgumentList @([double]$targetX, [double]$targetY)
            $hit = [System.Windows.Automation.AutomationElement]::FromPoint($point)
            $hitInfo = Get-UiaElementInfo -Element $hit -Source 'from-point'
            $hitInfo['target_hwnd'] = [long]$native.hwnd
            $pointHits += $hitInfo
        } catch {
            $pointHits += [ordered]@{
                source = 'from-point'
                target_hwnd = [long]$native.hwnd
                error = $_.Exception.Message
            }
        }
    }

    $rawWalk = New-Object System.Collections.ArrayList
    try {
        Add-UiaRawWalk -Element $window -Depth 0 -MaxDepth 3 -MaxNodes 32 -Nodes $rawWalk `
            -Walker ([System.Windows.Automation.TreeWalker]::RawViewWalker)
    } catch {
        $report.notes += "RawViewWalker traversal failed: $($_.Exception.Message)"
    }

    $windowInfo = Get-UiaElementInfo -Element $window -Source 'card'
    $windowDescendantCount = -1
    $windowChildCount = $windowInfo['child_count']
    try {
        $windowDescendantCount = [int]$window.FindAll(
            [System.Windows.Automation.TreeScope]::Descendants,
            [System.Windows.Automation.Condition]::TrueCondition
        ).Count
    } catch {
        $report.notes += "Descendant enumeration failed: $($_.Exception.Message)"
    }

    $buttonCondition = New-Object -TypeName System.Windows.Automation.PropertyCondition -ArgumentList @(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button
    )
    $found = $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $buttonCondition)
    $buttons = @()
    for ($index = 0; $index -lt $found.Count; $index++) {
        $element = $found.Item($index)
        $name = ''
        $className = ''
        $enabled = $false
        $offscreen = $true
        $hasFocus = $false
        $rect = $null
        $hasInvoke = $false
        $errorText = $null
        try {
            $name = [string]$element.Current.Name
            $className = [string]$element.Current.ClassName
            $enabled = [bool]$element.Current.IsEnabled
            $offscreen = [bool]$element.Current.IsOffscreen
            $hasFocus = [bool]$element.Current.HasKeyboardFocus
            $r = $element.Current.BoundingRectangle
            $rect = [ordered]@{
                left = [double]$r.Left
                top = [double]$r.Top
                width = [double]$r.Width
                height = [double]$r.Height
            }
            $pattern = $null
            $hasInvoke = [bool]$element.TryGetCurrentPattern(
                [System.Windows.Automation.InvokePattern]::Pattern,
                [ref]$pattern
            )
        } catch {
            $errorText = $_.Exception.Message
        }
        $buttons += [ordered]@{
            name = $name
            class_name = $className
            control_type = 'Button'
            enabled = $enabled
            offscreen = $offscreen
            has_keyboard_focus = $hasFocus
            invoke_pattern = $hasInvoke
            rect = $rect
            error = $errorText
        }
    }
    $report.buttons = $buttons

    $focused = $null
    $focusedInfo = $null
    try {
        $focusedElement = [System.Windows.Automation.AutomationElement]::FocusedElement
        if ($null -ne $focusedElement) {
            $focusedInfo = Get-UiaElementInfo -Element $focusedElement -Source 'focused-element'
            $focusedPatterns = @()
            try {
                $focusedPatterns = @(
                    $focusedElement.GetSupportedPatterns() | ForEach-Object {
                        [string]$_.ProgrammaticName
                    }
                )
            } catch { }
            $focused = [ordered]@{
                name = [string]$focusedElement.Current.Name
                class_name = [string]$focusedElement.Current.ClassName
                control_type = [string]$focusedElement.Current.ControlType.ProgrammaticName
                localized_control_type = [string]$focusedElement.Current.LocalizedControlType
                has_keyboard_focus = [bool]$focusedElement.Current.HasKeyboardFocus
                native_hwnd = [long]$focusedElement.Current.NativeWindowHandle
                patterns = $focusedPatterns
            }
        }
    } catch {
        $report.notes += "FocusedElement unavailable: $($_.Exception.Message)"
    }
    $report.focus = $focused

    $textCondition = New-Object -TypeName System.Windows.Automation.PropertyCondition -ArgumentList @(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Text
    )
    $textElements = @()
    try {
        $texts = $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $textCondition)
        for ($index = 0; $index -lt $texts.Count; $index++) {
            $textElements += [string]$texts.Item($index).Current.Name
        }
    } catch {
        $report.notes += "Text element enumeration failed: $($_.Exception.Message)"
    }
    $report.text_elements = $textElements
    $textElementsPresent = ($textElements.Count -gt 0)
    if ($textElements.Count -eq 0) {
        $report.notes += 'No UIA text elements were exposed; record this as the remaining drawn-text gap.'
    } else {
        $report.notes += "UIA exposed $($textElements.Count) text element(s); record their names for the accessibility review."
    }

    $expectedText = @()
    if ($null -ne $markerJson.expected_text) {
        foreach ($value in @($markerJson.expected_text.headline, $markerJson.expected_text.status)) {
            $normalized = Normalize-UiaText ([string]$value)
            if ($normalized) { $expectedText += $normalized }
        }
    }
    $actualText = @(
        $textElements |
            ForEach-Object { Normalize-UiaText ([string]$_) } |
            Where-Object { $_ }
    )
    $missingText = @()
    foreach ($expected in $expectedText) {
        $foundText = @($actualText | Where-Object {
            $_ -eq $expected -or $_.Contains($expected) -or $expected.Contains($_)
        })
        if ($foundText.Count -eq 0) { $missingText += $expected }
    }
    $report.expected_text = $expectedText
    $report.missing_text = $missingText
    $textNamesMatch = ($expectedText.Count -gt 0 -and $missingText.Count -eq 0)
    if (-not $textNamesMatch) {
        $report.notes += "UIA text names did not cover: $($missingText -join ' | ')"
    }

    $expectedNames = @($markerJson.buttons | ForEach-Object { [string]$_.label })
    $actualNames = @($buttons | ForEach-Object { [string]$_.name })
    $sortedExpected = ($expectedNames | Sort-Object) -join "`n"
    $sortedActual = ($actualNames | Sort-Object) -join "`n"

    $checks = [ordered]@{
        window_found = ($null -ne $window)
        window_title_matches = ($windowName -eq 'Clipper update')
        buttons_present = ($buttons.Count -gt 0)
        button_count_matches = ($buttons.Count -eq $expectedNames.Count)
        button_names_match = ($sortedExpected -eq $sortedActual)
        buttons_enabled = (@($buttons | Where-Object { -not $_.enabled }).Count -eq 0)
        buttons_onscreen = (@($buttons | Where-Object { $_.offscreen }).Count -eq 0)
        invoke_pattern_available = (@($buttons | Where-Object { -not $_.invoke_pattern }).Count -eq 0)
        focus_observed = (@($buttons | Where-Object { $_.has_keyboard_focus }).Count -gt 0)
        focused_element_is_button = ($null -ne $focused -and $focused.control_type -eq 'ControlType.Button')
        focused_element_has_keyboard_focus = ($null -ne $focused -and $focused.has_keyboard_focus)
        text_elements_present = $textElementsPresent
        text_names_match = $textNamesMatch
    }
    $report.checks = $checks

    if (-not $checks.window_title_matches) {
        $report.notes += "Window UIA name was '$windowName', expected 'Clipper update'."
    }
    if (-not $checks.buttons_onscreen) {
        $report.notes += 'One or more buttons reported IsOffscreen=true; the hosted desktop may not be composing UI.'
    }
    if (-not $checks.focus_observed) {
        $report.notes += 'No button reported HasKeyboardFocus; focus is recorded as unavailable, not silently passed.'
    }

    # --- diagnosis ------------------------------------------------------------ #
    # Native evidence is corroboration for the failure mode only. The hard
    # checks above stay UIA-based: a semantic tree that a screen reader cannot
    # use is not repaired by EnumChildWindows finding HWNDs.
    $buttonChildProbes = @($childProbes | Where-Object { $_.native.class_name -ieq 'Button' })
    $textChildProbes = @($childProbes | Where-Object {
        $_.native.class_name -ieq 'Static' -and $_.native.text
    })
    $buttonTyped = @($buttonChildProbes | Where-Object { $_.control_type -eq 'ControlType.Button' })
    $textTyped = @($textChildProbes | Where-Object { $_.control_type -eq 'ControlType.Text' })
    $markerButtonHwnds = @($markerJson.buttons | ForEach-Object { [long]$_.hwnd })
    $markerTextHwnds = @($markerJson.native_text_controls | ForEach-Object { [long]$_.hwnd })
    $markerHwnds = @($markerButtonHwnds + $markerTextHwnds | Where-Object { $_ })
    $nativeHwnds = @($nativeChildren | ForEach-Object { [long]$_.hwnd })

    $finding = 'inconclusive'
    $basis = 'Not enough evidence to attribute the gap.'
    if ($null -eq $window -or -not [QaUiaWin32]::IsWindow($cardHandle)) {
        $finding = 'window-unavailable'
        $basis = 'The card HWND was destroyed or unavailable while probing.'
    } elseif ($nativeChildren.Count -eq 0) {
        $finding = 'no-native-children'
        $basis = 'EnumChildWindows found no child HWNDs for the held card; the semantic tree cannot be evaluated in this session.'
    } elseif ($windowDescendantCount -gt 0) {
        $finding = 'uia-descendants-present'
        $basis = "The card exposed $windowDescendantCount descendant(s); review the hard checks above for names, roles and patterns."
    } elseif ($nativeButtons.Count -eq 0) {
        $finding = 'native-button-controls-missing'
        $basis = 'EnumChildWindows found no Button child HWND; UIA cannot expose a button the product never created.'
    } elseif ($nativeTexts.Count -eq 0) {
        $finding = 'native-text-controls-missing'
        $basis = 'EnumChildWindows found no visible STATIC child carrying text; the card has no native text carrier, so UIA text cannot exist until the product adds one.'
    } elseif ($buttonChildProbes.Count -gt 0 -and $buttonTyped.Count -eq $buttonChildProbes.Count -and
        $textTyped.Count -eq $textChildProbes.Count) {
        $finding = 'child-providers-ok-parent-traversal-gap'
        $basis = 'Every native Button/Static HWND resolves to ControlType.Button/Text through AutomationElement.FromHandle, but the card exposes zero descendants. The missing layer is the card window (no WM_GETOBJECT/IAccessible/UIA provider that enumerates children), not the child controls.'
    } elseif ($buttonChildProbes.Count -gt 0 -or $textChildProbes.Count -gt 0) {
        $finding = 'child-role-not-exposed'
        $basis = "Native children exist but do not resolve to the expected UIA control types ($($buttonTyped.Count)/$($buttonChildProbes.Count) buttons as Button; $($textTyped.Count)/$($textChildProbes.Count) statics as Text). The gap is per-child provider/role exposure, not only parent traversal."
    }

    $probeComInitialized = $null
    if ($null -ne $markerJson.thread_apartment) {
        $probeComInitialized = $markerJson.thread_apartment.com_initialized
    }
    if ($finding -eq 'child-role-not-exposed' -and $probeComInitialized -eq $false) {
        $basis += ' The probe thread also reports an uninitialised COM apartment; standard-control MSAA providers may be unable to marshal through LresultFromObject, which is a product runtime gap, not a probe session issue.'
    }

    $report.diagnosis = [ordered]@{
        finding = $finding
        basis = $basis
        native_evidence_is_corroboration_only = $true
        probe_thread_com_initialized = $probeComInitialized
        window_descendant_count = $windowDescendantCount
        window_child_count = $windowChildCount
        native_child_count = $nativeChildren.Count
        native_button_count = $nativeButtons.Count
        native_text_count = $nativeTexts.Count
        button_hwnds_typed_button = @($buttonTyped | ForEach-Object { [long]$_.native.hwnd })
        text_hwnds_typed_text = @($textTyped | ForEach-Object { [long]$_.native.hwnd })
        marker_hwnds_missing_from_native_walk = @($markerHwnds | Where-Object {
            $nativeHwnds -notcontains [long]$_
        })
        native_hwnds_missing_from_marker = @($nativeHwnds | Where-Object {
            $markerHwnds -notcontains [long]$_
        })
        child_probes = $childProbes
        from_point = $pointHits
        card_element = $windowInfo
        raw_walker = @($rawWalk)
        focused_element = $focusedInfo
        scopes = [ordered]@{
            card_buttons = 'TreeScope.Descendants / ControlType.Button'
            card_text = 'TreeScope.Descendants / ControlType.Text'
            card_children = 'TreeScope.Children / TrueCondition'
            element_children = 'TreeScope.Children / TrueCondition'
            child_from_handle = 'AutomationElement.FromHandle per verified HWND'
            hit_test = 'AutomationElement.FromPoint at each button centre'
            tree_walk = 'TreeWalker.RawViewWalker, depth 3, 32 nodes'
            native_walk = 'EnumChildWindows (full descendant HWND tree)'
        }
    }
    $report.notes += "UIA diagnosis: $finding - $basis"

    $hard = @(
        'window_found',
        'buttons_present',
        'button_count_matches',
        'button_names_match',
        'buttons_enabled',
        'invoke_pattern_available',
        'text_elements_present',
        'text_names_match'
    )
    $failed = @($hard | Where-Object { -not $checks[$_] })
    if ($failed.Count -gt 0) {
        $report.status = 'failed'
        $report.error = "Hard UIA checks failed: $($failed -join ', ')"
    } else {
        $report.status = 'ok'
    }
} catch {
    $report.status = 'error'
    $report.error = $_.Exception.ToString()
    $report.notes += 'The UIA probe did not complete.'
} finally {
    Stop-Probe
    try {
        $report.probe_exit = $probeExit
        if ($null -ne $probeExit -and $probeExit -ne 0 -and $report.status -eq 'ok') {
            $report.status = 'probe-failed'
            $report.error = "Live probe exit code: $probeExit"
        }
        Write-UiaReport
    } catch {
        Write-Host "Could not write uia-report.json: $($_.Exception.Message)"
    }
}

if ($report.status -ne 'ok') {
    # Soft mode only forgives an environment that cannot create/observe the
    # window. A real UIA contract failure (missing button, wrong name, no
    # InvokePattern, no text) still fails: that is product accessibility
    # evidence.
    if (-not $RequireLiveWindow -and $report.status -in @('error', 'probe-failed')) {
        $report.notes += 'require_live_window=false; recording the environment failure without failing the job.'
        $report.status = 'unavailable'
        Write-UiaReport
        Write-Warning $report.error
        exit 0
    }
    Write-Host $report.error -ForegroundColor Red
    exit 1
}

Write-Host 'Live Win32 capture and UIA checks completed.'
exit 0
