# compact.ps1 - Stage B: 0.9.13 compact normal path, forced first-rename refusal,
# then exactly one trusted signed full fallback.
#
# B2/B3 are one continuous production-shaped run:
#   * the real packaged launcher applies the compact update with --progress --relaunch;
#   * the harness holds the install root only long enough to force the first rename
#     to fail, monitors the durable correlated refusal, and releases the hold
#     BEFORE the app's automatic fallback reaches Setup;
#   * the launcher itself spawns the prior app once; the harness never starts
#     Clipper for the fallback path;
#   * that app consumes the consent and starts the signed full Setup once; the
#     final 0.9.13 app is then observed by process identity.
# If the hold cannot be released before the fallback Setup begins, B2/B3 record
# BLOCKED and never a false PASS.

function Invoke-PythonTool {
    param([string]$Script, [string[]]$Arguments, [int]$TimeoutSec = 600)
    $argStr = ('"{0}" {1}' -f $Script, ($Arguments -join ' '))
    $run = Invoke-Bounded -File $script:Python -ArgStr $argStr -TimeoutSec $TimeoutSec
    $obj = $null
    try { $obj = ($run.stdout | ConvertFrom-Json) } catch { }
    return [pscustomobject]@{ exit = $run.exit; timed_out = $run.timed_out; json = $obj; stdout = $run.stdout; stderr = $run.stderr }
}

function Get-ApplyOutcome {
    param([string]$Version)
    return (Read-Json (Join-Path $script:Txn ('outcomes\apply-' + $Version + '.json')))
}

function Copy-ProductRecords {
    param([string]$Tag)
    $root = Join-Path $env:LOCALAPPDATA 'Clipper'
    $dest = Join-Path $script:DetailDir ('records\' + $Tag)
    try { New-Item -ItemType Directory -Force -Path $dest | Out-Null } catch { return }
    foreach ($rel in @('update.log', 'update-result.json', 'activation.json', 'setup-interlock.json', 'setup-claim.txt', 'apply-attempt.json')) {
        $src = Join-Path $root $rel
        if (Test-Path -LiteralPath $src -PathType Leaf) {
            try { Copy-Item -LiteralPath $src -Destination (Join-Path $dest $rel) -Force } catch { }
        }
    }
    foreach ($pattern in @('outcomes\*', 'fallback\*')) {
        try { Copy-Item -Path (Join-Path $root $pattern) -Destination $dest -Force -Recurse -ErrorAction SilentlyContinue } catch { }
    }
}

function Start-ToolProcess {
    param([string]$Script, [string[]]$Arguments, [string]$Tag)
    $out = Join-Path $script:LogDir ($Tag + '.out.txt')
    $err = Join-Path $script:LogDir ($Tag + '.err.txt')
    $argStr = ('"{0}" {1}' -f $Script, ($Arguments -join ' '))
    $proc = Start-Process -FilePath $script:Python -ArgumentList $argStr -PassThru -NoNewWindow -RedirectStandardOutput $out -RedirectStandardError $err
    return [pscustomobject]@{ proc = $proc; stdout = $out; stderr = $err }
}

function Stop-ToolProcess {
    param([object]$Probe, [string]$StopFile, [int]$WaitSeconds = 30)
    if (-not $Probe) { return }
    try { [IO.File]::WriteAllText($StopFile, 'stop') } catch { }
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while (-not $Probe.proc.HasExited -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 200; $Probe.proc.Refresh() }
    if (-not $Probe.proc.HasExited) { try { Stop-Process -Id $Probe.proc.Id -Force } catch { } }
}

function Stage-Compact {
    param([string]$EvidenceName)
    $run = Invoke-LaneDriver -Mode 'compact-stage' -TimeoutSec 1800
    $stagedOk = $false
    if ($run.exit -eq 0 -and $run.json) {
        # lane_driver wraps the product's stage_for_runner result under ``staged``.
        # Only that nested projection (not the outer driver envelope) may reach
        # mode_compact_consent, and only when it matches the pinned identity.
        $staged = $run.json.staged
        if ($staged) {
            $expectedVersion = [string]$script:Pins.stage_b.version
            $expectedBase = [string]$script:Pins.stage_b.base_version
            $expectedDigest = ([string]$script:Pins.stage_b.envelope.sha256).ToLowerInvariant()
            $stagedOk = (
                ([string]$staged.version -ceq $expectedVersion) -and
                ([string]$staged.base_version -ceq $expectedBase) -and
                (([string]$staged.envelope_digest).ToLowerInvariant() -ceq $expectedDigest)
            )
        }
        if ($stagedOk) {
            $projection = [ordered]@{
                schema = 1
                kind = 'compact-stage-projection'
                version = [string]$staged.version
                base_version = [string]$staged.base_version
                envelope_digest = ([string]$staged.envelope_digest).ToLowerInvariant()
                base_manifest_digest = ([string]$staged.base_manifest_digest).ToLowerInvariant()
                staging_root = [string]$staged.staging_root
                verified_files = [int]$staged.verified_files
                complete = [bool]$staged.complete
                install_root = [string]$staged.install_root
                transaction_root = [string]$staged.transaction_root
            }
            try { Write-Json (Join-Path $script:DetailDir $EvidenceName) $projection } catch { $stagedOk = $false }
        }
        if (-not $stagedOk) {
            # Never leave a consumable consent input when the pinned projection is absent.
            Remove-Item -LiteralPath (Join-Path $script:DetailDir $EvidenceName) -Force -ErrorAction SilentlyContinue
        }
    }
    $run | Add-Member -NotePropertyName staged_ok -NotePropertyValue $stagedOk -Force
    return $run
}

function New-Consent {
    param([string]$StagedJson, [string]$AttemptId, [string]$Tag)
    return (Invoke-LaneDriver -Mode 'compact-consent' -Extra @(
        '--staged-json', ('"{0}"' -f $StagedJson),
        '--attempt-id', $AttemptId,
        '--tag', $Tag
    ) -TimeoutSec 300)
}

function Get-ClipperIdentity {
    $items = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -eq 'Clipper.exe' -and $_.ExecutablePath -and
        $_.ExecutablePath.StartsWith($script:Install + '\', [StringComparison]::OrdinalIgnoreCase)
    })
    $out = @()
    foreach ($item in $items) {
        $created = $null
        try { $created = ([datetime]$item.CreationDate).ToUniversalTime().ToString('o') } catch { }
        $out += [ordered]@{
            pid = [int]$item.ProcessId
            parent_process_id = [int]$item.ParentProcessId
            creation_utc = $created
            executable_path = [string]$item.ExecutablePath
            command_line = [string]$item.CommandLine
        }
    }
    return @($out)
}

function Test-ExactRefusal {
    param([object]$Outcome, [string]$AttemptId)
    if (-not $Outcome) { return $false }
    return (
        (([string]$Outcome.status) -eq 'refused') -and
        (([bool]$Outcome.applied) -eq $false) -and
        (([string]$Outcome.install_state) -in @('unchanged', 'rolled_back')) -and
        (([string]$Outcome.install_state_evidence) -eq 'signed-base-verified') -and
        (([int]$Outcome.winerror) -in @(5, 32, 33)) -and
        (([int]$Outcome.rename_attempts) -eq [int]$script:Expected.compact_contract.first_rename_attempts) -and
        (([string]$Outcome.attempt_id) -eq $AttemptId)
    )
}

