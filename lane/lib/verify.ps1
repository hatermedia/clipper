# verify.ps1 - manifest and asset verification. Read-only over C:\input.

function Get-ManifestFile {
    param([string]$Path)
    $m = Read-Json $Path
    if (-not $m) { throw "manifest unreadable: $Path" }
    if (-not $m.files) { throw "manifest has no files: $Path" }
    return $m
}

function Get-ManifestFileCount {
    param([object]$Manifest)
    return @($Manifest.files).Count
}

function Test-TreeAgainstManifest {
    param(
        [string]$Root,
        [object]$Manifest,
        [bool]$AllowExtra = $true,
        [string[]]$AllowNames = @('Uninstall.exe')
    )
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $missing = New-Object System.Collections.ArrayList
    $corrupt = New-Object System.Collections.ArrayList
    $checked = 0
    $bytes = 0

    $expectedKeys = @{}
    foreach ($f in $Manifest.files) {
        $rel = [string]$f.path
        $expectedKeys[$rel.ToLowerInvariant()] = $true
        $p = Join-Path $Root ($rel -replace '/', '\')
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { [void]$missing.Add($rel); continue }
        $len = (Get-Item -LiteralPath $p).Length
        if ([int64]$len -ne [int64]$f.size) { [void]$corrupt.Add($rel); continue }
        $h = Get-Sha256 $p
        if ($h -ne ([string]$f.sha256).ToLowerInvariant()) { [void]$corrupt.Add($rel); continue }
        $checked++
        $bytes += $len
    }

    $extra = New-Object System.Collections.ArrayList
    if (-not $AllowExtra) {
        $allow = @{}
        foreach ($n in $AllowNames) { $allow[$n.ToLowerInvariant()] = $true }
        foreach ($item in @(Get-ChildItem -LiteralPath $Root -Recurse -File -Force -ErrorAction SilentlyContinue)) {
            $rel = $item.FullName.Substring($Root.Length).TrimStart('\').Replace('\', '/')
            $key = $rel.ToLowerInvariant()
            if ($expectedKeys.ContainsKey($key)) { continue }
            if ($allow.ContainsKey($key)) { continue }
            [void]$extra.Add($rel)
        }
    }

    $sw.Stop()
    return [pscustomobject]@{
        ok       = (($missing.Count -eq 0) -and ($corrupt.Count -eq 0) -and ($extra.Count -eq 0))
        missing  = @($missing)
        corrupt  = @($corrupt)
        extra    = @($extra)
        checked  = $checked
        bytes    = $bytes
        seconds  = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    }
}

function Test-AssetsBundle {
    param([string]$Dir, [hashtable]$Required)
    $missing = New-Object System.Collections.ArrayList
    foreach ($k in $Required.Keys) {
        $p = Join-Path $Dir $Required[$k]
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { [void]$missing.Add($Required[$k]) }
    }

    $sumsPath = Join-Path $Dir 'ASSETS.sha256'
    $bad = New-Object System.Collections.ArrayList
    $hashes = @{}
    $count = 0
    if (Test-Path -LiteralPath $sumsPath -PathType Leaf) {
        foreach ($line in @(Get-Content -LiteralPath $sumsPath)) {
            $t = $line.Trim()
            if (-not $t) { continue }
            if ($t -match '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
                $want = $matches[1].ToLowerInvariant()
                $name = $matches[2].Trim()
                $p = Join-Path $Dir ($name -replace '/', '\')
                if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
                    [void]$bad.Add("missing:$name")
                } else {
                    $actual = Get-Sha256 $p
                    $hashes[$name] = $actual
                    if ($actual -ne $want) { [void]$bad.Add("hash:$name") }
                }
                $count++
            } else {
                [void]$bad.Add("malformed:$t")
            }
        }
    }

    $sumsOk = (($bad.Count -eq 0) -and ($count -gt 0))
    return [pscustomobject]@{
        ok        = (($missing.Count -eq 0) -and $sumsOk)
        missing   = @($missing)
        bad       = @($bad)
        sums_ok   = $sumsOk
        sums_count = $count
        hashes    = $hashes
    }
}

function Get-Envelope {
    param([string]$Path)
    $e = Read-Json $Path
    if (-not $e) { throw "envelope unreadable: $Path" }
    return $e
}

function Get-EmbeddedTargetManifest {
    param([object]$Envelope)
    if (-not $Envelope.target_manifest) { throw 'envelope has no embedded target_manifest' }
    return $Envelope.target_manifest
}

function Test-EnvelopeIdentity {
    param(
        [object]$Envelope,
        [string]$ExpectedBaseVersion,
        [string]$ExpectedTargetVersion
    )
    $problems = New-Object System.Collections.ArrayList
    if ([string]$Envelope.target_version -ne $ExpectedTargetVersion) {
        [void]$problems.Add("target_version '$($Envelope.target_version)' != '$ExpectedTargetVersion'")
    }
    if ([string]$Envelope.base_version -ne $ExpectedBaseVersion) {
        [void]$problems.Add("base_version '$($Envelope.base_version)' != '$ExpectedBaseVersion'")
    }
    if (-not $Envelope.target_manifest_sha256) { [void]$problems.Add('missing target_manifest_sha256') }
    if (-not $Envelope.base_manifest_sha256)   { [void]$problems.Add('missing base_manifest_sha256') }
    return [pscustomobject]@{ ok = ($problems.Count -eq 0); problems = @($problems) }
}

function Get-TreeStats {
    param([string]$Root)
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = 0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ files = $files.Count; bytes = $bytes }
}
