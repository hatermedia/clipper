# bridge.ps1 - Stage A: exact public 0.9.11 -> signed 0.9.12 full-only bridge.
# All functions assume the run-hosted.ps1 script state and a live loopback fixture.

function Phase-A0 {
    $pins = $script:Pins
    $ok = ($script:AssetsReport.ok -eq $true)
    Add-Result 'A0-assets-provenance' 'asset_gate' $(if ($ok) { 'PASS' } else { 'FAIL' }) 'verify-assets.ps1'
    Add-Result 'A0-assets-provenance' 'baseline' 'INFO' ([string]$pins.baseline.version + ' ' + [string]$pins.baseline.installer.sha256)
    Add-Result 'A0-assets-provenance' 'bridge_shape' 'PASS' ('full-only; protocol=' + [string]$pins.stage_a.setup_interlock_protocol)
    Add-Result 'A0-assets-provenance' 'provenance_a' 'INFO' ('run=' + [string]$pins.expected.stage_a.build_run_id + ' commit=' + [string]$pins.expected.stage_a.product_commit)
    Add-Result 'A0-assets-provenance' 'provenance_b' 'INFO' ('run=' + [string]$pins.expected.stage_b.build_run_id + ' commit=' + [string]$pins.expected.stage_b.product_commit)
    if ($script:FetchEvidence -and (Test-Path -LiteralPath $script:FetchEvidence)) {
        $fetch = Read-Json $script:FetchEvidence
        if ($fetch) {
            $fetchOk = ([bool]$fetch.ok) -and
                ([string]$fetch.repository -eq [string]$pins.expected.repository) -and
                ([string]$fetch.ref -eq [string]$pins.expected.ref)
            Add-Result 'A0-assets-provenance' 'fetch_handoff' $(if ($fetchOk) { 'PASS' } else { 'FAIL' }) ('ok=' + [bool]$fetch.ok + ' repo=' + [string]$fetch.repository + ' ref=' + [string]$fetch.ref)
            foreach ($stageName in @('stage_a', 'stage_b')) {
                $stageDraft = $fetch.drafts.$stageName
                $pinDraft = $pins.draft.$stageName
                $draftOk = $stageDraft -and
                    ([string]$stageDraft.tag -eq [string]$pinDraft.tag) -and
                    ([string]$stageDraft.target_commitish -eq [string]$pinDraft.target_commitish)
                Add-Result 'A0-assets-provenance' ('fetch_draft_' + $stageName) $(if ($draftOk) { 'PASS' } else { 'FAIL' }) ('tag=' + [string]$stageDraft.tag + ' target=' + [string]$stageDraft.target_commitish)
            }
            $fetchedNames = @($fetch.fetched_assets | ForEach-Object { [string]$_.name })
            $expectedNames = @(
                [string]$pins.baseline.installer.name,
                [string]$pins.baseline.manifest.name,
                [string]$pins.baseline.checksums.name,
                [string]$pins.baseline.signature.name,
                [string]$pins.stage_a.installer.name,
                [string]$pins.stage_a.manifest.name,
                [string]$pins.stage_a.checksums.name,
                [string]$pins.stage_a.signature.name,
                [string]$pins.stage_b.installer.name,
                [string]$pins.stage_b.manifest.name,
                [string]$pins.stage_b.base_manifest.name,
                [string]$pins.stage_b.payload.name,
                [string]$pins.stage_b.envelope.name,
                [string]$pins.stage_b.checksums.name,
                [string]$pins.stage_b.signature.name
            ) | Select-Object -Unique
            $missing = @($expectedNames | Where-Object { $fetchedNames -notcontains $_ })
            Add-Result 'A0-assets-provenance' 'fetch_asset_set' $(if ($missing.Count -eq 0) { 'PASS' } else { 'FAIL' }) ('expected=' + $expectedNames.Count + ' missing=' + ($missing -join ','))
        } else {
            Add-Result 'A0-assets-provenance' 'fetch_handoff' 'FAIL' 'fetch handoff unreadable'
        }
    } else {
        Add-Result 'A0-assets-provenance' 'fetch_handoff' 'FAIL' 'fetch handoff was not provided to the acceptance job'
    }
}

