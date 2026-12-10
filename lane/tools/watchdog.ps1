# watchdog.ps1 - bounded-run safety net. If the parent phase driver is still
# alive after N minutes, write a HUNG marker and terminate it so the workflow's
# always-upload step can preserve the detail directory.

param(
    [Parameter(Mandatory = $true)][int]$ParentPid,
    [int]$Minutes = 40,
    [Parameter(Mandatory = $true)][string]$Marker
)

Start-Sleep -Seconds ($Minutes * 60)
$parent = Get-Process -Id $ParentPid -ErrorAction SilentlyContinue
if ($parent) {
    $payload = [ordered]@{
        hung = $true
        parent_pid = $ParentPid
        minutes = $Minutes
        time = ([DateTime]::UtcNow.ToString('o'))
        note = 'phase driver exceeded the bounded run window; killed for evidence upload'
    }
    try { [IO.File]::WriteAllText($Marker, ($payload | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false))) } catch { }
    try { Stop-Process -Id $ParentPid -Force } catch { }
}
