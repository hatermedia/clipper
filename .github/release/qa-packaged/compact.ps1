# compact.ps1 - packaged compact runtime proof for the future release pipeline.
#
# This module is dot-sourced by run.ps1 and runs only on the disposable
# GitHub-hosted Windows runner after the exact signed target and the exact public
# base have been authenticated. It never builds, signs, downloads from the public
# internet, edits a product file, or writes an apply outcome.
#
# The proof has two real packaged runs, with the real product doing the work:
#   1. base install -> app-side stage/consent -> real launcher apply --relaunch.
#   2. base reinstall -> app-side stage/consent -> a runner-held install root
#      forces the first rename to fail -> the real launcher records the refusal
#      and relaunches the prior app itself -> that app consumes its own consent
#      and starts the one signed full installer -> the installed target app is
#      observed.
#
# The harness never starts Clipper for the fallback path and never writes an
# outcome, verdict, claim or consent member itself. A path that cannot be made
# measurable fails closed.
#
# Before any packaged process starts, a bounded Windows PowerShell 5.1 preflight
# reproduces the environment the installed app and its generated helper inherit
# (the GitHub-hosted harness itself runs under pwsh). It records the original
# inherited run and a clean in-box Desktop module run, proves the exact staged
# envelope digest, and only then scopes PSModulePath around product process
# creation. No product file, wrapper, shim, TLS or signature behavior is touched.

function Invoke-CompactBounded {
    param(
        [string]$File,
        [string]$ArgStr = '',
        [int]$TimeoutSec = 300,
        [switch]$KillOnTimeout,
        [switch]$CleanProductEnvironment
    )
    $leaf = [IO.Path]::GetFileNameWithoutExtension($File)
    $tag = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $out = Join-Path $script:CompactLogDir ('{0}-{1}.out.txt' -f $leaf, $tag)
    $err = Join-Path $script:CompactLogDir ('{0}-{1}.err.txt' -f $leaf, $tag)
    $sp = @{
        FilePath               = $File
        PassThru               = $true
        NoNewWindow            = $true
        RedirectStandardOutput = $out
        RedirectStandardError  = $err
    }
    if ($ArgStr) { $sp['ArgumentList'] = $ArgStr }
    # Scoped only around CreateProcess: the product process tree inherits the
    # verified in-box Windows Desktop module path, while this pwsh harness keeps
    # its own module path. The child environment block is fixed at creation, so
    # restoring the harness value immediately afterwards is safe.
    $savedModulePath = $null
    if ($CleanProductEnvironment -and $script:CompactCleanPSModulePath) {
        $savedModulePath = $env:PSModulePath
        $env:PSModulePath = [string]$script:CompactCleanPSModulePath
    }
    try {
        $p = Start-Process @sp
    }
    finally {
        if ($null -ne $savedModulePath) { $env:PSModulePath = $savedModulePath }
    }
    $exited = $p.WaitForExit($TimeoutSec * 1000)
    if (-not $exited -and $KillOnTimeout) {
        try { & taskkill.exe /PID $p.Id /T /F | Out-Null } catch { try { $p.Kill() } catch { } }
        $exited = $p.WaitForExit(5000)
    }
    $code = $null
    if ($exited) { try { $code = $p.ExitCode } catch { } }
    $stdout = ''
    $stderr = ''
    if (Test-Path -LiteralPath $out) { $stdout = Get-Content -LiteralPath $out -Raw }
    if (Test-Path -LiteralPath $err) { $stderr = Get-Content -LiteralPath $err -Raw }
    return [pscustomobject]@{
        exit = $code
        timed_out = (-not $exited)
        stdout = $stdout
        stderr = $stderr
        pid = $p.Id
    }
}

function Invoke-CompactPython {
    param([string]$Script, [string[]]$Arguments = @(), [int]$TimeoutSec = 600)
    $argStr = '"{0}" {1}' -f $Script, ($Arguments -join ' ')
    return Invoke-CompactBounded -File $script:CompactPython -ArgStr $argStr -TimeoutSec $TimeoutSec
}

function Invoke-CompactPs51Preflight {
    param(
        [string]$Label,
        [string]$OutFile,
        [string[]]$Paths = @(),
        [switch]$ProductEnvironment,
        [int]$TimeoutSec = 120
    )
    $argv = @(
        ('"{0}"' -f (Join-Path $script:CompactTools 'ps51_preflight.py')),
        '--label', ('"{0}"' -f $Label),
        '--out', ('"{0}"' -f $OutFile),
        '--expected-sha256', ('"{0}"' -f $script:CompactEnvelopeSha256)
    )
    foreach ($path in @($Paths)) {
        $argv += @('--path', ('"{0}"' -f $path))
    }
    $run = Invoke-CompactBounded -File $script:CompactPython -ArgStr ($argv -join ' ') -TimeoutSec $TimeoutSec -CleanProductEnvironment:$ProductEnvironment
    $report = $null
    try { $report = Get-CompactJsonOrNull $OutFile } catch { }
    return [pscustomobject]@{
        exit = $run.exit
        timed_out = $run.timed_out
        report = $report
        stdout = $run.stdout
        stderr = $run.stderr
    }
}

function Get-CompactDefaultTxnRoot {
    return [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Clipper')).TrimEnd('\')
}

function Get-CompactEnvelopeEvidence {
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
        expected_exists = [bool](Test-Path -LiteralPath $Expected -PathType Leaf)
        staged_dir = [bool](Test-Path -LiteralPath (Join-Path $Root 'staged'))
        matching_files = @($items)
    }
}

function Initialize-CompactPowerShellEnvironment {
    # Reproduce the exact inheritance chain used on the hosted runner
    # (pwsh harness -> python preflight -> absolute in-box 5.1). The preflight
    # hashes the frozen envelope and the expected app-default state-root path
    # with the genuine Get-FileHash before any installer or launcher runs.
    $script:CompactCleanPSModulePath = $null
    $script:CompactPowerShellPreflight = $null
    $inherited = [string]$env:PSModulePath
    $paths = @(
        (Join-Path $script:CompactReleaseDir ("ClipperPayload-$script:CompactVersion.json")),
        (Join-Path (Get-CompactDefaultTxnRoot) ("ClipperPayload-$script:CompactVersion.json"))
    )
    $out = Join-Path $script:CompactWorkDir 'powershell-preflight.json'
    $pre = Invoke-CompactPs51Preflight -Label 'inherited' -OutFile $out -Paths $paths
    Assert-True ($pre.report -and $pre.report.ok) ('The Windows PowerShell 5.1 preflight failed: exit=' + [string]$pre.exit + ' ' + [string]$pre.stderr)
    $original = $pre.report.original
    $clean = $pre.report.clean.probe
    $control = [ordered]@{
        inherited_psmodulepath = $inherited
        product_psmodulepath = $inherited
        corrected = [bool]$pre.report.corrected
        reason = [string]$pre.report.reason
        executable = [string]$pre.report.executable
        original = $original
        clean = $clean
        product_preflight = $null
        scope = 'PSModulePath only, and only for product process creation; the pwsh harness keeps its own module path'
    }
    if ($pre.report.corrected) {
        $script:CompactCleanPSModulePath = [string]$pre.report.clean.configured_module_path
        Assert-True ([bool]$script:CompactCleanPSModulePath) 'The Windows PowerShell 5.1 preflight did not prove a clean in-box Desktop module path.'
        $postOut = Join-Path $script:CompactWorkDir 'powershell-preflight-product.json'
        $post = Invoke-CompactPs51Preflight -Label 'product-environment' -OutFile $postOut -Paths $paths -ProductEnvironment
        Assert-True ($post.report -and $post.report.ok) ('The scoped product PowerShell environment did not verify: exit=' + [string]$post.exit + ' ' + [string]$post.stderr)
        Assert-True (-not [bool]$post.report.pwsh_module_path_detected) 'The scoped product PowerShell environment still inherits a pwsh module path.'
        $control.product_psmodulepath = [string]$script:CompactCleanPSModulePath
        $control.product_preflight = $post.report
        Write-QaLog ('PowerShell 5.1 preflight: reason=' + [string]$pre.report.reason + '; scoped PSModulePath=' + [string]$script:CompactCleanPSModulePath + '; verified Get-FileHash=' + [string]$post.report.original.info.command_module)
    }
    else {
        # original.ok already proves the inherited environment resolves the
        # in-box Utility module and hashes the envelope, so nothing is scoped.
        Assert-True ([bool]$original.ok) 'The inherited PowerShell 5.1 environment is unusable and no clean environment was proved.'
        Write-QaLog 'PowerShell 5.1 preflight: inherited environment already clean; no scoped PSModulePath'
    }
    $script:CompactPowerShellPreflight = $control
    $script:CompactEvidence.powershell = $control
}

function Get-CompactJsonOrNull {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try { return (Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json) } catch { return $null }
}

function Get-CompactOutcome {
    param([string]$Version)
    $path = Join-Path $script:CompactTxnRoot ('outcomes\apply-' + $Version + '.json')
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
    return (Get-CompactJsonOrNull $path)
}

function Get-CompactBuildInfoVersion {
    param([string]$Root)
    $path = Join-Path $Root 'BUILD_INFO.txt'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
    $first = ([string](Get-Content -LiteralPath $path -TotalCount 1)).Trim()
    if ($first -match '^Clipper\s+(\S+)$') { return $matches[1] }
    return $null
}

