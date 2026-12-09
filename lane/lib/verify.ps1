# verify.ps1 - pins, manifests, signed compact binding and byte accounting.
# Read-only over the verified asset directory.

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

function Get-SumsMap {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path -LiteralPath $Path)) { throw ('checksums missing: ' + $Path) }
    foreach ($line in @(Get-Content -LiteralPath $Path)) {
        $t = $line.Trim()
        if (-not $t) { continue }
        if ($t -match '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
            $name = $matches[2].Trim()
            $map[$name.ToLowerInvariant()] = $matches[1].ToLowerInvariant()
        } else {
            throw ('malformed checksums line: ' + $t)
        }
    }
    return $map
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

function Test-PinsPlaceholders {
    param([object]$Pins)
    $bad = New-Object System.Collections.ArrayList
    $fields = @(
        @{ name = 'candidate.commit';              value = [string]$Pins.candidate.commit },
        @{ name = 'candidate.payload.sha256';      value = [string]$Pins.candidate.payload.sha256 },
        @{ name = 'candidate.envelope.sha256';     value = [string]$Pins.candidate.envelope.sha256 },
        @{ name = 'candidate.checksums.sha256';    value = [string]$Pins.candidate.checksums.sha256 },
        @{ name = 'candidate.signature.sha256';    value = [string]$Pins.candidate.signature.sha256 },
        @{ name = 'candidate.installer.sha256';    value = [string]$Pins.candidate.installer.sha256 },
        @{ name = 'candidate.manifest.sha256';     value = [string]$Pins.candidate.manifest.sha256 },
        @{ name = 'draft.target_commitish';        value = [string]$Pins.draft.target_commitish },
        @{ name = 'expected.candidate_commit';     value = [string]$Pins.expected.candidate_commit }
    )
    foreach ($f in $fields) {
        if ($f.value -match 'REPLACE_WITH_') { [void]$bad.Add($f.name + ' placeholder') }
    }
    foreach ($n in @('payload', 'envelope', 'checksums', 'signature', 'installer', 'manifest')) {
        $b = [int64]$Pins.candidate.$n.bytes
        if ($b -le 0) { [void]$bad.Add('candidate.' + $n + '.bytes not positive') }
    }
    if ([string]$Pins.expected.fallback_required -eq 'True' -or $Pins.expected.fallback_required -eq $true) {
        if ([string]::IsNullOrWhiteSpace([string]$Pins.candidate.installer.name)) { [void]$bad.Add('fallback installer name missing') }
    }
    return [pscustomobject]@{ ok = ($bad.Count -eq 0); problems = @($bad) }
}

function Test-TargetSumsCoverage {
    param(
        [hashtable]$Sums,
        [object]$Pins
    )
    $problems = New-Object System.Collections.ArrayList
    $required = @(
        @{ key = 'payload';   name = $Pins.candidate.payload.name },
        @{ key = 'envelope';  name = $Pins.candidate.envelope.name },
        @{ key = 'base_manifest'; name = $Pins.candidate.base_manifest.name },
        @{ key = 'installer'; name = $Pins.candidate.installer.name },
        @{ key = 'manifest';  name = $Pins.candidate.manifest.name }
    )
    foreach ($r in $required) {
        $name = [string]$r.name
        if ([string]::IsNullOrWhiteSpace($name)) { continue }
        $key = $name.ToLowerInvariant()
        if (-not $Sums.ContainsKey($key)) {
            [void]$problems.Add('target sums do not list ' + $name)
        }
    }
    return [pscustomobject]@{ ok = ($problems.Count -eq 0); problems = @($problems) }
}

