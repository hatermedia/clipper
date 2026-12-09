# verify-assets.ps1 - pin the exact five QA artifacts before any execution.
# This runs on the hosted runner, before the lane starts.

param(
    [Parameter(Mandatory = $true)][string]$AssetsDir
)

$ErrorActionPreference = 'Stop'
$dir = [IO.Path]::GetFullPath($AssetsDir).TrimEnd('\')
$pins = [ordered]@{
    'ClipperSetup-0.9.9.exe'          = '7f7b424f7307fa0d611493789b5bcf21eae6e4c381a8aea6dc7fbc15ee38d33c'
    'ClipperSetup-0.9.10-testkey.exe' = '7deffd2e117efc50f1caa89a899a5e96184a8a8bde9dfee136e2e61ffada7c86'
    'successor-0.9.11-local.zip'      = '0e6880a17903091d3c7f287bf179d64af4c32d8b4af7eb191e02ad80b63bffd6'
    'test-public-key.hex'             = 'd17d29721bffb2c440fd772e848c1f42ac28392528f13936ced38a4e0af8dc09'
    'NOT-FOR-RELEASE.txt'             = '5592ad19a7969e7d09a6da5bff9b48eade852e9c052b2e9cba3932267b4c8282'
    'ASSETS.sha256'                   = '936c01d0a0693b9d33adc949924eb7ab355115688bb6000bc625d662b43d5175'
}
$fail = New-Object System.Collections.ArrayList

foreach ($name in $pins.Keys) {
    $p = Join-Path $dir $name
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { [void]$fail.Add('missing:' + $name); continue }
    $actual = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $pins[$name]) { [void]$fail.Add('hash:' + $name + ' expected=' + $pins[$name] + ' actual=' + $actual) }
}

$allowed = @($pins.Keys)
foreach ($item in @(Get-ChildItem -LiteralPath $dir -File -Force)) {
    if ($allowed -contains $item.Name) { continue }
    if ($item.Name -match '(?i)(seed|\.key$|private|test-key)') { [void]$fail.Add('forbidden secret-like file: ' + $item.Name) }
    else { [void]$fail.Add('unexpected asset: ' + $item.Name) }
}

$sums = Join-Path $dir 'ASSETS.sha256'
if (Test-Path -LiteralPath $sums) {
    $listed = @{}
    foreach ($line in @(Get-Content -LiteralPath $sums)) {
        $t = $line.Trim()
        if (-not $t) { continue }
        if ($t -match '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
            $listed[$matches[2].Trim()] = $matches[1].ToLowerInvariant()
        } else { [void]$fail.Add('malformed ASSETS line: ' + $t) }
    }
    foreach ($name in @('ClipperSetup-0.9.9.exe', 'ClipperSetup-0.9.10-testkey.exe', 'successor-0.9.11-local.zip', 'test-public-key.hex', 'NOT-FOR-RELEASE.txt')) {
        if (-not $listed.ContainsKey($name)) { [void]$fail.Add('ASSETS does not list ' + $name) }
        elseif ($listed[$name] -ne $pins[$name]) { [void]$fail.Add('ASSETS pin mismatch for ' + $name) }
    }
}

$result = [ordered]@{
    assets_dir = $dir
    pins       = $pins
    failures   = @($fail)
    ok         = ($fail.Count -eq 0)
}
$result | ConvertTo-Json -Depth 5

if ($fail.Count -gt 0) { exit 1 }
exit 0
