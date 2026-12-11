# verify.ps1 - manifests, pins, registry and installed-tree assertions.
# Read-only over the verified asset directory and the disposable runner install.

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
    foreach ($stageName in @('stage_a', 'stage_b')) {
        $stage = $Pins.$stageName
        $draft = $Pins.draft.$stageName
        foreach ($field in @(
            @{ name = ($stageName + '.installer.sha256'); value = [string]$stage.installer.sha256 },
            @{ name = ($stageName + '.manifest.sha256'); value = [string]$stage.manifest.sha256 },
            @{ name = ($stageName + '.checksums.sha256'); value = [string]$stage.checksums.sha256 },
            @{ name = ($stageName + '.signature.sha256'); value = [string]$stage.signature.sha256 },
            @{ name = ('draft.' + $stageName + '.tag'); value = [string]$draft.tag },
            @{ name = ('draft.' + $stageName + '.target_commitish'); value = [string]$draft.target_commitish }
        )) {
            if ([string]::IsNullOrWhiteSpace($field.value) -or $field.value -match 'REPLACE_WITH_|YYYY|\.\.\.') {
                [void]$bad.Add($field.name + ' not frozen')
            }
        }
        if ([int64]$draft.release_id -le 0) { [void]$bad.Add('draft.' + $stageName + '.release_id not frozen') }
        foreach ($node in @($stage.installer, $stage.manifest, $stage.checksums, $stage.signature)) {
            if ([int64]$node.bytes -le 0) { [void]$bad.Add($stageName + '.' + $node.name + ' bytes not positive') }
            if ([int64]$node.id -le 0) { [void]$bad.Add($stageName + '.' + $node.name + ' asset id not frozen') }
            if (-not ([string]$node.sha256 -match '^[0-9a-fA-F]{64}$')) { [void]$bad.Add($stageName + '.' + $node.name + ' sha256 not a digest') }
        }
        if ($stageName -eq 'stage_b') {
            foreach ($node in @($stage.base_manifest, $stage.payload, $stage.envelope)) {
                if ([int64]$node.bytes -le 0) { [void]$bad.Add('stage_b.' + $node.name + ' bytes not positive') }
                if ([int64]$node.id -le 0) { [void]$bad.Add('stage_b.' + $node.name + ' asset id not frozen') }
                if (-not ([string]$node.sha256 -match '^[0-9a-fA-F]{64}$')) { [void]$bad.Add('stage_b.' + $node.name + ' sha256 not a digest') }
            }
            if ([int]$stage.setup_interlock_protocol -ne 1) { [void]$bad.Add('stage_b.setup_interlock_protocol is not 1') }
        }
    }
    foreach ($name in @('release.ref')) {
        if ([string]::IsNullOrWhiteSpace([string]$Pins.expected.ref) -or [string]$Pins.expected.ref -notmatch '^refs/heads/qa/') {
            [void]$bad.Add('expected.ref must be the exact qa/** branch')
        }
    }
    return [pscustomobject]@{ ok = ($bad.Count -eq 0); problems = @($bad) }
}

function Get-AssetBytes {
    param([string]$Dir, [string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) { return 0 }
    $p = Join-Path $Dir $Name
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return 0 }
    return [int64](Get-Item -LiteralPath $p).Length
}

function Get-ByteMeasurement {
    param([string]$Dir, [object]$Pins)
    $baseline = Get-AssetBytes $Dir ([string]$Pins.baseline.installer.name)
    $bridge = Get-AssetBytes $Dir ([string]$Pins.stage_a.installer.name)
    $compactInstaller = Get-AssetBytes $Dir ([string]$Pins.stage_b.installer.name)
    $payload = Get-AssetBytes $Dir ([string]$Pins.stage_b.payload.name)
    $envelope = Get-AssetBytes $Dir ([string]$Pins.stage_b.envelope.name)
    $baseManifest = Get-AssetBytes $Dir ([string]$Pins.stage_b.base_manifest.name)
    $sums = Get-AssetBytes $Dir ([string]$Pins.stage_b.checksums.name)
    $sig = Get-AssetBytes $Dir ([string]$Pins.stage_b.signature.name)
    $compactTotal = $payload + $envelope + $baseManifest + $sums + $sig
    $metadata = $envelope + $baseManifest + $sums + $sig
    $saving = [int64]0
    if ($compactInstaller -gt 0) { $saving = $compactInstaller - $compactTotal }
    return [ordered]@{
        baseline_installer = $baseline
        bridge_installer = $bridge
        compact_installer = $compactInstaller
        payload_only = $payload
        metadata = $metadata
        compact_total = $compactTotal
        saving_bytes = $saving
        saving_percent = $(if ($compactInstaller -gt 0) { [math]::Round(($saving * 100.0) / $compactInstaller, 2) } else { 0 })
        metadata_share_percent = $(if ($compactTotal -gt 0) { [math]::Round(($metadata * 100.0) / $compactTotal, 2) } else { 0 })
        product_ui_reports = 'payload_zip only (CompactOffer.download_bytes = plan.payload_bytes)'
    }
}

