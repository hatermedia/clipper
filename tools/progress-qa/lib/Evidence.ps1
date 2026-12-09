#requires -Version 5.1
# Shared evidence helpers for the Clipper 0.9.11 progress acceptance harness.
# Win32 enumeration/painting plus UI Automation; no product imports.

$script:QaNativeReady = $false

function Initialize-QaNative {
    if ($script:QaNativeReady) { return }
    Add-Type -AssemblyName System.Drawing -ErrorAction Stop
    $drawing = [System.Drawing.Bitmap].Assembly.Location
    $system = [System.Uri].Assembly.Location
    $source = Join-Path $PSScriptRoot 'ClipperQaNative.cs'
    Add-Type -Path $source -ReferencedAssemblies @($system, $drawing) -ErrorAction Stop
    $script:QaNativeReady = $true
}

function Get-QaWindows {
    param(
        [Parameter(Mandatory = $true)][IntPtr]$Desktop,
        [Parameter(Mandatory = $true)][int]$ProcessId
    )
    Initialize-QaNative
    try {
        return @([ClipperQa.Native]::Snapshot($Desktop, [uint32]$ProcessId))
    } catch {
        return @()
    }
}

function Save-QaShot {
    param(
        [Parameter(Mandatory = $true)][long]$Hwnd,
        [Parameter(Mandatory = $true)][string]$Path
    )
    Initialize-QaNative
    $nonBlank = $false
    try {
        $saved = [ClipperQa.Native]::Capture($Hwnd, $Path, [ref]$nonBlank)
        return [pscustomobject]@{
            saved = [bool]$saved
            non_blank = [bool]$nonBlank
            path = if ($saved) { $Path } else { $null }
        }
    } catch {
        return [pscustomobject]@{
            saved = $false
            non_blank = $false
            path = $null
            error = $_.Exception.Message
        }
    }
}

function Get-QaUia {
    param(
        [Parameter(Mandatory = $true)][long]$Hwnd,
        [int]$Limit = 80
    )
    $elements = New-Object System.Collections.Generic.List[object]
    try {
        Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop
        $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new($Hwnd))
        if ($null -eq $root) {
            return @()
        }
        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        $queue = New-Object System.Collections.Queue
        $queue.Enqueue(@($root, 0))
        while ($queue.Count -gt 0 -and $elements.Count -lt $Limit) {
            $item = $queue.Dequeue()
            $element = $item[0]
            $depth = [int]$item[1]
            try {
                $elements.Add([pscustomobject]@{
                    name = [string]$element.Current.Name
                    control_type = [string]$element.Current.ControlType.ProgrammaticName
                    automation_id = [string]$element.Current.AutomationId
                    enabled = [bool]$element.Current.IsEnabled
                    depth = $depth
                })
            } catch {
                # A closed window is normal during polling.
            }
            if ($depth -lt 4) {
                try {
                    $child = $walker.GetFirstChild($element)
                    while ($null -ne $child) {
                        $queue.Enqueue(@($child, $depth + 1))
                        $child = $walker.GetNextSibling($child)
                    }
                } catch {
                }
            }
        }
    } catch {
        return @([pscustomobject]@{ error = $_.Exception.Message })
    }
    return $elements.ToArray()
}

function Close-QaDialog {
    param([Parameter(Mandatory = $true)][long]$Hwnd)
    Initialize-QaNative
    try {
        return [ClipperQa.Native]::Dismiss($Hwnd)
    } catch {
        return "failed: $($_.Exception.Message)"
    }
}