function Phase-A1 {
    $baseline = Test-CleanProfile
    if (-not $baseline.ok) {
        Add-Result 'A1-baseline-install' 'clean_host' 'FAIL' ($baseline.failures -join ' | ')
        return
    }
    Add-Result 'A1-baseline-install' 'clean_host' 'PASS' 'no key/path/process'
    try {
        $run = Invoke-BaselineInstall -Installer ([string]$script:Pins.baseline.installer.name) -Version ([string]$script:Pins.baseline.version)
    } catch {
        Add-Result 'A1-baseline-install' 'silent_install' 'FAIL' $_.Exception.Message
        return
    }
    if ($run.exit -ne 0) { Add-Result 'A1-baseline-install' 'silent_install' 'FAIL' ('exit=' + $run.exit); return }
    Add-Result 'A1-baseline-install' 'silent_install' 'PASS' ('install=' + $script:Install)
    $ver = Test-InstallVersion -InstallDir $script:Install -Version ([string]$script:Pins.baseline.version) -Expected $script:Expected
    Add-Result 'A1-baseline-install' 'version' $(if ($ver.ok) { 'PASS' } else { 'FAIL' }) ($ver.problems -join ' | ')
    $manifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Pins.baseline.manifest.name))
    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $manifest -AllowExtra $true
    Add-Result 'A1-baseline-install' 'tree' $(if ($tree.ok) { 'PASS' } else { 'FAIL' }) ('checked=' + $tree.checked + ' missing=' + $tree.missing.Count + ' corrupt=' + $tree.corrupt.Count + ' seconds=' + $tree.seconds)
    $trio = @()
    foreach ($name in @($script:Expected.install.launcher_trio)) {
        $trio += [bool](Test-Path -LiteralPath (Join-Path $script:StableDir $name))
    }
    Add-Result 'A1-baseline-install' 'launcher_trio' $(if (-not ($trio -contains $false)) { 'PASS' } else { 'FAIL' }) ('stable=' + $script:StableDir)
    $script:Sentinels = Initialize-Sentinels -Tag 'baseline'
    Add-Result 'A1-baseline-install' 'sentinels_seeded' 'PASS' ('files=' + (@($script:Expected.sentinel_files).Count) + ' bulk=' + [string]$script:Expected.sentinel_bulk_count)
}