function Get-InstallDir {
    param([object]$Expected)
    $value = Get-RegValue -Key $Expected.install.registry_uninstall -Name 'InstallLocation'
    if ([string]::IsNullOrWhiteSpace($value)) {
        $value = Get-RegValue -Key $Expected.install.registry_install_dir -Name 'InstallDir'
    }
    return $value
}

function Get-TransactionRoot {
    param([string]$InstallDir, [object]$Expected)
    $config = Join-Path $InstallDir ([string]$Expected.launcher_subdir)
    $config = Join-Path $config ([string]$Expected.launcher_config)
    if (-not (Test-Path -LiteralPath $config)) { return $null }
    $json = Read-Json $config
    if (-not $json) { return $null }
    return [string]$json.transaction_root
}

function Test-PackagedModuleIdentity {
    param(
        [object]$Identity,
        [object]$Manifest,
        [string]$InstallRoot
    )
    $problems = New-Object System.Collections.ArrayList
    $modules = [ordered]@{}
    if (-not $Identity) {
        return [pscustomobject]@{ ok = $false; problems = @('no module identity was reported'); modules = $modules }
    }
    if (-not $Manifest) {
        return [pscustomobject]@{ ok = $false; problems = @('signed manifest unreadable'); modules = $modules }
    }
    $byPath = @{}
    foreach ($f in @($Manifest.files)) {
        $byPath[([string]$f.path).ToLowerInvariant()] = $f
    }
    $rootFull = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\')
    foreach ($pair in @(
        @{ label = 'update.py'; rel = '_internal/clipper/update.py'; sha = [string]$Identity.module_sha256; file = [string]$Identity.module_file },
        @{ label = 'compact_offer.py'; rel = '_internal/clipper/compact_offer.py'; sha = [string]$Identity.compact_offer_sha256; file = [string]$Identity.compact_offer_file }
    )) {
        $entry = $byPath[$pair.rel.ToLowerInvariant()]
        if (-not $entry) {
            [void]$problems.Add('signed manifest does not list ' + $pair.rel)
            continue
        }
        if ([string]::IsNullOrWhiteSpace($pair.file)) {
            [void]$problems.Add($pair.label + ': imported path missing')
            continue
        }
        $actual = [IO.Path]::GetFullPath($pair.file)
        $expected = [IO.Path]::GetFullPath((Join-Path $rootFull ($pair.rel -replace '/', '\')))
        if ($actual -ne $expected) {
            [void]$problems.Add($pair.label + ': imported from ' + $actual + ' not ' + $expected)
        }
        if ($pair.sha -ne ([string]$entry.sha256).ToLowerInvariant()) {
            [void]$problems.Add($pair.label + ': imported bytes differ from the signed manifest')
        }
        $modules[$pair.label] = [ordered]@{ path = $actual; sha256 = $pair.sha; signed_sha256 = ([string]$entry.sha256).ToLowerInvariant() }
    }
    return [pscustomobject]@{ ok = ($problems.Count -eq 0); problems = @($problems); modules = $modules }
}

function Test-InstallVersion {
    param([string]$InstallDir, [string]$Version, [object]$Expected)
    $problems = New-Object System.Collections.ArrayList
    $build = Get-BuildInfoVersion $InstallDir
    if ($build -ne $Version) { [void]$problems.Add('BUILD_INFO=' + $build + ' expected=' + $Version) }
    $display = Get-RegValue -Key $Expected.install.registry_uninstall -Name 'DisplayVersion'
    if ($display -ne $Version) { [void]$problems.Add('DisplayVersion=' + $display + ' expected=' + $Version) }
    $regDir = Get-RegValue -Key $Expected.install.registry_install_dir -Name 'InstallDir'
    if ($regDir -and ([IO.Path]::GetFullPath($regDir) -ne [IO.Path]::GetFullPath($InstallDir))) {
        [void]$problems.Add('HKCU InstallDir=' + $regDir + ' expected=' + $InstallDir)
    }
    return [pscustomobject]@{ ok = ($problems.Count -eq 0); problems = @($problems); build_info = $build; display_version = $display }
}

function Wait-ForCondition {
    param(
        [scriptblock]$Probe,
        [int]$TimeoutSeconds = 180,
        [int]$IntervalMs = 500
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $value = $null
        try { $value = & $Probe } catch { $value = $null }
        if ($value) { return $value }
        Start-Sleep -Milliseconds $IntervalMs
    }
    return $null
}
