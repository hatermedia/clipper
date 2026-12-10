#requires -Version 5.1
<#
.SYNOPSIS
  Starts the live Win32 card probe, holds a failure-safe card open, and inspects
  its UI Automation tree.

.DESCRIPTION
  QA-only. This script does not launch Clipper, install anything, or use secrets.
  It starts updater_ui_live_probe.py with a marker/stop handshake, reads the held
  window with UI Automation, writes uia-report.json, then always stops the probe.

  Hard checks: window found, both owner-draw buttons found, accessible names
  match the marker, buttons enabled, InvokePattern available.
  Recorded but not hard-failed: keyboard focus, IsOffscreen and text elements.
  Focus can be unavailable on a locked/headless hosted session; the card text is
  documented as drawn, not exposed as UIA text.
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
$uiaReport = Join-Path $EvidenceDir 'uia-report.json'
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
    notes = @()
    error = $null
}

function Write-UiaReport {
    $report | ConvertTo-Json -Depth 10 | Set-Content -Path $uiaReport -Encoding utf8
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

    $window = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]([long]$markerJson.hwnd))
    if ($null -eq $window) {
        throw "AutomationElement.FromHandle returned null for hwnd $($markerJson.hwnd)."
    }

    $windowName = ''
    $windowClass = ''
    $windowRect = $null
    try {
        $windowName = [string]$window.Current.Name
        $windowClass = [string]$window.Current.ClassName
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
    try {
        $focusedElement = [System.Windows.Automation.AutomationElement]::FocusedElement
        if ($null -ne $focusedElement) {
            $focused = [ordered]@{
                name = [string]$focusedElement.Current.Name
                class_name = [string]$focusedElement.Current.ClassName
                control_type = [string]$focusedElement.Current.ControlType.ProgrammaticName
                has_keyboard_focus = [bool]$focusedElement.Current.HasKeyboardFocus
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
        $found = @($actualText | Where-Object {
            $_ -eq $expected -or $_.Contains($expected) -or $expected.Contains($_)
        })
        if ($found.Count -eq 0) { $missingText += $expected }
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
    # InvokePattern) still fails: that is product accessibility evidence.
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