function Phase-B0 {
    $ok = ($script:AssetsReport.ok -eq $true)
    Add-Result 'B0-compact-staging' 'signed_gate' $(if ($ok) { 'PASS' } else { 'FAIL' }) 'verify-assets.ps1'
    $envelope = Read-Json (Join-Path $script:AssetDir ([string]$script:Pins.stage_b.envelope.name))
    if ($envelope) {
        Add-Result 'B0-compact-staging' 'protocol' $(if ([int]$envelope.setup_interlock_protocol -eq 1) { 'PASS' } else { 'FAIL' }) ('protocol=' + [string]$envelope.setup_interlock_protocol)
        Add-Result 'B0-compact-staging' 'base_version' $(if ([string]$envelope.base_version -eq '0.9.12') { 'PASS' } else { 'FAIL' }) ([string]$envelope.base_version)
        Add-Result 'B0-compact-staging' 'target_manifest_binding' $(if ([string]$envelope.target_manifest_sha256 -eq [string]$script:Pins.stage_b.manifest.sha256) { 'PASS' } else { 'FAIL' }) ([string]$envelope.target_manifest_sha256)
        $sumsMap = Get-SumsMap (Join-Path $script:AssetDir ([string]$script:Pins.stage_b.checksums.name))
        $installerKey = ([string]$script:Pins.stage_b.installer.name).ToLowerInvariant()
        $sumsBind = $sumsMap.ContainsKey($installerKey) -and ($sumsMap[$installerKey] -eq ([string]$script:Pins.stage_b.installer.sha256).ToLowerInvariant())
        Add-Result 'B0-compact-staging' 'installer_binding' $(if ($sumsBind) { 'PASS' } else { 'FAIL' }) 'signed SHA256SUMS-0.9.13.txt binds the installer digest (envelope has no installer field)'
    } else {
        Add-Result 'B0-compact-staging' 'protocol' 'FAIL' 'envelope unreadable'
    }
    $baseA = Join-Path $script:AssetDir ([string]$script:Pins.stage_a.manifest.name)
    $baseB = Join-Path $script:AssetDir ([string]$script:Pins.stage_b.base_manifest.name)
    Add-Result 'B0-compact-staging' 'base_manifest_parity' $(if ((Get-Sha256 $baseA) -eq (Get-Sha256 $baseB)) { 'PASS' } else { 'FAIL' }) '0.9.12 manifest is byte-identical in both signed sets'
}

function Phase-B1 {
    Stop-ClipperAll
    $null = Resolve-InstallPaths
    $before = Get-BuildInfoVersion $script:Install
    if ($before -ne [string]$script:Pins.stage_a.version) {
        Add-Result 'B1-compact-apply' 'base' 'FAIL' ('expected 0.9.12 baseline, found ' + $before)
        return
    }
    $accessBefore = Get-AccessSummary -Path $script:AccessB
    # The installer can still be finalizing its tree right after BUILD_INFO flips.
    $ready = Wait-ForCondition -TimeoutSeconds 120 -Probe {
        return (Test-Path -LiteralPath (Join-Path $script:Install '_internal\clipper\__init__.py'))
    }
    Add-Result 'B1-compact-apply' 'install_tree_ready' $(if ($ready) { 'PASS' } else { 'FAIL' }) 'installed _internal package present before the driver import'
    if (-not $ready) { return }
    $stagedRun = Stage-Compact -EvidenceName 'b1-staged.json'
    if ($stagedRun.exit -ne 0 -or -not $stagedRun.json -or -not $stagedRun.staged_ok) {
        Add-Result 'B1-compact-apply' 'stage' 'FAIL' ('exit=' + $stagedRun.exit + ' pinned_staged_projection=' + [bool]$stagedRun.staged_ok + ' ' + [string]$stagedRun.stderr)
        return
    }
    $contract = $stagedRun.json.contract
    $baseManifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Pins.stage_b.base_manifest.name))
    $mod = Test-PackagedModuleIdentity -Identity $stagedRun.json.module_identity -Manifest $baseManifest -InstallRoot $script:Install
    Add-Result 'B1-compact-apply' 'packaged_module_identity' $(if ($mod.ok) { 'PASS' } else { 'FAIL' }) ($(if ($mod.ok) { 'imported 0.9.12 update.py and compact_offer.py match the signed base manifest' } else { $mod.problems -join ' | ' }))
    $stageOk = $contract.payload_bytes_ok -and $contract.payload_sha_ok -and $contract.complete -and ([int]$contract.verified_files -gt 0)
    Add-Result 'B1-compact-apply' 'stage' $(if ($stageOk) { 'PASS' } else { 'FAIL' }) ('files=' + [string]$contract.verified_files + ' complete=' + [string]$contract.complete)
    if (-not $stageOk) { return }

    $stagedJson = Join-Path $script:DetailDir 'b1-staged.json'
    $attemptId = [guid]::NewGuid().ToString()
    $consent = New-Consent -StagedJson $stagedJson -AttemptId $attemptId -Tag ('v' + [string]$script:Pins.stage_b.version)
    if ($consent.exit -ne 0 -or -not $consent.json -or -not $consent.json.ok) {
        Add-Result 'B1-compact-apply' 'consent' 'FAIL' ('exit=' + $consent.exit + ' ' + [string]$consent.stderr)
        return
    }
    Add-Result 'B1-compact-apply' 'consent' 'PASS' ('attempt=' + $attemptId)

    $cardStop = Join-Path $script:DetailDir 'b1-card.stop'
    $card = Start-ProbeProcess -Script (Join-Path $script:Tools 'card_probe.ps1') -Tag 'b1-card' -Arguments @(
        '-OutputDir', ('"{0}"' -f (Join-Path $script:DetailDir 'b1-card')),
        '-DurationSeconds', '900',
        '-StopFile', ('"{0}"' -f $cardStop)
    )
    $clipStop = Join-Path $script:DetailDir 'b1-clipper.stop'
    $clip = Start-ProbeProcess -Script (Join-Path $script:Tools 'process_watch.ps1') -Tag 'b1-clipper-process' -Arguments @(
        '-OutFile', ('"{0}"' -f (Join-Path $script:DetailDir 'b1-clipper-process.json')),
        '-NamePattern', '^Clipper\.exe$',
        '-DurationSeconds', '1200',
        '-StopFile', ('"{0}"' -f $clipStop)
    )
    $apply = Invoke-Launcher -Arguments @('apply', '--wait-pid', '0', '--relaunch', '--progress', '--attempt-id', $attemptId) -TimeoutSec 1800
    Stop-ToolProcess -Probe $card -StopFile $cardStop
    Stop-ToolProcess -Probe $clip -StopFile $clipStop
    Add-Result 'B1-compact-apply' 'launcher_exit' $(if ($apply.exit -eq 0) { 'PASS' } else { 'FAIL' }) ('exit=' + $apply.exit)

    $outcome = Get-ApplyOutcome ([string]$script:Pins.stage_b.version)
    if ($outcome) {
        $okOutcome = ([string]$outcome.status -eq 'applied') -and ([bool]$outcome.applied) -and ([bool]$outcome.relaunched)
        Add-Result 'B1-compact-apply' 'outcome' $(if ($okOutcome) { 'PASS' } else { 'FAIL' }) ('status=' + [string]$outcome.status + ' applied=' + [string]$outcome.applied + ' relaunched=' + [string]$outcome.relaunched)
        Add-Result 'B1-compact-apply' 'outcome_identity' $(if ([string]$outcome.attempt_id -eq $attemptId -and [string]$outcome.envelope_sha256 -eq [string]$script:Pins.stage_b.envelope.sha256) { 'PASS' } else { 'FAIL' }) ('attempt=' + [string]$outcome.attempt_id)
    } else {
        Add-Result 'B1-compact-apply' 'outcome' 'FAIL' 'apply-0.9.13.json missing'
    }

    $cardJson = Read-Json (Join-Path $script:DetailDir 'b1-card\card-samples.json')
    if ($cardJson) {
        $okCard = ([int]$cardJson.distinct_phase_count -ge 3) -and ([int]$cardJson.determinate_progress_samples -ge 1) -and (@($cardJson.pngs).Count -ge 2)
        Add-Result 'B1-compact-apply' 'live_card' $(if ($okCard) { 'PASS' } else { 'FAIL' }) ('phases=' + [string]$cardJson.distinct_phase_count + ' determinate=' + [string]$cardJson.determinate_progress_samples + ' pngs=' + @($cardJson.pngs).Count)
        # Truthful owner check: the captured window must belong to the packaged
        # launcher/app, not an unrelated process, and be the real card class.
        $ownerBad = @()
        foreach ($s in @($cardJson.samples)) {
            $nm = [string]$s.process_name
            $exe = [string]$s.executable_path
            $cls = [string]$s.class_name
            $ownerOk = ($nm -in @('Clipper', 'ClipperLauncher')) -and ($cls -eq 'ClipperUpdateCard')
            if ($ownerOk -and $exe) {
                $ownerOk = $exe.StartsWith($script:Install + '\', [StringComparison]::OrdinalIgnoreCase) -or
                    $exe.StartsWith($script:StableDir + '\', [StringComparison]::OrdinalIgnoreCase)
            }
            if (-not $ownerOk) { $ownerBad += ('pid=' + [string]$s.pid + ' name=' + $nm + ' class=' + $cls + ' exe=' + $exe) }
        }
        Add-Result 'B1-compact-apply' 'live_card_owner' $(if ($ownerBad.Count -eq 0) { 'PASS' } else { 'FAIL' }) ($(if ($ownerBad.Count -eq 0) { 'all samples belong to the packaged launcher/app' } else { ($ownerBad | Select-Object -First 3) -join ' | ' }))
    } else {
        Add-Result 'B1-compact-apply' 'live_card' 'BLOCKED' 'no card samples (no desktop?)'
    }

    $ver = Test-InstallVersion -InstallDir $script:Install -Version ([string]$script:Pins.stage_b.version) -Expected $script:Expected
    Add-Result 'B1-compact-apply' 'version' $(if ($ver.ok) { 'PASS' } else { 'FAIL' }) ($ver.problems -join ' | ')
    $manifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Pins.stage_b.manifest.name))
    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $manifest -AllowExtra $true
    Add-Result 'B1-compact-apply' 'tree' $(if ($tree.ok) { 'PASS' } else { 'FAIL' }) ('checked=' + $tree.checked + ' missing=' + $tree.missing.Count + ' corrupt=' + $tree.corrupt.Count)
    $sent = Test-Sentinels -Map $script:Sentinels
    Add-Result 'B1-compact-apply' 'sentinels' $(if ($sent.ok) { 'PASS' } else { 'FAIL' }) ('missing=' + $sent.missing.Count + ' changed=' + $sent.changed.Count)

    $state = Test-NoBackupOrJournal
    Add-Result 'B1-compact-apply' 'journal_backup' $(if ($state.backups -eq 0 -and -not $state.journal_present) { 'PASS' } else { 'FAIL' }) ('backups=' + $state.backups + ' journal=' + $state.journal_state)
    $attempt = Read-Json (Join-Path $script:Txn 'apply-attempt.json')
    Add-Result 'B1-compact-apply' 'attempt_record' $(if ($attempt -and [string]$attempt.attempt_id -eq $attemptId -and [string]$attempt.envelope_sha256 -eq [string]$script:Pins.stage_b.envelope.sha256) { 'PASS' } else { 'FAIL' }) ('attempt=' + [string]$attempt.attempt_id)
    Add-Result 'B1-compact-apply' 'staged_consumed' $(if (-not (Test-Path -LiteralPath (Join-Path $script:Txn 'staged'))) { 'PASS' } else { 'FAIL' }) ''
    $lock = Join-Path $script:Txn 'transaction.lock'
    $lockFree = $true
    try { if (Test-Path -LiteralPath $lock) { $fs = [IO.File]::Open($lock, 'Open', 'ReadWrite', 'None'); $fs.Close() } } catch { $lockFree = $false }
    Add-Result 'B1-compact-apply' 'lock_released' $(if ($lockFree) { 'PASS' } else { 'FAIL' }) ''

    $accessAfter = Get-AccessSummary -Path $script:AccessB
    $payloadName = [string]$script:Pins.stage_b.payload.name
    $gets = 0
    if ($accessAfter.by_asset.Contains($payloadName)) { $gets = [int]$accessAfter.by_asset[$payloadName].gets }
    $beforeGets = 0
    if ($accessBefore.by_asset.Contains($payloadName)) { $beforeGets = [int]$accessBefore.by_asset[$payloadName].gets }
    Add-Result 'B1-compact-apply' 'payload_gets' $(if (($gets - $beforeGets) -eq [int]$script:Pins.quotas.compact_payload_gets) { 'PASS' } else { 'FAIL' }) ([string]($gets - $beforeGets))
    Copy-ProductRecords -Tag 'b1'
    Stop-ClipperAll
}