function Phase-A2 {
    $setup = [string]$script:Pins.stage_a.installer.name
    $script:SetupStop = Join-Path $script:DetailDir 'stage-a-setup.stop'
    $script:ClipperStop = Join-Path $script:DetailDir 'stage-a-clipper.stop'
    $script:WindowStop = Join-Path $script:DetailDir 'stage-a-window.stop'
    $script:SetupWatch = Start-ProbeProcess -Script (Join-Path $script:Tools 'process_watch.ps1') -Tag 'stage-a-setup-process' -Arguments @(
        '-OutFile', ('"{0}"' -f (Join-Path $script:DetailDir 'stage-a-setup-process.json')),
        '-NamePattern', '^ClipperSetup',
        '-DurationSeconds', '1200',
        '-StopFile', ('"{0}"' -f $script:SetupStop)
    )
    $script:ClipperWatch = Start-ProbeProcess -Script (Join-Path $script:Tools 'process_watch.ps1') -Tag 'stage-a-clipper-process' -Arguments @(
        '-OutFile', ('"{0}"' -f (Join-Path $script:DetailDir 'stage-a-clipper-process.json')),
        '-NamePattern', '^Clipper\.exe$',
        '-DurationSeconds', '1200',
        '-StopFile', ('"{0}"' -f $script:ClipperStop)
    )
    $script:SetupWindow = Start-ProbeProcess -Script (Join-Path $script:Tools 'setup_window_probe.ps1') -Tag 'stage-a-setup-window' -Arguments @(
        '-OutputDir', ('"{0}"' -f (Join-Path $script:DetailDir 'setup-window')),
        '-DurationSeconds', '1200',
        '-StopFile', ('"{0}"' -f $script:WindowStop)
    )
    $before = Get-AccessSummary -Path $script:AccessA
    $run = Invoke-LaneDriver -Mode 'bridge-offer' -Extra @('--evidence', ('"{0}"' -f (Join-Path $script:DetailDir 'helper'))) -TimeoutSec 1800
    $script:BridgeOffer = $run
    if ($run.exit -ne 0 -or $null -eq $run.json) {
        Add-Result 'A2-offer-download' 'driver' 'FAIL' ('exit=' + $run.exit + ' ' + [string]$run.stderr)
        return
    }
    $j = $run.json
    $baselineManifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Pins.baseline.manifest.name))
    $mod = Test-PackagedModuleIdentity -Identity $j.module_identity -Manifest $baselineManifest -InstallRoot $script:Install
    Add-Result 'A2-offer-download' 'packaged_module_identity' $(if ($mod.ok) { 'PASS' } else { 'FAIL' }) ($(if ($mod.ok) { 'imported update.py and compact_offer.py match the signed 0.9.11 manifest' } else { $mod.problems -join ' | ' }))
    $contract = $j.contract
    $ok = ($contract.actual.has_installer -eq $contract.expected.has_installer) -and
        ($contract.actual.has_compact_payload -eq $contract.expected.has_compact_payload) -and
        ($contract.actual.compact_reason -eq $contract.expected.compact_reason) -and
        ($contract.actual.bytes -eq $contract.expected.bytes) -and
        ($contract.actual.sha256 -eq $contract.expected.sha256)
    Add-Result 'A2-offer-download' 'eligibility' $(if ($ok) { 'PASS' } else { 'FAIL' }) ('installer=' + $contract.actual.has_installer + ' compact=' + $contract.actual.has_compact_payload + ' reason=' + $contract.actual.compact_reason)
    Add-Result 'A2-offer-download' 'installer_bytes' $(if ($contract.actual.bytes -eq $contract.expected.bytes) { 'PASS' } else { 'FAIL' }) ([string]$contract.actual.bytes)
    Add-Result 'A2-offer-download' 'installer_sha256' $(if ($contract.actual.sha256 -eq $contract.expected.sha256) { 'PASS' } else { 'FAIL' }) ([string]$contract.actual.sha256)
    $after = Get-AccessSummary -Path $script:AccessA
    $installerGets = 0
    $payloadGets = 0
    foreach ($name in $after.by_asset.Keys) {
        if ($name -eq $setup) { $installerGets = [int]$after.by_asset[$name].gets }
        if ($name -match '^ClipperPayload-.*\.zip$') { $payloadGets += [int]$after.by_asset[$name].gets }
    }
    $deltaInstaller = $installerGets
    $deltaPayload = $payloadGets
    Add-Result 'A2-offer-download' 'installer_gets' $(if ($deltaInstaller -eq [int]$script:Pins.quotas.bridge_installer_gets) { 'PASS' } else { 'FAIL' }) ([string]$deltaInstaller)
    Add-Result 'A2-offer-download' 'payload_gets' $(if ($deltaPayload -eq [int]$script:Pins.quotas.bridge_payload_gets) { 'PASS' } else { 'FAIL' }) ([string]$deltaPayload)
    Add-Result 'A2-offer-download' 'staged_installer' 'INFO' ([string]$j.download.installer_path)
    $script:AccessA = $script:AccessA
}