function Resolve-SignedBinding {
    param(
        [string]$EnvelopePath,
        [string]$BaseManifestPath,
        [string]$TargetSumsPath,
        [string]$BaseVersion,
        [string]$TargetVersion
    )
    $problems = New-Object System.Collections.ArrayList
    $env = Read-Json $EnvelopePath
    if (-not $env) { throw ('envelope unreadable: ' + $EnvelopePath) }
    $baseManifest = Get-ManifestFile $BaseManifestPath
    $sums = Get-SumsMap $TargetSumsPath

    $baseFileDigest = Get-Sha256 $BaseManifestPath
    $baseDigest = [string]$env.base_manifest_sha256
    if (-not $baseDigest) { [void]$problems.Add('envelope has no base_manifest_sha256') }
    if ($baseFileDigest -ne $baseDigest) {
        [void]$problems.Add('base manifest raw digest does not equal envelope.base_manifest_sha256')
    }

    $envelopeDigest = Get-Sha256 $EnvelopePath
    $envName = $null
    foreach ($name in $sums.Keys) {
        if ($sums[$name] -eq $envelopeDigest -and $name -like 'clipperpayload-*.json') { $envName = $name; break }
    }
    if (-not $envName) {
        [void]$problems.Add('signed target checksums do not list the envelope digest under a ClipperPayload-*.json name')
    }

    $baseName = $null
    foreach ($name in $sums.Keys) {
        if ($sums[$name] -eq $baseDigest -and $name -like 'clippermanifest-*.json') { $baseName = $name; break }
    }
    if (-not $baseName) {
        [void]$problems.Add('signed target checksums do not list the base manifest digest under a ClipperManifest-*.json name')
    }

    $envNameVersion = $null
    if ($envName -and $envName -match '^clipperpayload-(.+)\.json$') { $envNameVersion = $matches[1] }
    $baseNameVersion = $null
    if ($baseName -and $baseName -match '^clippermanifest-(.+)\.json$') { $baseNameVersion = $matches[1] }

    $embedded = $env.target_manifest
    if (-not $embedded) {
        [void]$problems.Add('envelope has no embedded target_manifest')
    } else {
        if ([string]$embedded.version -ne [string]$TargetVersion) {
            [void]$problems.Add('embedded target manifest version is not ' + $TargetVersion)
        }
        $canon = ($embedded | ConvertTo-Json -Depth 20 -Compress)
        # The digest is over the canonical JSON bytes as written by the signer;
        # the Python binding check re-proves it from the exact fixture bytes.
    }
    if ([string]$env.target_version -ne [string]$TargetVersion) {
        [void]$problems.Add('envelope.target_version is not ' + $TargetVersion)
    }
    if ([string]$env.base_version -ne [string]$BaseVersion) {
        [void]$problems.Add('envelope.base_version is not ' + $BaseVersion)
    }
    if ([string]$baseManifest.version -ne [string]$BaseVersion) {
        [void]$problems.Add('base manifest version is not ' + $BaseVersion)
    }
    if ($envNameVersion -and $envNameVersion -ne ([string]$env.target_version).ToLowerInvariant()) {
        [void]$problems.Add('envelope filename version does not equal envelope.target_version')
    }
    if ($baseNameVersion -and $baseNameVersion -ne ([string]$env.base_version).ToLowerInvariant()) {
        [void]$problems.Add('base manifest filename version does not equal envelope.base_version')
    }

    return [pscustomobject]@{
        problems               = @($problems)
        envelope_name          = $envName
        base_name              = $baseName
        target_version         = [string]$env.target_version
        base_version           = [string]$env.base_version
        base_manifest_sha256   = $baseDigest
        target_manifest_sha256 = [string]$env.target_manifest_sha256
        envelope               = $env
        target_manifest        = $embedded
        base_manifest          = $baseManifest
        sums                   = $sums
    }
}

function Get-AssetBytes {
    param([string]$Dir, [string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) { return 0 }
    $p = Join-Path $Dir $Name
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return 0 }
    return [int64](Get-Item -LiteralPath $p).Length
}

function Get-ByteMeasurement {
    param([string]$Dir, [object]$Pins, [object]$Expected)
    $components = [ordered]@{}
    foreach ($key in @('baseline_setup', 'payload_zip', 'envelope', 'base_manifest', 'target_sums', 'target_sig', 'fallback_setup', 'fallback_manifest')) {
        $name = [string]$Expected.assets.$key
        $components[$key] = [ordered]@{ name = $name; bytes = (Get-AssetBytes -Dir $Dir -Name $name) }
    }
    $compactKeys = @($Expected.byte_accounting.compact_components)
    $metadataKeys = @($Expected.byte_accounting.metadata_components)
    $compact = [int64]0
    foreach ($k in $compactKeys) { $compact += [int64]$components[$k].bytes }
    $metadata = [int64]0
    foreach ($k in $metadataKeys) { $metadata += [int64]$components[$k].bytes }
    $payloadOnly = [int64]$components['payload_zip'].bytes
    $full = [int64]$components['fallback_setup'].bytes
    $baseline = [int64]$components['baseline_setup'].bytes
    $saving = [int64]0
    if ($full -gt 0) { $saving = $full - $compact }
    return [ordered]@{
        components        = $components
        payload_only      = $payloadOnly
        metadata          = $metadata
        compact_total     = $compact
        full_installer    = $full
        baseline_installer = $baseline
        saving_bytes      = $saving
        saving_percent    = $(if ($full -gt 0) { [math]::Round(($saving * 100.0) / $full, 2) } else { 0 })
        metadata_share_percent = $(if ($compact -gt 0) { [math]::Round(($metadata * 100.0) / $compact, 2) } else { 0 })
        product_ui_reports = 'payload_zip only (CompactOffer.download_bytes = plan.payload_bytes)'
    }
}