function Phase-B2 {
    Stop-ClipperAll
    $script:B2LauncherPid = 0
    $script:B2Refusal = $null
    $script:B2TimingOk = $false
    $script:B2PriorApp = $null
    $script:B2ReleaseAtUtc = $null
    # The 0.9.12 full-only installer must run over the live 0.9.13 tree: the
    # product uninstaller deliberately preserves user files, so an uninstalled
    # folder is no longer a confirmed Clipper install and Setup refuses it (exit 3).
    $previousVersion = Get-BuildInfoVersion $script:Install
    Add-Result 'B2-forced-refusal' 'previous_tree' 'INFO' ('version=' + [string]$previousVersion)
    Stop-ClipperAll
    $launcherGone = Wait-ForCondition -TimeoutSeconds 60 -Probe {
        $p = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'ClipperLauncher' })
        return ($p.Count -eq 0)
    }
    $stableExists = Test-Path -LiteralPath $script:StableDir
    $stableFiles = @()
    if ($stableExists) { $stableFiles = @(Get-ChildItem -LiteralPath $script:StableDir -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name }) }
    Add-Result 'B2-forced-refusal' 'pre_reinstall_state' $(if ($launcherGone) { 'PASS' } else { 'FAIL' }) ('launcher_gone=' + [bool]$launcherGone + ' stable=' + [bool]$stableExists + ' files=' + ($stableFiles -join ',') + ' install_exe=' + [bool](Test-Path -LiteralPath (Join-Path $script:Install 'Clipper.exe')))
    try {
        $reinstall = Invoke-BaselineInstall -Installer ([string]$script:Pins.stage_a.installer.name) -Version ([string]$script:Pins.stage_a.version)
    } catch {
        Add-Result 'B2-forced-refusal' 'reinstall_baseline' 'FAIL' $_.Exception.Message
        return
    }
    if ($reinstall.exit -ne 0) { Add-Result 'B2-forced-refusal' 'reinstall_baseline' 'FAIL' ('exit=' + $reinstall.exit); return }
    Add-Result 'B2-forced-refusal' 'reinstall_baseline' 'PASS' '0.9.12 restored from signed bridge installer'
    $ready = Wait-ForCondition -TimeoutSeconds 120 -Probe {
        return (Test-Path -LiteralPath (Join-Path $script:Install '_internal\clipper\__init__.py'))
    }
    Add-Result 'B2-forced-refusal' 'install_tree_ready' $(if ($ready) { 'PASS' } else { 'FAIL' }) 'installed _internal package present before the driver import'
    if (-not $ready) { return }
    $defaultRoot = Join-Path $env:LOCALAPPDATA 'Clipper'
    $rootOk = ([IO.Path]::GetFullPath($script:Txn).TrimEnd('\') -ieq [IO.Path]::GetFullPath($defaultRoot).TrimEnd('\'))
    Add-Result 'B2-forced-refusal' 'state_root_matches_app' $(if ($rootOk) { 'PASS' } else { 'FAIL' }) ('launcher=' + $script:Txn + ' app_default=' + $defaultRoot)
    $script:Sentinels = Initialize-Sentinels -Tag 'refusal'

    $stagedRun = Stage-Compact -EvidenceName 'b2-staged.json'
    if ($stagedRun.exit -ne 0 -or -not $stagedRun.json -or -not $stagedRun.staged_ok) {
        Add-Result 'B2-forced-refusal' 'stage' 'FAIL' ('exit=' + $stagedRun.exit + ' pinned_staged_projection=' + [bool]$stagedRun.staged_ok + ' ' + [string]$stagedRun.stderr)
        return
    }
    $contract = $stagedRun.json.contract
    $baseManifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Pins.stage_b.base_manifest.name))
    $mod = Test-PackagedModuleIdentity -Identity $stagedRun.json.module_identity -Manifest $baseManifest -InstallRoot $script:Install
    Add-Result 'B2-forced-refusal' 'packaged_module_identity' $(if ($mod.ok) { 'PASS' } else { 'FAIL' }) ($(if ($mod.ok) { 'imported 0.9.12 update.py and compact_offer.py match the signed base manifest' } else { $mod.problems -join ' | ' }))
    $stageOk = $contract.payload_bytes_ok -and $contract.payload_sha_ok -and $contract.complete -and ([int]$contract.verified_files -gt 0)
    Add-Result 'B2-forced-refusal' 'stage' $(if ($stageOk) { 'PASS' } else { 'FAIL' }) ('files=' + [string]$contract.verified_files + ' complete=' + [string]$contract.complete)
    if (-not $stageOk) { return }
    $attemptId = [guid]::NewGuid().ToString()
    $consent = New-Consent -StagedJson (Join-Path $script:DetailDir 'b2-staged.json') -AttemptId $attemptId -Tag ('v' + [string]$script:Pins.stage_b.version)
    if ($consent.exit -ne 0 -or -not $consent.json -or -not $consent.json.ok) {
        Add-Result 'B2-forced-refusal' 'consent' 'FAIL' ('exit=' + $consent.exit)
        return
    }
    Add-Result 'B2-forced-refusal' 'consent' 'PASS' ('attempt=' + $attemptId)

    $ready = Join-Path $script:DetailDir 'b2-hold-ready.json'
    $release = Join-Path $script:DetailDir 'b2-hold-release'
    $holdResult = Join-Path $script:DetailDir 'b2-hold-result.json'
    Remove-Item -LiteralPath $ready, $release, $holdResult -Force -ErrorAction SilentlyContinue
    $holdArgs = @(
        '--install-root', ('"{0}"' -f $script:Install),
        '--work-dir', ('"{0}"' -f (Join-Path $script:DetailDir 'b2-hold-work')),
        '--ready-file', ('"{0}"' -f $ready),
        '--release-file', ('"{0}"' -f $release),
        '--result-file', ('"{0}"' -f $holdResult),
        '--timeout', '900'
    )
    $hold = Start-ToolProcess -Script (Join-Path $script:Tools 'hold_install.py') -Arguments $holdArgs -Tag 'b2-hold'
    $readyDeadline = (Get-Date).AddSeconds(60)
    while (-not (Test-Path -LiteralPath $ready) -and (Get-Date) -lt $readyDeadline) { Start-Sleep -Milliseconds 200; $hold.proc.Refresh() }
    $readyJson = Read-Json $ready
    if (-not $readyJson -or -not $readyJson.ok) {
        Add-Result 'B2-forced-refusal' 'hold_probe' 'BLOCKED' 'the no-delete-share handle did not produce WinError 32 in its self-probe'
        try { [IO.File]::WriteAllText($release, 'release') } catch { }
        return
    }
    Add-Result 'B2-forced-refusal' 'hold_probe' 'PASS' ('winerror=' + [string]$readyJson.probe.winerror)

    # Long-lived evidence for the continuous B2 -> B3 run.
    $script:B2SetupStop = Join-Path $script:DetailDir 'b2-setup.stop'
    $script:B2SetupWatch = Start-ProbeProcess -Script (Join-Path $script:Tools 'process_watch.ps1') -Tag 'b2-setup-process' -Arguments @(
        '-OutFile', ('"{0}"' -f (Join-Path $script:DetailDir 'b2-setup-process.json')),
        '-NamePattern', '^ClipperSetup',
        '-DurationSeconds', '1800',
        '-StopFile', ('"{0}"' -f $script:B2SetupStop)
    )
    $script:B2ClaimOut = Join-Path $script:DetailDir 'b2-claim-watch.json'
    $script:B2ClaimStop = Join-Path $script:DetailDir 'b2-claim.stop'
    $script:B2ClaimWatch = Start-ToolProcess -Script (Join-Path $script:Tools 'claim_watch.py') -Arguments @(
        '--transaction-root', ('"{0}"' -f $script:Txn),
        '--out', ('"{0}"' -f $script:B2ClaimOut),
        '--timeout', '1800',
        '--stop-file', ('"{0}"' -f $script:B2ClaimStop)
    )
    $script:B2ClipperStop = Join-Path $script:DetailDir 'b2-clipper.stop'
    $script:B2ClipperWatch = Start-ProbeProcess -Script (Join-Path $script:Tools 'process_watch.ps1') -Tag 'b2-clipper-process' -Arguments @(
        '-OutFile', ('"{0}"' -f (Join-Path $script:DetailDir 'b2-clipper-process.json')),
        '-NamePattern', '^Clipper\.exe$',
        '-DurationSeconds', '1800',
        '-StopFile', ('"{0}"' -f $script:B2ClipperStop)
    )
    $script:B3AccessBefore = Get-AccessSummary -Path $script:AccessB
    $script:B2TimingOk = $false
    $script:B2PriorApp = $null
    $script:B2Refusal = $null

    # The actual packaged launcher applies with its normal attended + relaunch path.
    # Record the exact log offset before the prior app can spawn the helper, so B3
    # reads only this attempt's lines and can stop early on a known terminal state.
    $script:B2UpdateLog = Join-Path $env:LOCALAPPDATA 'Clipper\update.log'
    $script:B2UpdateLogOffset = 0
    if (Test-Path -LiteralPath $script:B2UpdateLog) {
        $script:B2UpdateLogOffset = [int64](Get-Item -LiteralPath $script:B2UpdateLog).Length
    }
    $launcherArg = @(
        '--config', ('"{0}"' -f (Get-LauncherConfig)),
        '--json', 'apply',
        '--wait-pid', '0',
        '--relaunch',
        '--progress',
        '--attempt-id', $attemptId
    ) -join ' '
    $launcherOut = Join-Path $script:LogDir 'b2-launcher.out.txt'
    $launcherErr = Join-Path $script:LogDir 'b2-launcher.err.txt'
    $savedModulePath = $null
    if ($script:CleanPSModulePath) {
        $savedModulePath = $env:PSModulePath
        $env:PSModulePath = [string]$script:CleanPSModulePath
    }
    try {
        $launcherProc = Start-Process -FilePath (Get-LauncherExe) -ArgumentList $launcherArg -PassThru -NoNewWindow -RedirectStandardOutput $launcherOut -RedirectStandardError $launcherErr
    } finally {
        if ($null -ne $savedModulePath) { $env:PSModulePath = $savedModulePath }
    }
    $launcherStarted = Get-Date
    $script:B2LauncherPid = [int]$launcherProc.Id
    $script:B2LauncherStartUtc = $launcherStarted.ToUniversalTime().ToString('o')

    $refusal = $null
    $releaseAt = $null
    $claimBeforeRelease = $false
    $setupBeforeRelease = $false
    $deadline = (Get-Date).AddSeconds(300)
    try {
        while ((Get-Date) -lt $deadline) {
            $o = Get-ApplyOutcome ([string]$script:Pins.stage_b.version)
            if (Test-ExactRefusal -Outcome $o -AttemptId $attemptId) { $refusal = $o; break }
            if ($launcherProc.HasExited) {
                $launcherProc.Refresh()
                Start-Sleep -Milliseconds 300
                $o = Get-ApplyOutcome ([string]$script:Pins.stage_b.version)
                if (Test-ExactRefusal -Outcome $o -AttemptId $attemptId) { $refusal = $o }
                break
            }
            Start-Sleep -Milliseconds 20
        }
        if ($refusal) {
            $claimBeforeRelease = Test-Path -LiteralPath (Join-Path $script:Txn 'setup-claim.txt')
            $setupBeforeRelease = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^ClipperSetup' }).Count -gt 0
            $script:B2Refusal = $refusal
            $verdict = [ordered]@{
                schema = 1
                kind = 'first-rename-refusal-verdict'
                attempt_id = $attemptId
                launcher_pid = $script:B2LauncherPid
                launcher_started_utc = $script:B2LauncherStartUtc
                outcome_path = (Join-Path $script:Txn ('outcomes\apply-' + [string]$script:Pins.stage_b.version + '.json'))
                status = [string]$refusal.status
                applied = [bool]$refusal.applied
                install_state = [string]$refusal.install_state
                install_state_evidence = [string]$refusal.install_state_evidence
                winerror = [int]$refusal.winerror
                rename_attempts = [int]$refusal.rename_attempts
                claim_before_release = [bool]$claimBeforeRelease
                setup_before_release = [bool]$setupBeforeRelease
                recorded_at = (Now-Utc)
                release_pending = $true
            }
            try { Write-Json (Join-Path $script:DetailDir 'B2-VERDICT.json') $verdict } catch { }
            Add-Result 'B2-forced-refusal' 'verdict_recorded' 'PASS' 'B2-VERDICT.json written before the hold is released'
            Add-Result 'B2-forced-refusal' 'refusal_outcome' 'PASS' ('status=' + [string]$refusal.status + ' state=' + [string]$refusal.install_state + ' winerror=' + [int]$refusal.winerror + ' attempts=' + [int]$refusal.rename_attempts)
        } else {
            Add-Result 'B2-forced-refusal' 'refusal_outcome' 'FAIL' 'no exact correlated durable refusal within 300s'
        }
    } finally {
        # Release only after the verdict (or after a failed observation), always.
        try { [IO.File]::WriteAllText($release, 'release') } catch { }
        $releaseAt = (Get-Date).ToUniversalTime().ToString('o')
        $script:B2ReleaseAtUtc = $releaseAt
        $holdDeadline = (Get-Date).AddSeconds(60)
        while (-not $hold.proc.HasExited -and (Get-Date) -lt $holdDeadline) { Start-Sleep -Milliseconds 200; $hold.proc.Refresh() }
        $holdJson = Read-Json $holdResult
        Add-Result 'B2-forced-refusal' 'hold_released' $(if ($holdJson -and $holdJson.released) { 'PASS' } else { 'FAIL' }) ('status=' + [string]$holdJson.status + ' at=' + $releaseAt)
        $verifyOut = Join-Path $script:DetailDir 'b2-hold-verify.json'
        $verify = Invoke-PythonTool -Script (Join-Path $script:Tools 'hold_install.py') -Arguments @(
            '--install-root', ('"{0}"' -f $script:Install),
            '--work-dir', ('"{0}"' -f (Join-Path $script:DetailDir 'b2-hold-work')),
            '--ready-file', ('"{0}"' -f $ready),
            '--release-file', ('"{0}"' -f $release),
            '--result-file', ('"{0}"' -f $verifyOut),
            '--verify-only'
        ) -TimeoutSec 120
        Add-Result 'B2-forced-refusal' 'rename_path_open' $(if ($verify.exit -eq 0) { 'PASS' } else { 'FAIL' }) 'DELETE-access open succeeds after release'
    }

    if (-not $refusal) {
        try { Stop-Process -Id $launcherProc.Id -Force } catch { }
        Stop-ToolProcess -Probe $script:B2SetupWatch -StopFile $script:B2SetupStop
        Stop-ToolProcess -Probe $script:B2ClaimWatch -StopFile $script:B2ClaimStop
        Stop-ToolProcess -Probe $script:B2ClipperWatch -StopFile $script:B2ClipperStop
        return
    }

    $script:B2TimingOk = (-not $claimBeforeRelease) -and (-not $setupBeforeRelease)
    Add-Result 'B2-forced-refusal' 'release_before_setup' $(if ($script:B2TimingOk) { 'PASS' } else { 'BLOCKED' }) ('claim_before=' + $claimBeforeRelease + ' setup_before=' + $setupBeforeRelease)

    # Wait for the launcher to finish; it is the parent of the prior app.
    $exited = $launcherProc.WaitForExit(120000)
    if (-not $exited) { try { Stop-Process -Id $launcherProc.Id -Force } catch { } }
    Add-Result 'B2-forced-refusal' 'launcher_exit' $(if ($exited -and $launcherProc.ExitCode -ne 0) { 'PASS' } else { 'FAIL' }) ('exited=' + [bool]$exited + ' exit=' + [string]$launcherProc.ExitCode)

    # The launcher (not the harness) must have spawned the prior app exactly once.
    $prior = $null
    $priorDeadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $priorDeadline) {
        $candidates = @(Get-ClipperIdentity | Where-Object { $_.parent_process_id -eq $script:B2LauncherPid })
        if ($candidates.Count -ge 1) { $prior = $candidates[0]; break }
        Start-Sleep -Milliseconds 100
    }
    $script:B2PriorApp = $prior
    Add-Result 'B2-forced-refusal' 'prior_app_spawned_by_launcher' $(if ($prior) { 'PASS' } else { 'FAIL' }) $(if ($prior) { ('pid=' + $prior.pid + ' parent=' + $prior.parent_process_id + ' exe=' + $prior.executable_path) } else { 'no Clipper.exe child of the launcher' })
    $releaseEvidence = [ordered]@{
        schema = 1
        kind = 'first-rename-refusal-release'
        attempt_id = $attemptId
        launcher_pid = $script:B2LauncherPid
        launcher_started_utc = $script:B2LauncherStartUtc
        released_at_utc = $releaseAt
        claim_before_release = [bool]$claimBeforeRelease
        setup_before_release = [bool]$setupBeforeRelease
        timing_ok = [bool]$script:B2TimingOk
        prior_app = $prior
    }
    try { Write-Json (Join-Path $script:DetailDir 'B2-RELEASE.json') $releaseEvidence } catch { }
    Copy-ProductRecords -Tag 'b2'
    # Setup/claim/clipper watchers stay live for B3; B3 stops them after the final state.
}