function Phase-A3 {
    $run = $script:BridgeOffer
    if (-not $run -or $run.exit -ne 0 -or $null -eq $run.json) {
        Add-Result 'A3-helper-setup' 'helper' 'FAIL' 'bridge-offer did not produce a helper'
        return
    }
    $helper = $run.json.helper
    if (-not $helper -or -not $helper.text) {
        Add-Result 'A3-helper-setup' 'helper_captured' 'FAIL' 'helper script was not captured'
        return
    }
    $text = [string]$helper.text
    $bom = [bool]$helper.bom_utf8
    $crlf = [bool]$helper.crlf
    $hasStart = ($text -match 'helper start')
    $progress = ($text -match '/CLIPPERPROGRESS')
    $claim = ($text -match '/CLIPPERCLAIM')
    $startProcessCount = ([regex]::Matches($text, 'Start-Process\s+-FilePath\s+\$installer')).Count
    Add-Result 'A3-helper-setup' 'helper_captured' 'PASS' ('bytes=' + $helper.bytes + ' sha256=' + $helper.sha256)
    Add-Result 'A3-helper-setup' 'helper_encoding' $(if ($bom -and $crlf) { 'PASS' } else { 'FAIL' }) ('bom=' + $bom + ' crlf=' + $crlf)
    Add-Result 'A3-helper-setup' 'helper_start' $(if ($hasStart) { 'PASS' } else { 'FAIL' }) ''
    Add-Result 'A3-helper-setup' 'progress_arg' $(if ($progress) { 'PASS' } else { 'FAIL' }) '/CLIPPERPROGRESS'
    Add-Result 'A3-helper-setup' 'no_claim_arg' $(if (-not $claim) { 'PASS' } else { 'FAIL' }) 'full-only bridge must not use /CLIPPERCLAIM'
    Add-Result 'A3-helper-setup' 'one_start_process' $(if ($startProcessCount -eq 1) { 'PASS' } else { 'FAIL' }) ([string]$startProcessCount)
    Add-Result 'A3-helper-setup' 'no_claim_file' $(if (-not (Test-Path -LiteralPath (Join-Path $script:Txn 'setup-claim.txt'))) { 'PASS' } else { 'FAIL' }) ''

    # The bridge install is silent-ish but attended: wait for Setup to finish.
    $done = Wait-ForCondition -TimeoutSeconds 1200 -Probe {
        $build = Get-BuildInfoVersion $script:Install
        return ($build -eq [string]$script:Pins.stage_a.version)
    }
    if (-not $done) { Add-Result 'A3-helper-setup' 'setup_finished' 'FAIL' '0.9.12 did not appear within 20 min' }
    else { Add-Result 'A3-helper-setup' 'setup_finished' 'PASS' 'BUILD_INFO=0.9.12' }
    # BUILD_INFO flips before Setup has finished copying/cleaning the tree.
    $setupGone = Wait-ForCondition -TimeoutSeconds 300 -Probe {
        $procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^ClipperSetup' })
        return ($procs.Count -eq 0)
    }
    Add-Result 'A3-helper-setup' 'setup_exited' $(if ($setupGone) { 'PASS' } else { 'FAIL' }) 'no ClipperSetup process remains'
    Start-Sleep -Seconds 2
    try { [IO.File]::WriteAllText($script:SetupStop, 'stop') } catch { }
    try { [IO.File]::WriteAllText($script:WindowStop, 'stop') } catch { }
    foreach ($probe in @($script:SetupWatch, $script:SetupWindow)) {
        if (-not $probe) { continue }
        $deadline = (Get-Date).AddSeconds(30)
        while (-not $probe.proc.HasExited -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 200; $probe.proc.Refresh() }
        if (-not $probe.proc.HasExited) { try { Stop-Process -Id $probe.proc.Id -Force } catch { } }
    }
    Start-Sleep -Seconds 1
    $procWatch = Read-Json (Join-Path $script:DetailDir 'stage-a-setup-process.json')
    if ($procWatch) {
        $distinct = @($procWatch.distinct)
        $claims = @($distinct | Where-Object { $_.command_line -match '/CLIPPERCLAIM' })
        $progressOk = @($distinct | Where-Object { $_.command_line -match '/CLIPPERPROGRESS' }).Count
        Add-Result 'A3-helper-setup' 'setup_processes' $(if ($distinct.Count -eq 1 -and [int]$procWatch.max_concurrent -eq 1) { 'PASS' } else { 'FAIL' }) ('distinct=' + $distinct.Count + ' max=' + $procWatch.max_concurrent)
        Add-Result 'A3-helper-setup' 'setup_command_line' $(if ($claims.Count -eq 0 -and $progressOk -eq $distinct.Count) { 'PASS' } else { 'FAIL' }) ('progress=' + $progressOk + ' claim=' + $claims.Count)
    } else {
        Add-Result 'A3-helper-setup' 'setup_processes' 'FAIL' 'process watch produced no result'
    }
}