function Get-CompactIdentity {
    $items = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -eq 'Clipper.exe' -and $_.ExecutablePath -and
        $_.ExecutablePath.StartsWith($script:CompactInstallDir + '\', [StringComparison]::OrdinalIgnoreCase)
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

function Wait-Compact {
    param([scriptblock]$Probe, [int]$TimeoutSeconds = 180, [int]$IntervalMs = 200)
    # Probes are deliberately total: they use Get-CompactJsonOrNull,
    # Get-CompactBuildInfoVersion and read-only CIM/process queries, so an
    # expected transient "not there yet" is a null return, not an exception.
    # A thrown error here is a programming or environment failure and must abort
    # the proof instead of being silently converted into a timeout.
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $value = & $Probe
        if ($value) { return $value }
        Start-Sleep -Milliseconds $IntervalMs
    }
    return $null
}

function Stop-CompactProcesses {
    foreach ($name in @('Clipper', 'ClipperLauncher', 'ClipperSetup', 'Uninstall', 'Au_')) {
        foreach ($p in @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like ($name + '*') })) {
            try { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } catch { }
        }
    }
}

function Get-CompactAccessSummary {
    param([string]$Path)
    $items = @()
    if (Test-Path -LiteralPath $Path) {
        foreach ($line in @(Get-Content -LiteralPath $Path)) {
            if (-not $line.Trim()) { continue }
            try { $items += ($line | ConvertFrom-Json) } catch { }
        }
    }
    $byAsset = @{}
    foreach ($item in $items) {
        $name = [string]$item.asset
        if (-not $name) { $name = '(metadata)' }
        if (-not $byAsset.ContainsKey($name)) {
            $byAsset[$name] = [ordered]@{ gets = 0; bytes = 0 }
        }
        $byAsset[$name].gets++
        $byAsset[$name].bytes += [int64]$item.bytes_sent
    }
    return [pscustomobject]@{ items = @($items); by_asset = $byAsset }
}

function Get-CompactNewAccess {
    param([object]$Before, [object]$After)
    $skip = @($Before.items).Count
    return @(@($After.items) | Select-Object -Skip $skip)
}

function Start-CompactTool {
    param([string]$Script, [string[]]$Arguments, [string]$Tag)
    $out = Join-Path $script:CompactLogDir ($Tag + '.out.txt')
    $err = Join-Path $script:CompactLogDir ($Tag + '.err.txt')
    $argStr = '"{0}" {1}' -f $Script, ($Arguments -join ' ')
    $proc = Start-Process -FilePath $script:CompactPython -ArgumentList $argStr -PassThru -NoNewWindow -RedirectStandardOutput $out -RedirectStandardError $err
    return [pscustomobject]@{ proc = $proc; stdout = $out; stderr = $err }
}

function Start-CompactProcessWatch {
    param([string]$Pattern, [string]$Tag, [int]$Seconds = 1800, [string]$StopFile = '')
    $watchScript = Join-Path $script:CompactTools 'process_watch.ps1'
    $out = Join-Path $script:CompactLogDir ($Tag + '.json')
    $o = Join-Path $script:CompactLogDir ($Tag + '.out.txt')
    $e = Join-Path $script:CompactLogDir ($Tag + '.err.txt')
    $shell = (Get-Process -Id $PID).Path
    $argStr = '-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -OutFile "{1}" -NamePattern ''{2}'' -DurationSeconds {3} -StopFile "{4}"' -f $watchScript, $out, $Pattern, $Seconds, $StopFile
    $proc = Start-Process -FilePath $shell -ArgumentList $argStr -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e
    return [pscustomobject]@{ proc = $proc; out = $out; stop = $StopFile; stdout = $o; stderr = $e }
}

function Stop-CompactWatch {
    param([object]$Watch)
    if (-not $Watch) { return }
    if ($Watch.stop) { try { [IO.File]::WriteAllText($Watch.stop, 'stop') } catch { } }
    $deadline = (Get-Date).AddSeconds(30)
    while (-not $Watch.proc.HasExited -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 200
        $Watch.proc.Refresh()
    }
    if (-not $Watch.proc.HasExited) { try { Stop-Process -Id $Watch.proc.Id -Force } catch { } }
}

function Stop-CompactTool {
    param([object]$Tool, [string]$StopFile = '', [int]$WaitSeconds = 30)
    if (-not $Tool) { return }
    if ($StopFile) { try { [IO.File]::WriteAllText($StopFile, 'stop') } catch { } }
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while (-not $Tool.proc.HasExited -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 200
        $Tool.proc.Refresh()
    }
    if (-not $Tool.proc.HasExited) { try { Stop-Process -Id $Tool.proc.Id -Force } catch { } }
}