function Stop-B3Watchers {
    if ($script:B2SetupWatch) { Stop-ToolProcess -Probe $script:B2SetupWatch -StopFile $script:B2SetupStop }
    if ($script:B2ClaimWatch) { Stop-ToolProcess -Probe $script:B2ClaimWatch -StopFile $script:B2ClaimStop }
    if ($script:B2ClipperWatch) { Stop-ToolProcess -Probe $script:B2ClipperWatch -StopFile $script:B2ClipperStop }
}

function Get-HelperTerminalLog {
    # Read only the bytes this attempt wrote. These are exact product refusal
    # lines: a known terminal helper state must stop the wait immediately and be
    # recorded verbatim, not converted into a pass or a longer blind retry.
    param([string]$UpdateLog, [int64]$Offset = 0)
    if (-not $UpdateLog -or -not (Test-Path -LiteralPath $UpdateLog)) { return $null }
    try {
        $bytes = [IO.File]::ReadAllBytes($UpdateLog)
        if ($Offset -gt 0 -and $Offset -le $bytes.Length) {
            $text = [Text.Encoding]::UTF8.GetString($bytes, [int]$Offset, [int]($bytes.Length - $Offset))
        } else {
            $text = [Text.Encoding]::UTF8.GetString($bytes)
        }
    } catch { return $null }
    $patterns = @(
        'refusing automatic Setup',
        'refusing to run Setup',
        'setup marker could not be written',
        'setup claim could not be written',
        'could not start Setup'
    )
    $hits = @()
    $lines = @($text -split "`r?`n")
    foreach ($line in $lines) {
        $trimmed = $line.Trim()
        if (-not $trimmed) { continue }
        foreach ($pattern in $patterns) {
            if ($trimmed.IndexOf($pattern, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                $hits += $trimmed
                break
            }
        }
    }
    if ($hits.Count -eq 0) { return $null }
    return [pscustomobject]@{
        lines = @($hits)
        tail = @($lines | Where-Object { $_.Trim() } | Select-Object -Last 40)
    }
}

function Write-B3TerminalEvidence {
    param([object]$Terminal, [double]$Elapsed, [string]$AttemptId)
    $status = if ($script:B2TimingOk) { 'FAIL' } else { 'BLOCKED' }
    Add-Result 'B3-signed-fallback' 'helper_terminal' $status ('elapsed=' + $Elapsed + 's lines=' + ($Terminal.lines -join ' || ')) -Data @{ lines = @($Terminal.lines); tail = @($Terminal.tail) }
    Write-Json (Join-Path $script:DetailDir 'b3-helper-terminal.json') ([ordered]@{
        schema = 1
        kind = 'b3-helper-terminal-refusal'
        observed_at = (Now-Utc)
        elapsed_seconds = $Elapsed
        attempt_id = $AttemptId
        update_log = $script:B2UpdateLog
        offset = [int64]$script:B2UpdateLogOffset
        lines = @($Terminal.lines)
        tail = @($Terminal.tail)
    })
}

function Get-EnvelopeEvidence {
    param([string]$Root, [string]$Expected)
    $items = @()
    try {
        $items = @(Get-ChildItem -LiteralPath $Root -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^(ClipperPayload-.*\.json|ClipperManifest-.*\.json|SHA256SUMS-.*\.txt(\.sig)?)$' } |
            ForEach-Object {
                [ordered]@{
                    name = $_.Name
                    bytes = [int64]$_.Length
                    sha256 = (Get-Sha256 $_.FullName)
                }
            })
    } catch { }
    return [ordered]@{
        root = $Root
        expected = $Expected
        expected_exists = [bool](Test-Path -LiteralPath $Expected)
        staged_dir = [bool](Test-Path -LiteralPath (Join-Path $Root 'staged'))
        matching_files = @($items)
    }
}

function Phase-B3 {
    $null = Resolve-InstallPaths
    if (-not $script:B2LauncherPid -or -not $script:B2Refusal) {
        Add-Result 'B3-signed-fallback' 'precondition' 'BLOCKED' 'B2 did not complete the relaunch/refusal sequence'
        return
    }
    $attemptId = [string]$script:B2Refusal.attempt_id
    $consentPath = Join-Path $script:Txn ('fallback\attempt-' + $attemptId + '.json')
    Add-Result 'B3-signed-fallback' 'release_gate' $(if ($script:B2TimingOk) { 'PASS' } else { 'BLOCKED' }) 'the hold must be released before the automatic fallback reaches Setup'

    # B3 preflight: prove the exact helper environment and the actual staged
    # envelope identity before waiting. This runs in the product-inherited
    # (scoped) environment and aborts early if Get-FileHash or the envelope is
    # not usable; it never converts a failure into a pass.
    $actualEnvelope = Join-Path $script:Txn ([string]$script:Pins.stage_b.envelope.name)
    $assetEnvelope = Join-Path $script:AssetDir ([string]$script:Pins.stage_b.envelope.name)
    # The prior app can be a few hundred milliseconds behind the launcher. Wait
    # only for the actual staged envelope, and stop immediately on a terminal
    # helper refusal instead of turning a missing path into a long wait.
    $envelopeWaitStarted = Get-Date
    $envelopeTerminal = $null
    $envelopeDeadline = (Get-Date).AddSeconds(30)
    while (-not (Test-Path -LiteralPath $actualEnvelope) -and (Get-Date) -lt $envelopeDeadline) {
        $envelopeTerminal = Get-HelperTerminalLog -UpdateLog $script:B2UpdateLog -Offset $script:B2UpdateLogOffset
        if ($envelopeTerminal) { break }
        Start-Sleep -Milliseconds 250
    }
    if ($envelopeTerminal) {
        $envelopeElapsed = [math]::Round(((Get-Date) - $envelopeWaitStarted).TotalSeconds, 1)
        Write-B3TerminalEvidence -Terminal $envelopeTerminal -Elapsed $envelopeElapsed -AttemptId $attemptId
        Stop-B3Watchers
        return
    }
    $b3Preflight = Invoke-Ps51Preflight -Label 'b3-actual-envelope' -OutFile (Join-Path $script:DetailDir 'b3-powershell-preflight.json') -Paths @($actualEnvelope, $assetEnvelope) -ProductEnvironment
    if (-not $b3Preflight.report -or -not $b3Preflight.report.ok) {
        $envEvidence = Get-EnvelopeEvidence -Root $script:Txn -Expected $actualEnvelope
        Write-Json (Join-Path $script:DetailDir 'b3-envelope-evidence.json') $envEvidence
        Add-Result 'B3-signed-fallback' 'powershell_env' 'FAIL' ('exit=' + [string]$b3Preflight.exit + ' ' + [string]$b3Preflight.stderr)
        Stop-B3Watchers
        return
    }
    $b3IdentityProbe = if ($b3Preflight.report.original.ok) { $b3Preflight.report.original } else { $b3Preflight.report.clean.probe }
    Add-Result 'B3-signed-fallback' 'powershell_env' 'PASS' (
        'exe=' + [string]($b3IdentityProbe.info.process_path) +
        ' edition=' + [string]($b3IdentityProbe.info.ps_edition) +
        ' version=' + [string]($b3IdentityProbe.info.ps_version) +
        ' module=' + [string]($b3IdentityProbe.info.module_path) +
        ' Get-FileHash=' + [string]($b3IdentityProbe.info.command_type) + '/' + [string]($b3IdentityProbe.info.command_module)
    )
    $actualIdentity = $null
    foreach ($prop in @($b3Preflight.report.hash_identity.PSObject.Properties)) {
        if ([string]::Equals([string]$prop.Name, $actualEnvelope, [StringComparison]::OrdinalIgnoreCase)) {
            $actualIdentity = $prop.Value
            break
        }
    }
    if (-not $actualIdentity -or -not $actualIdentity.exists -or -not $actualIdentity.ok) {
        $envEvidence = Get-EnvelopeEvidence -Root $script:Txn -Expected $actualEnvelope
        Write-Json (Join-Path $script:DetailDir 'b3-envelope-evidence.json') $envEvidence
        $foundNames = @($envEvidence.matching_files | ForEach-Object { [string]$_.name })
        Add-Result 'B3-signed-fallback' 'envelope_identity' 'FAIL' (
            'path=' + $actualEnvelope +
            ' exists=' + [bool]($actualIdentity -and $actualIdentity.exists) +
            ' sha256=' + [string]$actualIdentity.sha256 +
            ' expected=' + [string]$script:Pins.stage_b.envelope.sha256 +
            ' staged_dir=' + [bool]$envEvidence.staged_dir +
            ' found=' + ($foundNames -join ',')
        )
        Stop-B3Watchers
        return
    }
    Add-Result 'B3-signed-fallback' 'envelope_identity' 'PASS' (
        'path=' + $actualEnvelope +
        ' exists=' + [bool]$actualIdentity.exists +
        ' sha256=' + [string]$actualIdentity.sha256 +
        ' expected=' + [string]$script:Pins.stage_b.envelope.sha256
    )

    # Wait for the automatic fallback to install 0.9.13; the harness never starts Clipper.
    # A known terminal helper refusal stops the wait immediately and is recorded
    # verbatim. A failed release-before-Setup gate gets a short window only, so it
    # stays BLOCKED instead of burning the stage watchdog.
    $waitSeconds = if ($script:B2TimingOk) { 1500 } else { 180 }
    $b3WaitStarted = Get-Date
    $installed = $false
    $helperTerminal = $null
    $deadline = (Get-Date).AddSeconds($waitSeconds)
    while ((Get-Date) -lt $deadline) {
        if ((Get-BuildInfoVersion $script:Install) -eq [string]$script:Pins.stage_b.version) {
            $installed = $true
            break
        }
        $helperTerminal = Get-HelperTerminalLog -UpdateLog $script:B2UpdateLog -Offset $script:B2UpdateLogOffset
        if ($helperTerminal) {
            # Give the parent's exact follow-up line time to land, then re-read.
            Start-Sleep -Milliseconds 800
            $helperTerminal = Get-HelperTerminalLog -UpdateLog $script:B2UpdateLog -Offset $script:B2UpdateLogOffset
            break
        }
        Start-Sleep -Milliseconds 250
    }
    $terminalElapsed = [math]::Round(((Get-Date) - $b3WaitStarted).TotalSeconds, 1)
    if ($helperTerminal) {
        Write-B3TerminalEvidence -Terminal $helperTerminal -Elapsed $terminalElapsed -AttemptId $attemptId
    } elseif ($installed) {
        Add-Result 'B3-signed-fallback' 'helper_terminal' 'PASS' ('no known terminal refusal; elapsed=' + $terminalElapsed + 's')
    } else {
        Add-Result 'B3-signed-fallback' 'helper_terminal' 'INFO' ('no known terminal refusal within ' + $waitSeconds + 's')
    }

    $expectedKey = ([string]$script:Pins.stage_b.version + ':v' + [string]$script:Pins.stage_b.version)
    $fallbackResult = $null
    if (-not $helperTerminal -and $installed) {
        $fallbackResult = Wait-ForCondition -TimeoutSeconds 180 -Probe {
            $r = Read-Json (Join-Path $env:LOCALAPPDATA 'Clipper\update-result.json')
            if ($r -and ([string]$r.outcome -eq 'installed') -and ([string]$r.key -eq $expectedKey)) { return $r }
            return $null
        }
    }
    $automaticApplied = [bool]($installed) -and [bool]$fallbackResult

    # Setup is finished (or timed out); stop its watcher and read the durable evidence.
    Stop-ToolProcess -Probe $script:B2SetupWatch -StopFile $script:B2SetupStop
    $setupJson = Read-Json (Join-Path $script:DetailDir 'b2-setup-process.json')
    $setupCreation = $null
    if ($setupJson -and @($setupJson.distinct).Count -ge 1) {
        $setupCreation = [string](@($setupJson.distinct)[0].creation_utc)
    }

    # Wait for the final app the signed Setup helper starts; the harness never starts it.
    $finalApp = $null
    if (-not $helperTerminal -and $installed) {
        $finalDeadline = (Get-Date).AddSeconds(120)
        while ((Get-Date) -lt $finalDeadline) {
            $ids = @(Get-ClipperIdentity)
            $candidate = @($ids | Where-Object {
                $_.pid -ne [int]$script:B2PriorApp.pid -and
                ($null -eq $setupCreation -or [string]::IsNullOrWhiteSpace($setupCreation) -or [string]$_.creation_utc -gt $setupCreation)
            })
            if ($candidate.Count -ge 1) { $finalApp = $candidate[0]; break }
            Start-Sleep -Milliseconds 200
        }
    }

    Stop-ToolProcess -Probe $script:B2ClaimWatch -StopFile $script:B2ClaimStop
    Stop-ToolProcess -Probe $script:B2ClipperWatch -StopFile $script:B2ClipperStop
    $clipJson = Read-Json (Join-Path $script:DetailDir 'b2-clipper-process.json')
    $claim = Read-Json $script:B2ClaimOut

    if ($automaticApplied) {
        Add-Result 'B3-signed-fallback' 'automatic_path' 'PASS' 'prior app consumed the refusal and applied 0.9.13'
        Add-Result 'B3-signed-fallback' 'fallback_result' 'PASS' ('outcome=' + [string]$fallbackResult.outcome + ' key=' + [string]$fallbackResult.key + ' attempt=' + [string]$fallbackResult.attempt)
    } else {
        $automaticStatus = if ($script:B2TimingOk) { 'FAIL' } else { 'BLOCKED' }
        $automaticDetail = '0.9.13 not installed by the automatic app path; consent_pending=' + (Test-Path -LiteralPath $consentPath)
        if ($helperTerminal) { $automaticDetail += '; helper_terminal=' + ($helperTerminal.lines -join ' | ') }
        Add-Result 'B3-signed-fallback' 'automatic_path' $automaticStatus $automaticDetail
    }
    Add-Result 'B3-signed-fallback' 'consent_consumed' $(if (-not (Test-Path -LiteralPath $consentPath) -and (Test-Path -LiteralPath ($consentPath + '.used'))) { 'PASS' } else { 'FAIL' }) ''
    # Release-before-Setup is proven from the independent watcher timestamps,
    # not only from the instant the refusal was detected.
    $releaseEpoch = $null
    if ($script:B2ReleaseAtUtc) {
        try { $releaseEpoch = ([DateTimeOffset]::Parse($script:B2ReleaseAtUtc)).ToUnixTimeMilliseconds() / 1000.0 } catch { }
    }
    $claimEpoch = $null
    if ($claim -and $claim.ok) { $claimEpoch = [double]$claim.claim.time }
    $setupEpoch = $null
    if ($setupJson -and @($setupJson.distinct).Count -ge 1) {
        try { $setupEpoch = ([DateTimeOffset]::Parse([string](@($setupJson.distinct)[0].first_seen))).ToUnixTimeMilliseconds() / 1000.0 } catch { }
    }
    $claimAfter = ($null -ne $releaseEpoch) -and ($null -ne $claimEpoch) -and ($claimEpoch -gt $releaseEpoch)
    $setupAfter = ($null -ne $releaseEpoch) -and ($null -ne $setupEpoch) -and ($setupEpoch -gt $releaseEpoch)
    Add-Result 'B3-signed-fallback' 'release_before_setup' $(if ($script:B2TimingOk -and $claimAfter -and $setupAfter) { 'PASS' } else { 'BLOCKED' }) ('gate=' + [bool]$script:B2TimingOk + ' claim_after=' + [bool]$claimAfter + ' setup_after=' + [bool]$setupAfter)

    if ($setupJson) {
        Add-Result 'B3-signed-fallback' 'one_setup' $(if ([int]$setupJson.distinct_count -eq 1 -and [int]$setupJson.max_concurrent -eq 1) { 'PASS' } else { 'FAIL' }) ('distinct=' + $setupJson.distinct_count + ' max=' + $setupJson.max_concurrent)
        $claimId = ''
        if ($claim -and $claim.ok) { $claimId = [string]$claim.claim.claim_id }
        if ($claimId -match '^[0-9a-fA-F]{32}$') {
            $setupClaimArgs = @($setupJson.distinct | Where-Object { $_.command_line -match ('/CLIPPERCLAIM=' + [regex]::Escape($claimId)) }).Count
        } else {
            $setupClaimArgs = 0
        }
        Add-Result 'B3-signed-fallback' 'setup_command_line' $(if ($setupClaimArgs -eq 1) { 'PASS' } else { 'FAIL' }) ('claim_args=' + $setupClaimArgs + ' claim_id=' + $claimId)
    } else {
        Add-Result 'B3-signed-fallback' 'one_setup' 'FAIL' 'process watch missing'
    }
    if ($claim -and $claim.ok) {
        $okClaim = (-not [bool]$claim.claim.bom) -and ([string]$claim.claim.scheme -eq 'clipper-setup-claim/1') -and ([string]$claim.claim.claim_id -match '^[0-9a-f]{32}$')
        Add-Result 'B3-signed-fallback' 'setup_claim' $(if ($okClaim) { 'PASS' } else { 'FAIL' }) ('bom=' + [string]$claim.claim.bom + ' id=' + [string]$claim.claim.claim_id)
        $claimSigned = ([string]$claim.claim.target_version -eq [string]$script:Pins.stage_b.version) -and
            ([string]$claim.claim.installer_sha256 -eq [string]$script:Pins.stage_b.installer.sha256) -and
            ([string]$claim.claim.envelope_sha256 -eq [string]$script:Pins.stage_b.envelope.sha256)
        Add-Result 'B3-signed-fallback' 'setup_claim_signed_set' $(if ($claimSigned) { 'PASS' } else { 'FAIL' }) ('target=' + [string]$claim.claim.target_version + ' installer=' + [string]$claim.claim.installer_sha256 + ' envelope=' + [string]$claim.claim.envelope_sha256)
    } else {
        Add-Result 'B3-signed-fallback' 'setup_claim' 'BLOCKED' 'claim was not observed before Setup removed it'
    }

    $priorFromWatch = @()
    $finalFromWatch = @()
    if ($clipJson) {
        $priorFromWatch = @($clipJson.distinct | Where-Object { [int]$_.parent_process_id -eq [int]$script:B2LauncherPid })
        $finalFromWatch = @($clipJson.distinct | Where-Object {
            [int]$_.pid -ne [int]$script:B2PriorApp.pid -and
            ($null -eq $setupCreation -or [string]::IsNullOrWhiteSpace($setupCreation) -or [string]$_.creation_utc -gt $setupCreation)
        })
    }
    Add-Result 'B3-signed-fallback' 'prior_app_once' $(if ($priorFromWatch.Count -eq 1 -and $script:B2PriorApp) { 'PASS' } else { 'FAIL' }) ('watch=' + $priorFromWatch.Count + ' launcher=' + [string]$script:B2LauncherPid)
    $finalVersionOk = ((Get-BuildInfoVersion $script:Install) -eq [string]$script:Pins.stage_b.version)
    Add-Result 'B3-signed-fallback' 'final_app_once' $(if ($finalApp -and $finalFromWatch.Count -le 1 -and $finalVersionOk) { 'PASS' } else { 'FAIL' }) $(if ($finalApp) { ('pid=' + $finalApp.pid + ' exe=' + $finalApp.executable_path + ' version=' + (Get-BuildInfoVersion $script:Install)) } else { 'final app not observed' })

    $accessAfter = Get-AccessSummary -Path $script:AccessB
    $installerName = [string]$script:Pins.stage_b.installer.name
    $payloadName = [string]$script:Pins.stage_b.payload.name
    $dInstaller = 0
    $dPayload = 0
    if ($accessAfter.by_asset.Contains($installerName)) { $dInstaller = [int]$accessAfter.by_asset[$installerName].gets }
    if ($script:B3AccessBefore.by_asset.Contains($installerName)) { $dInstaller -= [int]$script:B3AccessBefore.by_asset[$installerName].gets }
    if ($accessAfter.by_asset.Contains($payloadName)) { $dPayload = [int]$accessAfter.by_asset[$payloadName].gets }
    if ($script:B3AccessBefore.by_asset.Contains($payloadName)) { $dPayload -= [int]$script:B3AccessBefore.by_asset[$payloadName].gets }
    Add-Result 'B3-signed-fallback' 'installer_gets' $(if ($dInstaller -eq [int]$script:Pins.quotas.fallback_installer_gets) { 'PASS' } else { 'FAIL' }) ([string]$dInstaller)
    Add-Result 'B3-signed-fallback' 'payload_gets' $(if ($dPayload -eq 0) { 'PASS' } else { 'FAIL' }) ([string]$dPayload)

    $ver = Test-InstallVersion -InstallDir $script:Install -Version ([string]$script:Pins.stage_b.version) -Expected $script:Expected
    Add-Result 'B3-signed-fallback' 'version' $(if ($ver.ok) { 'PASS' } else { 'FAIL' }) ($ver.problems -join ' | ')
    $manifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Pins.stage_b.manifest.name))
    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $manifest -AllowExtra $true
    Add-Result 'B3-signed-fallback' 'tree' $(if ($tree.ok) { 'PASS' } else { 'FAIL' }) ('checked=' + $tree.checked + ' missing=' + $tree.missing.Count + ' corrupt=' + $tree.corrupt.Count)
    $sent = Test-Sentinels -Map $script:Sentinels
    Add-Result 'B3-signed-fallback' 'sentinels' $(if ($sent.ok) { 'PASS' } else { 'FAIL' }) ('missing=' + $sent.missing.Count + ' changed=' + $sent.changed.Count)
    $state = Test-NoBackupOrJournal
    Add-Result 'B3-signed-fallback' 'journal_backup' $(if ($state.backups -eq 0 -and -not $state.journal_present) { 'PASS' } else { 'FAIL' }) ('backups=' + $state.backups + ' journal=' + $state.journal_state)
    Add-Result 'B3-signed-fallback' 'records_cleared' $(if (-not (Test-Path -LiteralPath (Join-Path $script:Txn 'setup-interlock.json')) -and -not (Test-Path -LiteralPath (Join-Path $script:Txn 'setup-claim.txt'))) { 'PASS' } else { 'FAIL' }) ''
    Copy-ProductRecords -Tag 'b3'
    Stop-ClipperAll
}

function Phase-B4 {
    Add-Result 'B4-crash-safety' 'crash_safety' 'INFO' 'optional crash-safety not attempted in this pass; non-gating'
}