function Phase-A4 {
    $null = Resolve-InstallPaths
    $manifest = Get-ManifestFile (Join-Path $script:AssetDir ([string]$script:Pins.stage_a.manifest.name))
    $ver = Test-InstallVersion -InstallDir $script:Install -Version ([string]$script:Pins.stage_a.version) -Expected $script:Expected
    Add-Result 'A4-result-tree-records' 'version' $(if ($ver.ok) { 'PASS' } else { 'FAIL' }) ($ver.problems -join ' | ')
    $tree = Test-TreeAgainstManifest -Root $script:Install -Manifest $manifest -AllowExtra $true
    Add-Result 'A4-result-tree-records' 'tree' $(if ($tree.ok) { 'PASS' } else { 'FAIL' }) ('checked=' + $tree.checked + ' missing=' + $tree.missing.Count + ' corrupt=' + $tree.corrupt.Count + ' bytes=' + $tree.bytes)
    $sent = Test-Sentinels -Map $script:Sentinels
    Add-Result 'A4-result-tree-records' 'sentinels' $(if ($sent.ok) { 'PASS' } else { 'FAIL' }) ('missing=' + $sent.missing.Count + ' changed=' + $sent.changed.Count + ' bulk=' + $sent.bulk_count)
    $result = Read-Json (Join-Path $env:LOCALAPPDATA 'Clipper\update-result.json')
    if ($result) {
        $expectedKey = ([string]$script:Pins.stage_a.version + ':v' + [string]$script:Pins.stage_a.version)
        $ok = ([string]$result.outcome -eq 'installed') -and ([string]$result.key -eq $expectedKey) -and ([int]$result.attempt -eq 1) -and (-not [string]::IsNullOrWhiteSpace([string]$result.written))
        Add-Result 'A4-result-tree-records' 'update_result' $(if ($ok) { 'PASS' } else { 'FAIL' }) ('outcome=' + [string]$result.outcome + ' key=' + [string]$result.key + ' attempt=' + [string]$result.attempt)
    } else {
        Add-Result 'A4-result-tree-records' 'update_result' 'FAIL' 'update-result.json missing'
    }
    $log = Join-Path $env:LOCALAPPDATA 'Clipper\update.log'
    $logText = ''
    if (Test-Path -LiteralPath $log) { $logText = (Get-Content -LiteralPath $log -Raw) }
    $logOk = ($logText -match 'install requested') -and ($logText -match 'helper start') -and ($logText -match 'installer finished')
    Add-Result 'A4-result-tree-records' 'update_log' $(if ($logOk) { 'PASS' } else { 'FAIL' }) 'install requested / helper start / installer finished'
    $state = Test-NoBackupOrJournal
    Add-Result 'A4-result-tree-records' 'journal_backup' $(if ($state.backups -eq 0 -and -not $state.journal_present) { 'PASS' } else { 'FAIL' }) ('backups=' + $state.backups + ' journal=' + $state.journal_state)
    $lock = Join-Path $script:Txn 'transaction.lock'
    $lockFree = $true
    try {
        if (Test-Path -LiteralPath $lock) {
            $fs = [IO.File]::Open($lock, 'Open', 'ReadWrite', 'None')
            $fs.Close()
        }
    } catch { $lockFree = $false }
    Add-Result 'A4-result-tree-records' 'lock_released' $(if ($lockFree) { 'PASS' } else { 'FAIL' }) ''
    try { [IO.File]::WriteAllText($script:ClipperStop, 'stop') } catch { }
    if ($script:ClipperWatch) {
        $deadline = (Get-Date).AddSeconds(30)
        while (-not $script:ClipperWatch.proc.HasExited -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 200; $script:ClipperWatch.proc.Refresh() }
        if (-not $script:ClipperWatch.proc.HasExited) { try { Stop-Process -Id $script:ClipperWatch.proc.Id -Force } catch { } }
    }
    Start-Sleep -Seconds 1
    $clipWatch = Read-Json (Join-Path $script:DetailDir 'stage-a-clipper-process.json')
    if ($clipWatch) {
        Add-Result 'A4-result-tree-records' 'relaunch' $(if ([int]$clipWatch.distinct_count -eq 1) { 'PASS' } else { 'FAIL' }) ('distinct=' + $clipWatch.distinct_count)
    } else {
        Add-Result 'A4-result-tree-records' 'relaunch' 'BLOCKED' 'Clipper relaunch watch produced no result'
    }
    Add-Result 'A4-result-tree-records' 'no_setup_records' $(if (-not (Test-Path -LiteralPath (Join-Path $script:Txn 'setup-interlock.json')) -and -not (Test-Path -LiteralPath (Join-Path $script:Txn 'setup-claim.txt'))) { 'PASS' } else { 'FAIL' }) ''
}