function Resolve-CompactPaths {
    $uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper'
    $primaryKey = 'HKCU:\Software\Clipper'
    $install = ''
    try { $install = [string](Get-ItemProperty -LiteralPath $uninstallKey -Name 'InstallLocation' -ErrorAction Stop).InstallLocation } catch { }
    if (-not $install) {
        try { $install = [string](Get-ItemProperty -LiteralPath $primaryKey -Name 'InstallDir' -ErrorAction Stop).InstallDir } catch { }
    }
    Assert-True ([bool]$install) 'The compact base install did not register an install location.'
    $script:CompactInstallDir = [IO.Path]::GetFullPath($install).TrimEnd('\')
    $stable = ''
    try { $stable = [string](Get-ItemProperty -LiteralPath $primaryKey -Name 'StableLauncherDir' -ErrorAction Stop).StableLauncherDir } catch { }
    if (-not $stable) {
        $stable = Join-Path $env:LOCALAPPDATA 'Programs\ClipperLauncher'
    }
    $script:CompactLauncherDir = [IO.Path]::GetFullPath($stable).TrimEnd('\')
    $configPath = Join-Path $script:CompactLauncherDir 'launcher.json'
    Assert-True (Test-Path -LiteralPath $configPath -PathType Leaf) "The stable launcher config is missing: $configPath"
    $config = Read-JsonFile $configPath
    $txn = [string]$config.transaction_root
    Assert-True ([bool]$txn) 'launcher.json has no transaction root.'
    $script:CompactTxnRoot = [IO.Path]::GetFullPath($txn).TrimEnd('\')
    Assert-True (([IO.Path]::GetFullPath([string]$config.install_dir).TrimEnd('\')) -ieq $script:CompactInstallDir) 'launcher.json does not point at the registered install.'
    Assert-True (Test-Path -LiteralPath (Join-Path $script:CompactInstallDir 'Clipper.exe') -PathType Leaf) 'The installed Clipper.exe is missing.'
    if ($script:InstallDir) {
        Assert-True ($script:CompactInstallDir -ieq ([IO.Path]::GetFullPath($script:InstallDir).TrimEnd('\'))) 'The compact install moved away from the guarded disposable install root.'
    }
    if ($script:LauncherDir) {
        Assert-True ($script:CompactLauncherDir -ieq ([IO.Path]::GetFullPath($script:LauncherDir).TrimEnd('\'))) 'The compact launcher moved away from the guarded disposable launcher root.'
    }
    if ($script:TxnRoot) {
        Assert-True ($script:CompactTxnRoot -ieq ([IO.Path]::GetFullPath($script:TxnRoot).TrimEnd('\'))) 'The compact transaction root moved away from the guarded disposable user state root.'
    }
}

function Get-CompactLauncherExe {
    return (Join-Path $script:CompactLauncherDir 'ClipperLauncher.exe')
}

function Get-CompactLauncherConfig {
    return (Join-Path $script:CompactLauncherDir 'launcher.json')
}

function Invoke-CompactLauncher {
    param([string]$AttemptId, [int]$TimeoutSec = 1800)
    $argStr = '--config "{0}" --json apply --wait-pid 0 --relaunch --progress --attempt-id {1}' -f (Get-CompactLauncherConfig), $AttemptId
    return Invoke-CompactBounded -File (Get-CompactLauncherExe) -ArgStr $argStr -TimeoutSec $TimeoutSec -CleanProductEnvironment
}

function Start-CompactLauncher {
    param([string]$AttemptId)
    $out = Join-Path $script:CompactLogDir 'b2-launcher.out.txt'
    $err = Join-Path $script:CompactLogDir 'b2-launcher.err.txt'
    $argStr = '--config "{0}" --json apply --wait-pid 0 --relaunch --progress --attempt-id {1}' -f (Get-CompactLauncherConfig), $AttemptId
    $savedModulePath = $null
    if ($script:CompactCleanPSModulePath) {
        $savedModulePath = $env:PSModulePath
        $env:PSModulePath = [string]$script:CompactCleanPSModulePath
    }
    try {
        $proc = Start-Process -FilePath (Get-CompactLauncherExe) -ArgumentList $argStr -PassThru -NoNewWindow -RedirectStandardOutput $out -RedirectStandardError $err
    }
    finally {
        if ($null -ne $savedModulePath) { $env:PSModulePath = $savedModulePath }
    }
    return [pscustomobject]@{ proc = $proc; stdout = $out; stderr = $err; started_utc = (Get-Date).ToUniversalTime().ToString('o') }
}

function Invoke-CompactDriver {
    param([string]$Mode, [string[]]$Extra = @(), [int]$TimeoutSec = 1800)
    $args = @(
        ('"{0}"' -f (Join-Path $script:CompactTools 'lane_driver.py')),
        '--mode', $Mode,
        '--install-root', ('"{0}"' -f $script:CompactInstallDir),
        '--transaction-root', ('"{0}"' -f $script:CompactTxnRoot),
        '--target-version', $script:CompactVersion,
        '--base-version', $script:CompactBaseVersion,
        '--tag', $script:CompactTag,
        '--expected-public-key', $script:CompactPublicKey,
        '--expected-payload-sha256', $script:CompactPayloadSha256,
        '--expected-payload-bytes', [string]$script:CompactPayloadBytes,
        '--expected-envelope-sha256', $script:CompactEnvelopeSha256,
        '--expected-base-manifest-sha256', $script:CompactBaseManifestSha256
    )
    $args += $Extra
    $run = Invoke-CompactBounded -File $script:CompactPython -ArgStr ($args -join ' ') -TimeoutSec $TimeoutSec -CleanProductEnvironment
    $json = $null
    try { $json = ($run.stdout | ConvertFrom-Json) } catch { }
    return [pscustomobject]@{ exit = $run.exit; timed_out = $run.timed_out; json = $json; stdout = $run.stdout; stderr = $run.stderr }
}

function Assert-CompactTargetAssets {
    param([string]$ReleaseDir, [object]$StaticQa, [object]$SigningReport)
    $sumsPath = Join-Path $ReleaseDir ("SHA256SUMS-$script:CompactVersion.txt")
    $sigPath = $sumsPath + '.sig'
    Assert-True (Test-Path -LiteralPath $sumsPath -PathType Leaf) "Signed target checksums are missing: $sumsPath"
    Assert-True (Test-Path -LiteralPath $sigPath -PathType Leaf) "Signed target checksum signature is missing: $sigPath"
    Assert-True ($null -ne $SigningReport) 'The signing report is required to authenticate the target checksum metadata.'
    $sumsSha = Get-Sha256 $sumsPath
    $sigSha = Get-Sha256 $sigPath
    Assert-True ($sumsSha -ceq ([string]$SigningReport.checksums_sha256).ToLowerInvariant()) 'The target checksum file does not match the signing report.'
    Assert-True ($sigSha -ceq ([string]$SigningReport.signature_sha256).ToLowerInvariant()) 'The target detached signature does not match the signing report.'
    # The checksum file and its detached .sig authenticate the artifact set; they
    # are metadata, never entries in their own coverage map.
    $sums = Read-ChecksumMap $sumsPath
    $covered = @(
        "ClipperSetup-$script:CompactVersion.exe",
        "ClipperManifest-$script:CompactVersion.json",
        "ClipperPayload-$script:CompactVersion.zip",
        "ClipperPayload-$script:CompactVersion.json",
        "ClipperManifest-$script:CompactBaseVersion.json"
    )
    foreach ($name in $covered) {
        $path = Join-Path $ReleaseDir $name
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Signed target asset is missing: $name"
        Assert-True ($sums.ContainsKey($name)) "Signed checksums do not list $name."
        $actual = Get-Sha256 $path
        Assert-True ($actual -ceq $sums[$name]) "SHA-256 mismatch for ${name}: signed file says $($sums[$name]), the file is $actual."
        if ($StaticQa -and $StaticQa.assets -and $StaticQa.assets.PSObject.Properties[$name]) {
            Assert-True ([string]$StaticQa.assets.PSObject.Properties[$name].Value.sha256 -ceq $actual) "Packaged compact asset $name does not match the static QA digest."
        }
        if ($name -ceq "ClipperSetup-$script:CompactVersion.exe") { $script:CompactInstallerSha256 = $actual }
        if ($name -ceq "ClipperManifest-$script:CompactVersion.json") { $script:CompactManifestSha256 = $actual }
        if ($name -ceq "ClipperPayload-$script:CompactVersion.zip") {
            $script:CompactPayloadSha256 = $actual
            $script:CompactPayloadBytes = [int64](Get-Item -LiteralPath $path).Length
        }
        if ($name -ceq "ClipperPayload-$script:CompactVersion.json") { $script:CompactEnvelopeSha256 = $actual }
        if ($name -ceq "ClipperManifest-$script:CompactBaseVersion.json") { $script:CompactBaseManifestSha256 = $actual }
    }
    $script:CompactInstallerBytes = [int64](Get-Item -LiteralPath (Join-Path $ReleaseDir "ClipperSetup-$script:CompactVersion.exe")).Length

    $envelope = Read-JsonFile (Join-Path $ReleaseDir "ClipperPayload-$script:CompactVersion.json")
    Assert-True ([int]$envelope.setup_interlock_protocol -eq [int]$script:CompactContract.setup_interlock_protocol) 'The signed envelope does not advertise the required Setup interlock protocol.'
    Assert-True ([string]$envelope.target_version -ceq $script:CompactVersion) 'The signed envelope names a different target version.'
    Assert-True ([string]$envelope.base_version -ceq $script:CompactBaseVersion) 'The signed envelope names a different base version.'
    Assert-True ([string]$envelope.target_manifest_sha256 -ceq $script:CompactManifestSha256) 'The signed envelope does not bind the signed target manifest.'
}

function Assert-CompactBaseAssets {
    param([string]$BaseAssetsRoot, [object]$BaseReport, [object]$PlanBase)
    $baseSetup = Join-Path $BaseAssetsRoot "ClipperSetup-$script:CompactBaseVersion.exe"
    $baseManifest = Join-Path $BaseAssetsRoot "ClipperManifest-$script:CompactBaseVersion.json"
    $baseSums = Join-Path $BaseAssetsRoot "SHA256SUMS-$script:CompactBaseVersion.txt"
    $baseSig = Join-Path $BaseAssetsRoot "SHA256SUMS-$script:CompactBaseVersion.txt.sig"
    $basePortable = Join-Path $BaseAssetsRoot "clipper-$script:CompactBaseVersion-windows-x64-native.zip"
    foreach ($path in @($baseSetup, $baseManifest, $baseSums, $baseSig, $basePortable)) {
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Compact base asset is missing: $path"
    }
    Assert-True ((Get-Sha256 $baseManifest) -ceq $script:CompactBaseManifestSha256) 'The public base manifest differs from the signed target base manifest.'
    Assert-True ((Get-Sha256 $baseManifest) -ceq ([string]$BaseReport.manifest_sha256).ToLowerInvariant()) 'The public base manifest does not match its authentication report.'
    Assert-True ((Get-Sha256 $baseSetup) -ceq ([string]$BaseReport.installer_sha256).ToLowerInvariant()) 'The public base installer does not match its authentication report.'
    $sumsSha = Get-Sha256 $baseSums
    $sigSha = Get-Sha256 $baseSig
    Assert-True ($sumsSha -ceq ([string]$BaseReport.checksums_sha256).ToLowerInvariant()) 'The public base checksum file changed after authentication.'
    Assert-True ($sigSha -ceq ([string]$BaseReport.signature_sha256).ToLowerInvariant()) 'The public base signature changed after authentication.'
    Assert-True ((Get-Sha256 $basePortable) -ceq ([string]$BaseReport.portable_sha256).ToLowerInvariant()) 'The public base portable changed after authentication.'
    if ($PlanBase) {
        Assert-True ([string]$PlanBase.version -ceq $script:CompactBaseVersion) 'The signed plan base version changed.'
        Assert-True ([string]$PlanBase.release_tag -ceq ('v' + $script:CompactBaseVersion)) 'The signed plan base tag changed.'
        Assert-True ([string]$PlanBase.manifest_sha256 -ceq $script:CompactBaseManifestSha256) 'The signed plan base manifest pin changed.'
        Assert-True ([string]$PlanBase.checksums_sha256 -ceq $sumsSha) 'The signed plan base checksum pin changed.'
        Assert-True ([string]$PlanBase.signature_sha256 -ceq $sigSha) 'The signed plan base signature pin changed.'
        Assert-True ([string]$PlanBase.portable_sha256 -ceq ([string]$BaseReport.portable_sha256).ToLowerInvariant()) 'The signed plan base portable pin changed.'
    }
    return [pscustomobject]@{
        setup = $baseSetup
        manifest = $baseManifest
        checksums = $baseSums
        signature = $baseSig
        portable = $basePortable
    }
}

function Assert-CompactTree {
    param([string]$ManifestPath, [string]$Root, [string]$Label)
    $manifest = Read-JsonFile $ManifestPath
    $count = 0
    foreach ($file in @($manifest.files)) {
        $rel = [string]$file.path
        $path = Join-Path $Root ($rel -replace '/', '\')
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "$Label is missing $rel."
        Assert-True ([int64](Get-Item -LiteralPath $path).Length -eq [int64]$file.size) "$Label size mismatch for $rel."
        Assert-True ((Get-Sha256 $path) -ceq ([string]$file.sha256).ToLowerInvariant()) "$Label hash mismatch for $rel."
        $count++
    }
    Assert-True ($count -gt 0) "$Label manifest has no files."
}

function New-CompactSentinels {
    $enc = New-Object System.Text.UTF8Encoding($false)
    $now = [DateTime]::UtcNow.ToString('o')
    $relative = @(
        'keep-me.txt',
        'userdata\notes.txt',
        'userdata\compact-sentinel.bin',
        'bin\user-sentinel.txt',
        'licenses\user-sentinel.txt'
    )
    foreach ($rel in $relative) {
        $path = Join-Path $script:CompactInstallDir $rel
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
        [IO.File]::WriteAllText($path, "compact sentinel $now $rel`n", $enc)
    }
    $txnRelative = @('qacheck-user-state\sentinel.bin')
    foreach ($rel in $txnRelative) {
        $path = Join-Path $script:CompactTxnRoot $rel
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
        [IO.File]::WriteAllBytes($path, [byte[]](1..64))
    }
    return [pscustomobject]@{
        install = (Get-SentinelMap -Relative $relative -Root $script:CompactInstallDir)
        txn = (Get-SentinelMap -Relative $txnRelative -Root $script:CompactTxnRoot)
    }
}

function Test-CompactRefusal {
    param([object]$Outcome, [string]$AttemptId, [object]$Contract)
    if (-not $Outcome) { return $false }
    if ([string]$Outcome.status -ne 'refused') { return $false }
    if ([bool]$Outcome.applied -ne $false) { return $false }
    if ([string]$Outcome.install_state -notin @('unchanged', 'rolled_back')) { return $false }
    if ([string]$Outcome.install_state_evidence -ne 'signed-base-verified') { return $false }
    if ($null -eq $Outcome.winerror) { return $false }
    $allowed = @($Contract.transient_winerrors | ForEach-Object { [int]$_ })
    if ([int]$Outcome.winerror -notin $allowed) { return $false }
    if ([int]$Outcome.rename_attempts -ne [int]$Contract.first_rename_attempts) { return $false }
    if ([string]$Outcome.attempt_id -ne $AttemptId) { return $false }
    return $true
}

function Reset-CompactDisposableProfile {
    # The full-only phase deliberately leaves its uninstall sentinels in place to
    # prove they survive. Compact runtime starts from a clean disposable profile
    # so the base install and its payload parity are measured against the exact
    # signed base, not the previous phase's test files.
    Stop-CompactProcesses
    foreach ($dir in @($script:InstallDir, $script:LauncherDir, $script:TxnRoot)) {
        if (-not $dir) { continue }
        for ($i = 0; $i -lt 6 -and (Test-Path -LiteralPath $dir); $i++) {
            try { Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction Stop } catch { Start-Sleep -Seconds 1 }
        }
    }
    Remove-RegistryKeyIfPresent 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper'
    Remove-RegistryKeyIfPresent 'HKCU:\Software\Clipper'
    Remove-RegistryKeyIfPresent 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe'
    foreach ($dir in @($script:InstallDir, $script:LauncherDir, $script:TxnRoot)) {
        Assert-True (-not (Test-Path -LiteralPath $dir)) "The disposable profile is not clean before compact runtime: $dir"
    }
    foreach ($key in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper', 'HKCU:\Software\Clipper', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe')) {
        Assert-True (-not (Test-Path -LiteralPath $key)) "The disposable profile has a stale registry key before compact runtime: $key"
    }
}

function Assert-CompactGuard {
    Assert-True ($env:GITHUB_ACTIONS -ceq 'true') 'Compact runtime QA requires GITHUB_ACTIONS=true.'
    Assert-True ($env:RUNNER_ENVIRONMENT -ceq 'github-hosted') 'Compact runtime QA requires a GitHub-hosted runner.'
    Assert-True ($env:RUNNER_OS -ceq 'Windows') 'Compact runtime QA requires Windows.'
    Assert-True ($env:RUNNER_ARCH -ceq 'X64') 'Compact runtime QA requires X64.'
    Assert-True ([bool]$env:RUNNER_TEMP) 'RUNNER_TEMP is not set.'
    Assert-True (Test-Path -LiteralPath $env:RUNNER_TEMP -PathType Container) 'RUNNER_TEMP does not exist.'
    $temp = [IO.Path]::GetFullPath($env:RUNNER_TEMP).TrimEnd('\')
    $info = Get-Item -LiteralPath $temp
    Assert-True (-not ($info.Attributes -band [IO.FileAttributes]::ReparsePoint)) 'RUNNER_TEMP is a reparse point.'
    $out = [IO.Path]::GetFullPath($script:ResolvedOutDir).TrimEnd('\')
    Assert-True ($out.StartsWith($temp + '\', [StringComparison]::OrdinalIgnoreCase)) 'Packaged QA output is not under RUNNER_TEMP.'
    foreach ($name in @('GH_TOKEN', 'GITHUB_TOKEN', 'CLIPPER_SIGNING_KEY', 'CLIPPER_SIGN_KEY_PATH', 'CLIPPER_SIGN_SOURCE', 'CLIPPER_QA_ALLOW_HOSTED_BYPASS', 'CLIPPER_QA_SKIP_RUNTIME')) {
        Assert-True (-not (Get-EnvValue $name)) "Credential or bypass variable $name is present in the compact QA environment."
    }
}

function Start-CompactLoopback {
    param([object]$Contract)
    $stateDir = Join-Path $env:RUNNER_TEMP 'clipper-qa-loopback'
    if (Test-Path -LiteralPath $stateDir) {
        try { & (Join-Path $script:CompactTools 'stop_loopback.ps1') -StateDir $stateDir | Out-Null } catch { }
        Remove-Item -LiteralPath $stateDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    $script:CompactLoopStateDir = $stateDir
    $script:CompactSavedEnv = @{}
    foreach ($name in @('SSL_CERT_FILE', 'REQUESTS_CA_BUNDLE', 'NO_PROXY', 'no_proxy')) {
        $script:CompactSavedEnv[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $state = & (Join-Path $script:CompactTools 'start_loopback.ps1') `
        -AssetsDir $script:CompactReleaseDir `
        -Repository $script:CompactRepository `
        -Tag $script:CompactTag `
        -Version $script:CompactVersion `
        -BaseVersion $script:CompactBaseVersion `
        -StateDir $stateDir
    Assert-True ($state -and [int]$state.pid -gt 0) 'The loopback fixture did not start.'
    Assert-True ([string]$state.trust_mode -ceq 'per_process') 'The loopback fixture did not prove per-process trust.'
    $script:CompactLoopState = $state

    $env:SSL_CERT_FILE = [string]$state.ca_pem
    $env:REQUESTS_CA_BUNDLE = [string]$state.ca_pem
    $env:NO_PROXY = 'api.github.com,github.com'
    $env:no_proxy = 'api.github.com,github.com'

    $url = 'https://api.github.com/repos/' + $script:CompactRepository + '/releases/tags/' + $script:CompactTag
    $probe = Invoke-CompactPython -Script (Join-Path $script:CompactTools 'ssl_probe.py') -Arguments @($url) -TimeoutSec 30
    Assert-True ($probe.exit -eq 0) ('Per-process test CA trust was not honored by stock ssl: ' + [string]$probe.stderr)
    $probeJson = $probe.stdout | ConvertFrom-Json
    Assert-True ($probeJson.ok -eq $true -and [int]$probeJson.status -eq 200) 'The stock-ssl probe did not get a verified 200.'
    Assert-True ([string]$probeJson.cafile -ceq [string]$state.ca_pem) 'The stock-ssl probe did not use the per-process CA file.'
    $thumb = [string]$state.ca_thumbprint
    $trusted = @()
    try {
        $trusted = @(Get-ChildItem -Path 'Cert:\CurrentUser\Root', 'Cert:\LocalMachine\Root' -ErrorAction Stop | Where-Object { $_.Thumbprint -eq $thumb })
    }
    catch {
        Assert-True $false ('Could not prove the test certificate is absent from the runner trust stores: ' + $_.Exception.Message)
    }
    Assert-True ($trusted.Count -eq 0) 'The disposable test certificate was added to a certificate trust store.'

    $script:CompactEvidence.loopback = [ordered]@{
        pid = [int]$state.pid
        repository = $script:CompactRepository
        tag = $script:CompactTag
        trust_mode = [string]$state.trust_mode
        ca_thumbprint = $thumb
        per_process_probe = $probeJson
        trust_store_entries = $trusted.Count
        access_log = [string]$state.access_log
    }
    return $state
}

function Stop-CompactLoopback {
    if ($script:CompactLoopStateDir) {
        try { & (Join-Path $script:CompactTools 'stop_loopback.ps1') -StateDir $script:CompactLoopStateDir | Out-Null } catch { }
    }
    if ($script:CompactSavedEnv) {
        foreach ($name in $script:CompactSavedEnv.Keys) {
            $value = $script:CompactSavedEnv[$name]
            if ($null -ne $value) { [Environment]::SetEnvironmentVariable($name, [string]$value) }
            else { [Environment]::SetEnvironmentVariable($name, $null) }
        }
    }
    $script:CompactLoopStateDir = $null
    $script:CompactLoopState = $null
    $script:CompactSavedEnv = $null
}

function Select-CompactStagedSummary {
    param(
        [object]$Response,
        [string]$TargetVersion,
        [string]$BaseVersion,
        [string]$EnvelopeSha256
    )
    # The driver's stage response is a diagnostic envelope. Consent consumes the
    # projected summary only. This is the one place that extracts and validates
    # the projection, so a wrapped or malformed response cannot reach consent.
    $staged = $Response
    if ($Response -and $Response.PSObject.Properties['staged'] -and $Response.staged) {
        $staged = $Response.staged
    }
    Assert-True ($null -ne $staged) 'The stage response has no staged summary.'
    Assert-True ([string]$staged.version -ceq $TargetVersion) 'The staged summary names a different target version.'
    Assert-True ([string]$staged.base_version -ceq $BaseVersion) 'The staged summary names a different base version.'
    Assert-True ([string]$staged.envelope_digest -match '^[0-9a-f]{64}$') 'The staged summary has no valid envelope digest.'
    Assert-True ([string]$staged.envelope_digest -ceq $EnvelopeSha256) 'The staged summary envelope digest does not match the signed envelope.'
    return $staged
}

function Assert-CompactStagedEnvelopeEnvironment {
    param([object]$Staged)
    # The installed app writes this exact file while staging, before the driver
    # returns. A bounded wait keeps a slow publish from becoming a false
    # missing-envelope failure; it never substitutes a different path or digest.
    $root = $script:CompactTxnRoot
    $envelope = Join-Path $root ("ClipperPayload-$script:CompactVersion.json")
    $deadline = (Get-Date).AddSeconds(30)
    while (-not (Test-Path -LiteralPath $envelope -PathType Leaf) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 250
    }
    $assetEnvelope = Join-Path $script:CompactReleaseDir ("ClipperPayload-$script:CompactVersion.json")
    $out = Join-Path $script:CompactWorkDir 'staged-powershell-preflight.json'
    $pre = Invoke-CompactPs51Preflight -Label 'staged-envelope' -OutFile $out -Paths @($envelope, $assetEnvelope) -ProductEnvironment
    $evidence = Get-CompactEnvelopeEvidence -Root $root -Expected $envelope
    $evidence['schema'] = 1
    $evidence['kind'] = 'compact-staged-envelope-evidence'
    $evidence['observed_at'] = (Get-Date).ToUniversalTime().ToString('o')
    $evidence['staged_version'] = [string]$Staged.version
    $evidence['staged_base_version'] = [string]$Staged.base_version
    $evidence['staged_envelope_digest'] = [string]$Staged.envelope_digest
    $evidence['expected_envelope_sha256'] = [string]$script:CompactEnvelopeSha256
    $evidence['preflight'] = $pre.report
    if (-not $pre.report -or -not $pre.report.ok) {
        Write-JsonFile (Join-Path $script:CompactWorkDir 'staged-envelope-evidence.json') $evidence
        throw ('The staged signed envelope did not verify in the product PowerShell 5.1 environment: exit=' + [string]$pre.exit + ' ' + [string]$pre.stderr)
    }
    $identity = $null
    if ($pre.report.hash_identity -and $pre.report.hash_identity.PSObject.Properties[$envelope]) {
        $identity = $pre.report.hash_identity.PSObject.Properties[$envelope].Value
    }
    Assert-True ($identity -and [bool]$identity.exists) "The staged signed envelope is missing: $envelope"
    Assert-True ([string]$identity.sha256 -ceq ([string]$script:CompactEnvelopeSha256).ToLowerInvariant()) 'The staged signed envelope does not hash to the signed envelope digest.'
    Assert-True ([string]$identity.sha256 -ceq ([string]$Staged.envelope_digest).ToLowerInvariant()) 'The staged summary and the staged envelope digest disagree.'
    $script:CompactEvidence.staged_envelope = [ordered]@{
        path = $envelope
        sha256 = [string]$identity.sha256
        expected_sha256 = [string]$script:CompactEnvelopeSha256
        staged_digest = [string]$Staged.envelope_digest
        preflight = $pre.report
    }
    Write-QaLog ('Staged envelope verified under Windows PowerShell 5.1: ' + [string]$identity.sha256)
}

function Stage-CompactTarget {
    $run = Invoke-CompactDriver -Mode 'stage' -TimeoutSec ([int]$script:CompactContract.timeouts.stage_seconds)
    Assert-True ($run.exit -eq 0 -and $run.json) ('Compact staging failed: exit=' + $run.exit + ' ' + [string]$run.stderr + ' ' + [string]$run.stdout)
    Assert-True ($run.json.ok -eq $true) 'Compact staging did not report ok.'
    $identity = $run.json.module_identity
    Assert-True ([string]$identity.product_version -ceq $script:CompactBaseVersion) 'The installed product version is not the compact base.'
    Assert-True ($identity.compact_switched -eq $true) 'COMPACT_UPDATES is not enabled in the installed build.'
    Assert-True ($identity.compact_available -eq $true) 'Compact updates are not available with the installed pinned key.'
    Assert-True ($identity.pinned_key_present -eq $true) 'The installed build does not pin the release key.'
    Assert-True (@($identity.update_public_keys).Count -eq 1 -and ([string]@($identity.update_public_keys)[0]).ToLowerInvariant() -ceq $script:CompactPublicKey) 'The installed build does not pin exactly the release key.'
    $contract = $run.json.contract
    Assert-True ($contract.payload_bytes_ok -eq $true -and $contract.payload_sha_ok -eq $true) 'The downloaded payload does not match the signed payload digest.'
    Assert-True ($contract.envelope_digest_ok -eq $true) 'The staged envelope digest does not match the signed envelope.'
    Assert-True ($contract.base_manifest_digest_ok -eq $true) 'The staged base manifest does not match the authenticated base manifest.'
    Assert-True ($contract.target_version_ok -eq $true -and $contract.base_version_ok -eq $true) 'The staged chain does not describe this exact target/base.'
    Assert-True ($contract.complete -eq $true -and [int]$contract.verified_files -gt 0) 'The staged tree is incomplete.'
    $staged = Select-CompactStagedSummary -Response $run.json -TargetVersion $script:CompactVersion -BaseVersion $script:CompactBaseVersion -EnvelopeSha256 $script:CompactEnvelopeSha256
    Assert-CompactStagedEnvelopeEnvironment -Staged $staged
    $stagedPath = Join-Path $script:CompactWorkDir 'staged.json'
    $responsePath = Join-Path $script:CompactWorkDir 'stage-response.json'
    $run.json | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $responsePath -Encoding utf8NoBOM
    $staged | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $stagedPath -Encoding utf8NoBOM
    return [pscustomobject]@{ json = $run.json; staged = $staged; path = $stagedPath; response_path = $responsePath; identity = $identity }
}

function New-CompactConsent {
    param([string]$StagedPath)
    $attemptId = [guid]::NewGuid().ToString()
    $run = Invoke-CompactDriver -Mode 'consent' -Extra @(
        '--staged-json', ('"{0}"' -f $StagedPath),
        '--attempt-id', $attemptId
    ) -TimeoutSec 300
    Assert-True ($run.exit -eq 0 -and $run.json -and $run.json.ok -eq $true) ('Compact consent was not recorded: exit=' + $run.exit + ' ' + [string]$run.stderr)
    Assert-True ([string]$run.json.attempt_id -ceq $attemptId) 'Compact consent returned a different attempt id.'
    return $attemptId
}

function Invoke-CompactApplyRelaunch {
    param([object]$Contract)
    Stop-CompactProcesses
    $null = Wait-Compact -TimeoutSeconds 30 -Probe { -not @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue).Count }
    Resolve-CompactPaths
    Assert-InstalledVersion $script:CompactBaseVersion 'compact apply base'
    $accessBeforeStage = Get-CompactAccessSummary -Path ([string]$script:CompactLoopState.access_log)
    $staged = Stage-CompactTarget
    $accessAfterStage = Get-CompactAccessSummary -Path ([string]$script:CompactLoopState.access_log)
    $stageNew = @(Get-CompactNewAccess -Before $accessBeforeStage -After $accessAfterStage)
    $payloadName = "ClipperPayload-$script:CompactVersion.zip"
    $installerName = "ClipperSetup-$script:CompactVersion.exe"
    $stagePayloadGets = @($stageNew | Where-Object { [string]$_.asset -ceq $payloadName }).Count
    $stageInstallerGets = @($stageNew | Where-Object { [string]$_.asset -ceq $installerName }).Count
    Assert-True ($stagePayloadGets -eq [int]$Contract.quotas.compact_payload_gets) "Compact staging made $stagePayloadGets payload GETs."
    Assert-True ($stageInstallerGets -eq [int]$Contract.quotas.apply_installer_gets) "Compact staging fetched the full installer $stageInstallerGets times."
    $attemptId = New-CompactConsent -StagedPath $staged.path
    $accessBefore = Get-CompactAccessSummary -Path ([string]$script:CompactLoopState.access_log)
    $launcherStart = [DateTime]::UtcNow.AddSeconds(-1)
    $apply = Invoke-CompactLauncher -AttemptId $attemptId -TimeoutSec ([int]$Contract.timeouts.launcher_seconds)
    Assert-True ($apply.exit -eq 0) ('The packaged launcher apply failed: exit=' + $apply.exit + ' ' + [string]$apply.stderr)
    $outcome = Get-CompactOutcome $script:CompactVersion
    Assert-True ($null -ne $outcome) 'The packaged launcher wrote no apply outcome.'
    Assert-True ([string]$outcome.status -ceq 'applied' -and [bool]$outcome.applied -eq $true) 'The packaged launcher did not report an applied update.'
    Assert-True ([bool]$outcome.relaunched -eq $true) 'The packaged launcher did not relaunch the updated app.'
    Assert-True ([string]$outcome.attempt_id -ceq $attemptId) 'The apply outcome is for a different attempt.'
    Assert-True ([string]$outcome.envelope_sha256 -ceq $script:CompactEnvelopeSha256) 'The apply outcome does not name the signed envelope.'
    $outcomePath = Join-Path $script:CompactTxnRoot ('outcomes\apply-' + $script:CompactVersion + '.json')
    Assert-True ((Get-Item -LiteralPath $outcomePath).LastWriteTimeUtc -ge $launcherStart) 'The apply outcome predates the packaged launcher run.'
    Assert-InstalledVersion $script:CompactVersion 'compact apply' $script:CompactSourceCommit
    Assert-PayloadParity (Join-Path $script:CompactReleaseDir "ClipperManifest-$script:CompactVersion.json") $script:CompactInstallDir 'compact applied install'
    $backups = @(Get-ChildItem -LiteralPath $script:CompactTxnRoot -Directory -Filter 'backup-*' -ErrorAction SilentlyContinue)
    Assert-True ($backups.Count -eq 0) 'The compact apply left an activation backup behind.'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot 'activation.json'))) 'The compact apply left an activation journal behind.'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot 'staged'))) 'The compact apply did not consume the staged tree.'
    $lockPath = Join-Path $script:CompactTxnRoot 'transaction.lock'
    if (Test-Path -LiteralPath $lockPath) {
        $lockFree = $false
        try { $fs = [IO.File]::Open($lockPath, 'Open', 'ReadWrite', 'None'); $fs.Close(); $lockFree = $true } catch { }
        Assert-True $lockFree 'The compact apply did not release the transaction lock.'
    }
    $app = Wait-Compact -TimeoutSeconds 30 -Probe {
        $found = @(Get-CompactIdentity | Where-Object { $_.parent_process_id -eq [int]$apply.pid } | Select-Object -First 1)
        if ($found.Count -gt 0) { return $found[0] }
        return $null
    }
    Assert-True ($null -ne $app) 'The compact apply relaunch did not start a Clipper child of the launcher.'
    $appInfo = (Get-Item -LiteralPath $app.executable_path).VersionInfo
    Assert-True ($appInfo.FileVersion -eq $script:CompactVersion) 'The relaunched app is not the target version.'

    $accessAfter = Get-CompactAccessSummary -Path ([string]$script:CompactLoopState.access_log)
    $new = @(Get-CompactNewAccess -Before $accessBefore -After $accessAfter)
    $payloadGets = @($new | Where-Object { [string]$_.asset -ceq $payloadName }).Count
    $installerGets = @($new | Where-Object { [string]$_.asset -ceq $installerName }).Count
    Assert-True ($payloadGets -eq [int]$Contract.quotas.apply_payload_gets) "The compact apply fetched the payload $payloadGets times."
    Assert-True ($installerGets -eq [int]$Contract.quotas.apply_installer_gets) "The compact apply fetched the full installer $installerGets times."
    $script:CompactEvidence.apply = [ordered]@{
        attempt_id = $attemptId
        launcher_pid = [int]$apply.pid
        outcome = $outcome
        app = $app
        stage_payload_gets = $stagePayloadGets
        stage_installer_gets = $stageInstallerGets
        apply_payload_gets = $payloadGets
        apply_installer_gets = $installerGets
        access_entries = $new
    }
    $script:Checks['compact_apply_relaunch'] = $true
    Stop-CompactProcesses
    $null = Wait-Compact -TimeoutSeconds 30 -Probe { -not @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue).Count }
}

function Invoke-CompactForcedFallback {
    param([object]$Contract, [object]$BaseAssets)
    Stop-CompactProcesses
    Resolve-CompactPaths
    $uninstaller = Join-Path $script:CompactInstallDir 'Uninstall.exe'
    Assert-True (Test-Path -LiteralPath $uninstaller -PathType Leaf) 'The compact target has no uninstaller.'
    $uninstall = Invoke-CompactBounded -File $uninstaller -ArgStr '/S' -TimeoutSec 900 -CleanProductEnvironment
    $gone = Wait-Compact -TimeoutSeconds 180 -Probe { -not (Test-Path -LiteralPath (Join-Path $script:CompactInstallDir 'Clipper.exe')) }
    Assert-True ($gone) ('The compact target did not uninstall: exit=' + $uninstall.exit)
    $null = Wait-Compact -TimeoutSeconds 180 -Probe { -not @(Get-Process -Name 'Uninstall', 'Au_*' -ErrorAction SilentlyContinue).Count }
    # The B1 target app had no user sentinels; any residual tree is harness-owned
    # and must not make the exact base parity or the fallback sentinels ambiguous.
    if (Test-Path -LiteralPath $script:CompactInstallDir) {
        Remove-Item -LiteralPath $script:CompactInstallDir -Recurse -Force -ErrorAction Stop
    }
    if (Test-Path -LiteralPath $script:CompactLauncherDir) {
        Remove-Item -LiteralPath $script:CompactLauncherDir -Recurse -Force -ErrorAction Stop
    }
    Invoke-SilentInstaller $BaseAssets.setup "compact fallback base installer $script:CompactBaseVersion"
    Assert-InstalledVersion $script:CompactBaseVersion 'compact fallback base'
    Resolve-CompactPaths
    $defaultRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Clipper')).TrimEnd('\')
    Assert-True (([IO.Path]::GetFullPath($script:CompactTxnRoot).TrimEnd('\')) -ieq $defaultRoot) 'The launcher state root is not the app default; the app would not consume the outcome.'
    Assert-PayloadParity $BaseAssets.manifest $script:CompactInstallDir 'compact fallback base'
    $sentinels = New-CompactSentinels

    $accessBeforeStage = Get-CompactAccessSummary -Path ([string]$script:CompactLoopState.access_log)
    $staged = Stage-CompactTarget
    $accessAfterStage = Get-CompactAccessSummary -Path ([string]$script:CompactLoopState.access_log)
    $stageNew = @(Get-CompactNewAccess -Before $accessBeforeStage -After $accessAfterStage)
    $payloadName = "ClipperPayload-$script:CompactVersion.zip"
    $installerName = "ClipperSetup-$script:CompactVersion.exe"
    Assert-True (@($stageNew | Where-Object { [string]$_.asset -ceq $payloadName }).Count -eq [int]$Contract.quotas.compact_payload_gets) 'Refusal staging did not fetch the compact payload exactly once.'
    Assert-True (@($stageNew | Where-Object { [string]$_.asset -ceq $installerName }).Count -eq [int]$Contract.quotas.apply_installer_gets) 'Refusal staging fetched the full installer.'
    $attemptId = New-CompactConsent -StagedPath $staged.path
    $accessBefore = $accessAfterStage
    $logPath = Join-Path $env:LOCALAPPDATA 'Clipper\update.log'
    $logOffset = [int64]0
    if (Test-Path -LiteralPath $logPath) { $logOffset = (Get-Item -LiteralPath $logPath).Length }

    $setupStop = Join-Path $script:CompactWorkDir 'b2-setup.stop'
    $setupWatch = Start-CompactProcessWatch -Pattern '^ClipperSetup' -Tag 'b2-setup' -Seconds 1800 -StopFile $setupStop
    [void]$script:CompactWatchers.Add($setupWatch)
    $claimStop = Join-Path $script:CompactWorkDir 'b2-claim.stop'
    $claimOut = Join-Path $script:CompactWorkDir 'b2-claim.json'
    $claimWatch = Start-CompactTool -Script (Join-Path $script:CompactTools 'claim_watch.py') -Tag 'b2-claim' -Arguments @(
        '--transaction-root', ('"{0}"' -f $script:CompactTxnRoot),
        '--out', ('"{0}"' -f $claimOut),
        '--timeout', '1800',
        '--stop-file', ('"{0}"' -f $claimStop)
    )
    [void]$script:CompactWatchers.Add($claimWatch)
    $clipStop = Join-Path $script:CompactWorkDir 'b2-clipper.stop'
    $clipWatch = Start-CompactProcessWatch -Pattern '^Clipper\.exe$' -Tag 'b2-clipper' -Seconds 1800 -StopFile $clipStop
    [void]$script:CompactWatchers.Add($clipWatch)
    $resultStop = Join-Path $script:CompactWorkDir 'b2-result.stop'
    $resultOut = Join-Path $script:CompactWorkDir 'b2-update-result.json'
    $resultWatch = Start-CompactTool -Script (Join-Path $script:CompactTools 'result_watch.py') -Tag 'b2-result' -Arguments @(
        '--path', ('"{0}"' -f (Join-Path $env:LOCALAPPDATA 'Clipper\update-result.json')),
        '--version', $script:CompactVersion,
        '--tag', $script:CompactTag,
        '--out', ('"{0}"' -f $resultOut),
        '--timeout', '1800',
        '--stop-file', ('"{0}"' -f $resultStop)
    )
    [void]$script:CompactWatchers.Add($resultWatch)

    $readyPath = Join-Path $script:CompactWorkDir 'b2-hold-ready.json'
    $releasePath = Join-Path $script:CompactWorkDir 'b2-hold-release'
    $holdResult = Join-Path $script:CompactWorkDir 'b2-hold-result.json'
    Remove-Item -LiteralPath $readyPath, $releasePath, $holdResult -Force -ErrorAction SilentlyContinue
    $hold = Start-CompactTool -Script (Join-Path $script:CompactTools 'hold_install.py') -Tag 'b2-hold' -Arguments @(
        '--install-root', ('"{0}"' -f $script:CompactInstallDir),
        '--work-dir', ('"{0}"' -f (Join-Path $script:CompactWorkDir 'b2-hold-work')),
        '--ready-file', ('"{0}"' -f $readyPath),
        '--release-file', ('"{0}"' -f $releasePath),
        '--result-file', ('"{0}"' -f $holdResult),
        '--timeout', '900'
    )
    [void]$script:CompactWatchers.Add($hold)
    $ready = Wait-Compact -TimeoutSeconds 60 -Probe {
        return (Get-CompactJsonOrNull $readyPath)
    }
    if (-not $ready -or $ready.ok -ne $true) {
        try { [IO.File]::WriteAllText($releasePath, 'release') } catch { }
        Stop-CompactWatch $setupWatch
        Stop-CompactTool $claimWatch -StopFile $claimStop
        Stop-CompactWatch $clipWatch
        Assert-True $false 'The no-delete-share handle did not produce WinError 32 in its self-probe.'
    }

    $launcher = Start-CompactLauncher -AttemptId $attemptId
    $refusal = $null
    $claimBeforeRelease = $false
    $setupBeforeRelease = $false
    $releaseAt = $null
    $holdReleased = $false
    $holdProbeOk = $false
    try {
        $deadline = (Get-Date).AddSeconds([int]$Contract.timeouts.refusal_seconds)
        while ((Get-Date) -lt $deadline) {
            $outcomeNow = Get-CompactOutcome $script:CompactVersion
            if (Test-CompactRefusal -Outcome $outcomeNow -AttemptId $attemptId -Contract $Contract) {
                $refusal = $outcomeNow
                break
            }
            $launcher.proc.Refresh()
            if ($launcher.proc.HasExited) {
                Start-Sleep -Milliseconds 300
                $outcomeNow = Get-CompactOutcome $script:CompactVersion
                if (Test-CompactRefusal -Outcome $outcomeNow -AttemptId $attemptId -Contract $Contract) { $refusal = $outcomeNow }
                break
            }
            Start-Sleep -Milliseconds 20
        }
        if ($refusal) {
            $claimBeforeRelease = Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot 'setup-claim.txt')
            $setupBeforeRelease = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^ClipperSetup' }).Count -gt 0
            $verdict = [ordered]@{
                schema = 1
                kind = 'compact-first-rename-refusal-verdict'
                attempt_id = $attemptId
                launcher_pid = [int]$launcher.proc.Id
                launcher_started_utc = $launcher.started_utc
                status = [string]$refusal.status
                applied = [bool]$refusal.applied
                install_state = [string]$refusal.install_state
                install_state_evidence = [string]$refusal.install_state_evidence
                winerror = [int]$refusal.winerror
                rename_attempts = [int]$refusal.rename_attempts
                claim_before_release = [bool]$claimBeforeRelease
                setup_before_release = [bool]$setupBeforeRelease
                recorded_at = (Get-Date).ToUniversalTime().ToString('o')
            }
            $verdict | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $script:CompactWorkDir 'B2-VERDICT.json') -Encoding utf8NoBOM
        }
    }
    finally {
        try { [IO.File]::WriteAllText($releasePath, 'release') } catch { }
        $releaseAt = (Get-Date).ToUniversalTime().ToString('o')
        $holdDeadline = (Get-Date).AddSeconds(60)
        while (-not $hold.proc.HasExited -and (Get-Date) -lt $holdDeadline) {
            Start-Sleep -Milliseconds 200
            $hold.proc.Refresh()
        }
        $holdJson = $null
        try { $holdJson = Read-JsonFile $holdResult } catch { }
        $holdReleased = [bool]($holdJson -and $holdJson.released)
        $verify = Invoke-CompactPython -Script (Join-Path $script:CompactTools 'hold_install.py') -Arguments @(
            '--install-root', ('"{0}"' -f $script:CompactInstallDir),
            '--work-dir', ('"{0}"' -f (Join-Path $script:CompactWorkDir 'b2-hold-work')),
            '--ready-file', ('"{0}"' -f $readyPath),
            '--release-file', ('"{0}"' -f $releasePath),
            '--result-file', ('"{0}"' -f (Join-Path $script:CompactWorkDir 'b2-hold-verify.json')),
            '--verify-only'
        ) -TimeoutSec 120
        $holdProbeOk = ($verify.exit -eq 0)
    }

    if (-not $refusal) {
        try { Stop-Process -Id $launcher.proc.Id -Force -ErrorAction SilentlyContinue } catch { }
        Stop-CompactWatch $setupWatch
        Stop-CompactTool $claimWatch -StopFile $claimStop
        Stop-CompactWatch $clipWatch
        Assert-True $false 'No exact correlated durable first-rename refusal was observed.'
    }
    Assert-True ($null -ne $refusal) 'No exact correlated durable first-rename refusal was observed.'
    Assert-True ($holdReleased) 'The install-root hold was not released.'
    Assert-True ($holdProbeOk) 'The install root rename path was not open after release.'
    Assert-True (-not $claimBeforeRelease -and -not $setupBeforeRelease) 'The automatic fallback reached Setup before the hold was released.'

    $launcherExited = $launcher.proc.WaitForExit(120000)
    Assert-True ($launcherExited) 'The packaged launcher did not exit after the refusal.'
    Assert-True ($launcher.proc.ExitCode -ne 0) 'The packaged launcher reported success for a refused apply.'
    $prior = Wait-Compact -TimeoutSeconds ([int]$Contract.timeouts.prior_app_seconds) -Probe {
        $found = @(Get-CompactIdentity | Where-Object { $_.parent_process_id -eq [int]$launcher.proc.Id } | Select-Object -First 1)
        if ($found.Count -gt 0) { return $found[0] }
        return $null
    }
    Assert-True ($null -ne $prior) 'The launcher did not relaunch the prior app itself.'
    $priorInfo = (Get-Item -LiteralPath $prior.executable_path).VersionInfo
    Assert-True ($priorInfo.FileVersion -eq $script:CompactBaseVersion) 'The app relaunched after the refusal is not the base version.'

    $installed = Wait-Compact -TimeoutSeconds ([int]$Contract.timeouts.fallback_install_seconds) -Probe {
        return ((Get-CompactBuildInfoVersion $script:CompactInstallDir) -eq $script:CompactVersion)
    }
    Assert-True ($installed) 'The automatic fallback did not install the target version.'

    $finalApp = Wait-Compact -TimeoutSeconds ([int]$Contract.timeouts.final_app_seconds) -Probe {
        $ids = @(Get-CompactIdentity)
        $candidate = @($ids | Where-Object { $_.pid -ne [int]$prior.pid } | Select-Object -First 1)
        if ($candidate.Count -gt 0) { return $candidate[0] }
        return $null
    }

    Stop-CompactWatch $setupWatch
    Stop-CompactTool $claimWatch -StopFile $claimStop
    Stop-CompactWatch $clipWatch
    Stop-CompactTool $resultWatch -StopFile $resultStop
    $setupJson = $null
    try { $setupJson = Read-JsonFile $setupWatch.out } catch { }
    $clipJson = $null
    try { $clipJson = Read-JsonFile $clipWatch.out } catch { }
    $claim = $null
    try { $claim = Read-JsonFile $claimOut } catch { }
    $fallbackResult = $null
    try { $fallbackResult = Read-JsonFile $resultOut } catch { }

    Assert-True ($null -ne $fallbackResult) 'The automatic fallback wrote no successful update result.'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot ('fallback\attempt-' + $attemptId + '.json')))) 'The fallback consent record was not consumed.'
    Assert-True (Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot ('fallback\attempt-' + $attemptId + '.json.used'))) 'The fallback consent record was not claimed exactly once.'
    Assert-True ($setupJson -and [int]$setupJson.distinct_count -eq 1 -and [int]$setupJson.max_concurrent -eq 1) 'The automatic fallback did not start exactly one Setup process.'
    $setupClaimArgs = @($setupJson.distinct | Where-Object { [string]$_.command_line -match '/CLIPPERCLAIM=[0-9a-fA-F]{32}' }).Count
    Assert-True ($setupClaimArgs -eq 1) 'The one Setup process did not carry exactly one /CLIPPERCLAIM argument.'
    Assert-True ($claim -and $claim.ok -eq $true) 'The automatic Setup claim was not observed.'
    Assert-True (-not [bool]$claim.claim.bom) 'The automatic Setup claim was written with a BOM.'
    Assert-True ([string]$claim.claim.scheme -ceq 'clipper-setup-claim/1') 'The automatic Setup claim scheme is unexpected.'
    Assert-True ([string]$claim.claim.claim_id -match '^[0-9a-f]{32}$') 'The automatic Setup claim id is not 32 hex.'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot 'setup-claim.txt'))) 'The automatic Setup claim was not removed after install.'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot 'setup-interlock.json'))) 'The automatic Setup marker was not removed after install.'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $script:CompactTxnRoot 'activation.json'))) 'The compact refusal journal was not archived.'
    Assert-True (@(Get-ChildItem -LiteralPath $script:CompactTxnRoot -Directory -Filter 'backup-*' -ErrorAction SilentlyContinue).Count -eq 0) 'The compact refusal left an activation backup.'
    Assert-True ($null -ne $finalApp) 'The signed Setup did not start the final Clipper app.'
    Assert-True ([int]$finalApp.parent_process_id -ne [int]$PID) 'The harness started the final Clipper app; the fallback path must own it.'
    Assert-True ([int]$finalApp.parent_process_id -ne [int]$launcher.proc.Id) 'The launcher started the final Clipper app instead of the signed Setup helper.'
    $setupCreation = $null
    if ($setupJson -and @($setupJson.distinct).Count -ge 1) {
        $setupCreation = [string](@($setupJson.distinct)[0].creation_utc)
    }
    if ($setupCreation) {
        Assert-True ([string]$finalApp.creation_utc -gt $setupCreation) 'The final app was not started after the one signed Setup.'
    }

    $installerName = "ClipperSetup-$script:CompactVersion.exe"
    $payloadName = "ClipperPayload-$script:CompactVersion.zip"
    $accessAfter = Get-CompactAccessSummary -Path ([string]$script:CompactLoopState.access_log)
    $new = @(Get-CompactNewAccess -Before $accessBefore -After $accessAfter)
    $installerEntries = @($new | Where-Object { [string]$_.asset -ceq $installerName })
    $payloadEntries = @($new | Where-Object { [string]$_.asset -ceq $payloadName })
    Assert-True ($installerEntries.Count -eq [int]$Contract.quotas.fallback_installer_gets) "The automatic fallback made $($installerEntries.Count) full installer GETs."
    Assert-True ($payloadEntries.Count -eq [int]$Contract.quotas.fallback_payload_gets) "The automatic fallback made $($payloadEntries.Count) compact payload GETs."
    Assert-True ([int64]$installerEntries[0].bytes_sent -eq [int64]$script:CompactInstallerBytes) 'The one installer GET did not serve the exact signed installer bytes.'
    $cachePath = Join-Path $env:LOCALAPPDATA ('Clipper\updates\' + $script:CompactVersion + '\' + $installerName)
    Assert-True (Test-Path -LiteralPath $cachePath -PathType Leaf) 'The app did not cache the one signed full installer.'
    Assert-True ((Get-Sha256 $cachePath) -ceq $script:CompactInstallerSha256) 'The cached full installer is not the exact signed installer.'

    $logText = ''
    if (Test-Path -LiteralPath $logPath) {
        $all = [IO.File]::ReadAllText($logPath)
        if ($logOffset -lt $all.Length) { $logText = $all.Substring([int]$logOffset) }
    }
    $requestLines = @($logText -split "`n" | Where-Object { $_ -match 'install requested:' })
    $requestLine = if ($requestLines.Count -gt 0) { [string]$requestLines[$requestLines.Count - 1] } else { '' }
    Assert-True ($requestLine -match ('wait_pid=' + [int]$prior.pid)) 'The full installer handoff was not initiated by the relaunched prior app.'
    Assert-True ($requestLine -match 'interlock=True') 'The full installer handoff did not use the signed Setup interlock.'

    $distinct = @($clipJson.distinct)
    $priorFromWatch = @($distinct | Where-Object { [int]$_.parent_process_id -eq [int]$launcher.proc.Id })
    $finalFromWatch = @($distinct | Where-Object { [int]$_.pid -ne [int]$prior.pid })
    Assert-True ($priorFromWatch.Count -eq [int]$Contract.quotas.prior_app_spawns_per_launcher) 'The relaunched prior app was not observed exactly once.'
    Assert-True ($finalFromWatch.Count -eq [int]$Contract.quotas.final_app_spawns) 'The final app was not observed exactly once.'
    Assert-True ($distinct.Count -eq 2) 'An unexplained manual Clipper launch was observed in the fallback window.'

    $finalInfo = (Get-Item -LiteralPath $finalApp.executable_path).VersionInfo
    Assert-True ($finalInfo.FileVersion -eq $script:CompactVersion -and $finalInfo.ProductVersion -eq $script:CompactVersion) 'The final app is not the target version.'
    Assert-InstalledVersion $script:CompactVersion 'automatic full fallback' $script:CompactSourceCommit
    Assert-CompactTree -ManifestPath (Join-Path $script:CompactReleaseDir "ClipperManifest-$script:CompactVersion.json") -Root $script:CompactInstallDir -Label 'final installed target'
    Assert-SentinelMap -Expected $sentinels.install -Root $script:CompactInstallDir -Label 'Automatic fallback'
    Assert-SentinelMap -Expected $sentinels.txn -Root $script:CompactTxnRoot -Label 'Automatic fallback'

    $script:CompactEvidence.refusal = [ordered]@{
        attempt_id = $attemptId
        launcher_pid = [int]$launcher.proc.Id
        released_at_utc = $releaseAt
        status = [string]$refusal.status
        install_state = [string]$refusal.install_state
        install_state_evidence = [string]$refusal.install_state_evidence
        winerror = [int]$refusal.winerror
        rename_attempts = [int]$refusal.rename_attempts
        claim_before_release = [bool]$claimBeforeRelease
        setup_before_release = [bool]$setupBeforeRelease
    }
    $script:CompactEvidence.fallback = [ordered]@{
        prior_app = $prior
        final_app = $finalApp
        installer_gets = $installerEntries.Count
        payload_gets = $payloadEntries.Count
        installer_sha256 = $script:CompactInstallerSha256
        update_result = $fallbackResult
        setup = $setupJson
        claim = $claim
        update_log_request = $requestLine
        access_entries = $new
    }
    $script:Checks['automatic_full_fallback'] = $true
    $script:Checks['fallback_once'] = $true
    $script:Checks['fallback_no_manual_restart'] = $true
}

function Invoke-CompactRuntimeProof {
    param(
        [string]$ReleaseDir,
        [string]$EvidenceDir,
        [string]$BaseAssetsRoot,
        [string]$BaseVersion,
        [string]$Version,
        [string]$SourceCommit,
        [string]$ReleaseTag,
        [string]$ExpectedPublicKey,
        [string]$Repository,
        [object]$StaticQa,
        [object]$BaseReport,
        [object]$PlanBase
    )
    $script:CompactReleaseDir = $ReleaseDir
    $script:CompactBaseVersion = $BaseVersion
    $script:CompactVersion = $Version
    $script:CompactSourceCommit = $SourceCommit
    $script:CompactTag = $ReleaseTag
    $script:CompactPublicKey = $ExpectedPublicKey
    $script:CompactRepository = $Repository
    $script:CompactPython = $script:Python
    $script:CompactTools = Join-Path $PSScriptRoot 'qa_tools'
    $script:CompactWorkDir = Join-Path $script:ResolvedOutDir 'compact'
    $script:CompactLogDir = Join-Path $script:CompactWorkDir 'logs'
    $script:CompactEvidence = [ordered]@{
        schema = 1
        kind = 'clipper-compact-runtime-evidence'
        contract = (Join-Path $PSScriptRoot 'contract.json')
    }
    $script:CompactLoopStateDir = $null
    $script:CompactLoopState = $null
    $script:CompactSavedEnv = $null
    $script:CompactCleanPSModulePath = $null
    $script:CompactPowerShellPreflight = $null
    $script:CompactWatchers = New-Object System.Collections.ArrayList
    foreach ($name in @('compact_runtime', 'compact_apply_relaunch', 'automatic_full_fallback', 'fallback_once', 'fallback_no_manual_restart')) {
        $script:Checks[$name] = $false
    }
    try {
        New-Item -ItemType Directory -Force -Path $script:CompactWorkDir | Out-Null
        New-Item -ItemType Directory -Force -Path $script:CompactLogDir | Out-Null
        Assert-CompactGuard
        $script:CompactContract = Read-JsonFile (Join-Path $PSScriptRoot 'contract.json')
        Assert-True ([int]$script:CompactContract.schema -eq 1) 'Unsupported compact runtime contract schema.'
        Assert-True ([int]$script:CompactContract.setup_interlock_protocol -eq 1) 'The compact runtime contract does not require Setup interlock protocol 1.'
        Assert-True ([int]$script:CompactContract.first_rename_attempts -ge 1) 'The compact runtime contract has no first-rename bound.'
        Assert-True ([bool]$script:CompactPython) 'python is not available for the compact runtime proof.'
        Assert-True (Test-Path -LiteralPath $script:CompactTools -PathType Container) 'The compact QA tools are missing.'
        $signingReport = Read-JsonFile (Join-Path $EvidenceDir 'signing-report.json')
        Assert-CompactTargetAssets -ReleaseDir $ReleaseDir -StaticQa $StaticQa -SigningReport $signingReport
        Assert-True ([string]$script:BaseManifestSha256 -ceq $script:CompactBaseManifestSha256) 'The signed base manifest digest differs between the run binder and the compact proof.'
        Initialize-CompactPowerShellEnvironment
        $baseAssets = Assert-CompactBaseAssets -BaseAssetsRoot $BaseAssetsRoot -BaseReport $BaseReport -PlanBase $PlanBase
        Assert-True ([string]$BaseReport.base_version -ceq $BaseVersion) 'The base authentication report is for a different base version.'
        Reset-CompactDisposableProfile
        $null = Start-CompactLoopback -Contract $script:CompactContract

        Invoke-SilentInstaller $baseAssets.setup "compact base installer $BaseVersion"
        Assert-InstalledVersion $BaseVersion 'compact base installer'
        Resolve-CompactPaths
        $defaultRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Clipper')).TrimEnd('\')
        Assert-True (([IO.Path]::GetFullPath($script:CompactTxnRoot).TrimEnd('\')) -ieq $defaultRoot) 'The launcher state root is not the app default.'
        Assert-PayloadParity $baseAssets.manifest $script:CompactInstallDir 'compact base install'
        Assert-True (Test-Path -LiteralPath (Get-CompactLauncherExe) -PathType Leaf) 'The compact base did not provision the stable launcher.'

        Invoke-CompactApplyRelaunch -Contract $script:CompactContract
        Invoke-CompactForcedFallback -Contract $script:CompactContract -BaseAssets $baseAssets

        $script:Checks['compact_runtime'] = (
            $script:Checks['compact_apply_relaunch'] -eq $true -and
            $script:Checks['automatic_full_fallback'] -eq $true -and
            $script:Checks['fallback_once'] -eq $true -and
            $script:Checks['fallback_no_manual_restart'] -eq $true
        )
    }
    catch {
        Add-QaFailure ('Compact runtime proof failed: ' + $_.Exception.Message)
    }
    finally {
        foreach ($watcher in @($script:CompactWatchers)) {
            try { Stop-CompactWatch -Watch $watcher } catch { }
        }
        Stop-CompactProcesses
        Stop-CompactLoopback
        foreach ($name in @('compact_runtime', 'compact_apply_relaunch', 'automatic_full_fallback', 'fallback_once', 'fallback_no_manual_restart')) {
            if ($script:Checks[$name] -ne $true) { $script:Checks[$name] = $false }
        }
        $script:CompactEvidence.finished = (Get-Date).ToUniversalTime().ToString('o')
        try { $script:CompactEvidence | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $script:ResolvedOutDir 'compact-runtime-evidence.json') -Encoding utf8NoBOM } catch { }
    }
}