function Phase-A5 {
    $exe = Get-LauncherExe
    $cap = Invoke-Launcher -Arguments @('capabilities') -TimeoutSec 120
    $capJson = $null
    try { $capJson = ($cap.stdout | ConvertFrom-Json) } catch { }
    $caps = @()
    if ($capJson) { $caps = @($capJson.capabilities) }
    $ok = ($cap.exit -eq 0) -and ($capJson.schema -eq 1) -and ($caps -contains 'attempt-id') -and ($caps -contains 'progress')
    Add-Result 'A5-progress-launcher' 'capabilities' $(if ($ok) { 'PASS' } else { 'FAIL' }) ('schema=' + [string]$capJson.schema + ' caps=' + ($caps -join ','))
    $buildMeta = Join-Path $script:StableDir 'ClipperLauncher.build.json'
    if (Test-Path -LiteralPath $buildMeta) {
        $sha = Get-Sha256 $buildMeta
        Add-Result 'A5-progress-launcher' 'launcher_build_metadata' $(if ($sha -eq [string]$script:Pins.expected.stage_a.launcher_build_metadata_sha256) { 'PASS' } else { 'FAIL' }) $sha
    } else {
        Add-Result 'A5-progress-launcher' 'launcher_build_metadata' 'FAIL' 'ClipperLauncher.build.json missing'
    }
    $setupWindow = Read-Json (Join-Path $script:DetailDir 'setup-window\setup-window.json')
    if ($setupWindow) {
        $setupProc = Read-Json (Join-Path $script:DetailDir 'stage-a-setup-process.json')
        $setupPids = @()
        if ($setupProc) { $setupPids = @($setupProc.distinct | ForEach-Object { [int]$_.pid }) }
        $windowPids = @($setupWindow.windows | ForEach-Object { [int]$_.pid } | Select-Object -Unique)
        $unknownPids = @($windowPids | Where-Object { $setupPids -notcontains $_ })
        $okWin = ([int]$setupWindow.windows.Count -gt 0) -and ([int]$setupWindow.pngs.Count -ge 1) -and
            ($setupPids.Count -ge 1) -and ($windowPids.Count -ge 1) -and ($unknownPids.Count -eq 0)
        Add-Result 'A5-progress-launcher' 'setup_window' $(if ($okWin) { 'PASS' } else { 'FAIL' }) ('windows=' + @($setupWindow.windows).Count + ' pngs=' + @($setupWindow.pngs).Count + ' window_pids=' + ($windowPids -join ',') + ' setup_pids=' + ($setupPids -join ','))
    } else {
        Add-Result 'A5-progress-launcher' 'setup_window' 'BLOCKED' 'no Setup window evidence (headless session?)'
    }
    $before = Get-BuildInfoVersion $script:Install
    $empty = Invoke-Launcher -Arguments @('apply', '--wait-pid', '0') -TimeoutSec 300
    $still = Get-BuildInfoVersion $script:Install
    Add-Result 'A5-progress-launcher' 'empty_apply_refused' $(if ($empty.exit -ne 0 -and $before -eq $still) { 'PASS' } else { 'FAIL' }) ('exit=' + $empty.exit + ' before=' + $before + ' after=' + $still)
    Add-Result 'A5-progress-launcher' 'empty_apply_output' 'INFO' (($empty.stdout -replace "`r?`n", ' '))
}
