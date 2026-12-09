#requires -Version 7.0
<#
  Clipper 0.9.8 -> 0.9.10 launcher-sibling refusal acceptance.

  Scenario (public artifacts, disposable GitHub-hosted Windows runner):
    A  Install the exact public 0.9.8 release silently.
    B  Plant user data sentinels, a user backup folder and unrelated files in
       the install root; record app/blocked-folder/user-data/registry/shortcut
       state.
    C  Synthesize a real sibling %LOCALAPPDATA%\Programs\ClipperLauncher folder
       with exe/config placeholders and NO ClipperLauncher.build.json, so it is
       a non-empty, unowned folder.
    D  Invoke the exact public 0.9.10 installer through the v0.9.8 RESTART
       invocation (see fidelity note below). Setup must abort with exit code 4
       before writing anything.
    E  Assert app tree, blocked folder, user data, registry and shortcuts are
       byte-for-byte unchanged; assert 0.9.8 still runs.
    F  Rename ONLY the blocked folder in the runner, retry the same invocation.
       Assert success: 0.9.10 payload + launcher, user data and the renamed
       foreign folder (the backup) intact.

  Helper fidelity
  --------------
  Public 0.9.8 is a windowed PyInstaller build: it has no non-GUI entry point,
  so a headless runner cannot make the frozen app emit its helper. This harness
  therefore transcribes v0.9.8 `src/clipper/update.py::_helper_script` verbatim
  (see helper098.ps1.in), fills the same values `launch_installer` would, writes
  it with a UTF-8 BOM + CRLF and starts Windows PowerShell 5.1 with the same
  flags. The v0.9.10 installer process and its exit code are real. This is a
  faithful transcription, not the frozen app's emitted file.

  The success retry sets relaunch=false (the real helper passes true): a first
  GUI launch on a non-interactive runner is not robust and can legitimately
  rewrite user settings, which would blur the user-data assertion. The relaunch
  leg is not what this test is about; the installed app is exercised with
  --smoke-test instead.

  No token, no host state, no publication. This file refuses to run anywhere but
  the expected repo/ref/runner.
#>
[CmdletBinding()]
param(
    [string]$PinsPath = (Join-Path $PSScriptRoot 'pins.json'),
    [string]$AssetDir = (Join-Path $env:RUNNER_TEMP 'clipper-refusal-assets'),
    [string]$ReleaseRoot = (Join-Path $env:RUNNER_TEMP 'clipper-refusal-accept'),
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
)

$ErrorActionPreference = 'Stop'

$script:Results = [System.Collections.Generic.List[object]]::new()
$script:Fail = 0

function Now { (Get-Date).ToString('HH:mm:ss.fff') }
function Write-Log {
    param([string]$Message)
    $line = "$(Now) $Message"
    Add-Content -LiteralPath $script:LogPath -Value $line -Encoding utf8
    Write-Host $line
}
function Add-Check {
    param([string]$Name, [bool]$Ok, [string]$Detail = '')
    $script:Results.Add([ordered]@{ check = $Name; ok = $Ok; detail = $Detail })
    if (-not $Ok) { $script:Fail++ }
    Write-Log ("CHECK {0} = {1}{2}" -f $Name, $(if ($Ok) { 'PASS' } else { 'FAIL' }), $(if ($Detail) { " :: $Detail" } else { '' }))
}
function Invoke-Check {
    param([string]$Name, [scriptblock]$Body)
    try { $v = & $Body; Add-Check $Name ([bool]$v) '' }
    catch { Add-Check $Name $false $_.Exception.Message }
}
function Get-Sha256 { param([string]$Path) (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Get-RegValue {
    param([string]$Key, [string]$Name)
    try {
        $item = Get-ItemProperty -LiteralPath $Key -ErrorAction Stop
        if ([string]::IsNullOrWhiteSpace($Name)) { return $item.'(default)' }
        return $item.$Name
    } catch { return $null }
}
function ConvertTo-PsLiteral {
    param([string]$Value)
    "'" + $Value.Replace("'", "''") + "'"
}

function Invoke-Exe {
    param([string]$Exe, [string[]]$ArgList, [string]$Tag, [int]$TimeoutSec = 1200)
    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $Exe
    $psi.Arguments = ($ArgList -join ' ')
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $psi.WorkingDirectory = $script:Work
    $p = [System.Diagnostics.Process]::Start($psi)
    $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutSec * 1000)) {
        try { $p.Kill($true) } catch { }
        Write-Log "$Tag TIMEOUT ${TimeoutSec}s"
        return 'timeout'
    }
    $p.WaitForExit(); $null = $o.Result; $null = $e.Result
    Set-Content -LiteralPath (Join-Path $script:Evidence "$Tag.out.txt") -Value $o.Result -Encoding utf8
    Set-Content -LiteralPath (Join-Path $script:Evidence "$Tag.err.txt") -Value $e.Result -Encoding utf8
    Write-Log "$Tag exit=$($p.ExitCode) pid=$($p.Id)"
    return $p.ExitCode
}

# ---------------------------------------------------------------------
# Tree / registry / shortcut snapshots
# ---------------------------------------------------------------------
function Test-ExcludedRel {
    param([string]$Rel, [string[]]$Exclude)
    foreach ($x in @($Exclude)) {
        if ([string]::IsNullOrWhiteSpace($x)) { continue }
        if ($Rel.Equals($x, [StringComparison]::OrdinalIgnoreCase)) { return $true }
        if ($Rel.StartsWith($x + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}
function Get-TreeSnapshot {
    param([string]$Root, [string[]]$Exclude = @())
    $items = [System.Collections.Generic.List[object]]::new()
    if (-not (Test-Path -LiteralPath $Root)) { return @() }
    $rootFull = (Get-Item -LiteralPath $Root).FullName
    Get-ChildItem -LiteralPath $Root -Recurse -Force | ForEach-Object {
        $rel = $_.FullName.Substring($rootFull.Length + 1)
        if (Test-ExcludedRel $rel $Exclude) { return }
        if ($_.PSIsContainer) {
            $items.Add([ordered]@{ path = $rel; type = 'dir' })
        } else {
            $items.Add([ordered]@{
                    path = $rel; type = 'file'; bytes = $_.Length
                    sha256 = (Get-Sha256 $_.FullName); mtime_utc = $_.LastWriteTimeUtc.ToString('o')
                })
        }
    }
    return @($items | Sort-Object { $_.path })
}
function Compare-Snapshots {
    param($Before, $After)
    $b = @{}; foreach ($x in @($Before)) { $b[[string]$x.path] = $x }
    $a = @{}; foreach ($x in @($After)) { $a[[string]$x.path] = $x }
    $added = @($a.Keys | Where-Object { -not $b.ContainsKey($_) } | Sort-Object)
    $removed = @($b.Keys | Where-Object { -not $a.ContainsKey($_) } | Sort-Object)
    $changed = [System.Collections.Generic.List[string]]::new()
    foreach ($k in @($b.Keys)) {
        if (-not $a.ContainsKey($k)) { continue }
        $x = $b[$k]; $y = $a[$k]
        if ($x.type -ne $y.type -or $x.bytes -ne $y.bytes -or $x.sha256 -ne $y.sha256 -or $x.mtime_utc -ne $y.mtime_utc) {
            $changed.Add($k)
        }
    }
    [pscustomobject]@{
        Equal = ($added.Count -eq 0 -and $removed.Count -eq 0 -and $changed.Count -eq 0)
        Added = $added; Removed = $removed; Changed = @($changed | Sort-Object)
    }
}
function Save-Snapshot {
    param([string]$Path, $Data)
    $json = ConvertTo-Json -InputObject @($Data) -Depth 6
    Set-Content -LiteralPath $Path -Value $json -Encoding utf8
}
function Save-TextEvidence {
    param([string]$Path, [string]$Text)
    Set-Content -LiteralPath $Path -Value $Text -Encoding utf8
}

function Get-RegView {
    $keys = @($script:PrimaryKey, $script:UninstallKey, $script:AppPathKey)
    $out = [System.Collections.Generic.List[string]]::new()
    foreach ($k in $keys) {
        if (-not (Test-Path -LiteralPath $k)) { $out.Add("$k|ABSENT"); continue }
        $item = Get-Item -LiteralPath $k
        $names = @($item.GetValueNames()) | Sort-Object
        foreach ($n in $names) {
            $v = $item.GetValue($n, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            $kind = $item.GetValueKind($n).ToString()
            $out.Add("$k|$n|$kind|$v")
        }
        foreach ($sub in @(Get-ChildItem -LiteralPath $k -ErrorAction SilentlyContinue | Sort-Object Name)) {
            $out.Add("$k|SUBKEY|$($sub.PSChildName)")
        }
    }
    return ($out -join "`n")
}

function Get-ShortcutView {
    $ws = New-Object -ComObject WScript.Shell
    $out = [System.Collections.Generic.List[string]]::new()
    foreach ($lnk in @($script:DeskLnk, $script:StartLnk)) {
        if (-not (Test-Path -LiteralPath $lnk)) { $out.Add("$lnk|ABSENT"); continue }
        $sc = $ws.CreateShortcut($lnk)
        $out.Add("$lnk|sha256=$(Get-Sha256 $lnk)|target=$($sc.TargetPath)|args=$($sc.Arguments)")
    }
    return ($out -join "`n")
}

# ---------------------------------------------------------------------
# v0.9.8 helper transcription
# ---------------------------------------------------------------------
function New-Helper098 {
    param([bool]$Relaunch, [int]$Attempt)
    if (-not (Test-Path -LiteralPath $script:TemplatePath)) { throw "helper template missing: $($script:TemplatePath)" }
    $text = Get-Content -LiteralPath $script:TemplatePath -Raw

    $relaunchBlock = ''
    if ($Relaunch) {
        $relaunchBlock = @(
            "`$exe = $(ConvertTo-PsLiteral (Join-Path $script:InstDir 'Clipper.exe'))"
            "if (Test-Path -LiteralPath `$exe) { Start-Process -FilePath `$exe }"
        ) -join "`r`n"
    }

    $map = [ordered]@{
        '@@LOG@@' = ConvertTo-PsLiteral (Join-Path $script:DataDir 'update.log')
        '@@STATUS@@' = ConvertTo-PsLiteral (Join-Path $script:DataDir 'update-result.json')
        '@@STATUS_KEY@@' = ConvertTo-PsLiteral '0.9.10:v0.9.10'
        '@@ATTEMPT@@' = [string]$Attempt
        '@@INSTALLER_DIR@@' = ConvertTo-PsLiteral $script:CacheDir
        '@@KEEP@@' = '$true'
        '@@EXPECTED_SHA@@' = ConvertTo-PsLiteral ([string]$script:Cand.installer.sha256)
        '@@INSTALL_DIR@@' = ConvertTo-PsLiteral $script:InstDir.TrimEnd('\')
        '@@WAIT_PID@@' = '0'
        '@@INSTALLER@@' = ConvertTo-PsLiteral $script:CacheInstaller
        '@@RELAUNCH_BLOCK@@' = $relaunchBlock
    }
    foreach ($k in $map.Keys) { $text = $text.Replace($k, [string]$map[$k]) }
    if ($text -match '@@[A-Z_]+@@') { throw "unreplaced helper token(s): $(([regex]::Matches($text, '@@[A-Z_]+@@') | ForEach-Object { $_.Value }) -join ',')" }

    $helperDir = Join-Path $env:TEMP ("clipper-helper-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force -Path $helperDir | Out-Null
    $helperPath = Join-Path $helperDir 'install.ps1'
    $normalized = ($text -replace "`r?`n", "`r`n")
    [System.IO.File]::WriteAllText($helperPath, $normalized, (New-Object System.Text.UTF8Encoding($true)))
    [pscustomobject]@{ Dir = $helperDir; Script = $helperPath; Text = $normalized }
}

function Invoke-Helper098 {
    param([pscustomobject]$Helper, [string]$Tag, [int]$TimeoutSec = 1500)
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if (-not (Test-Path -LiteralPath $powershell)) { throw "Windows PowerShell 5.1 not found at $powershell" }
    $psArgs = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', $Helper.Script)
    $p = Start-Process -FilePath $powershell -ArgumentList $psArgs -PassThru -WindowStyle Hidden
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while (-not $p.HasExited -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
    if (-not $p.HasExited) {
        & "$env:SystemRoot\System32\taskkill.exe" /F /T /PID $p.Id | Out-Null
        Write-Log "$Tag TIMEOUT ${TimeoutSec}s"
        return [pscustomobject]@{ Tag = $Tag; ExitCode = 'timeout'; HelperDirGone = (-not (Test-Path -LiteralPath $Helper.Dir)) }
    }
    $p.Refresh()
    $exit = $p.ExitCode
    $gone = -not (Test-Path -LiteralPath $Helper.Dir)
    Add-Content -LiteralPath $script:LogPath -Value "$(Now) $Tag helper exit=$exit helper_dir_gone=$gone" -Encoding utf8
    Write-Host "$Tag helper exit=$exit helper_dir_gone=$gone"
    [pscustomobject]@{ Tag = $Tag; ExitCode = $exit; HelperDirGone = $gone }
}

function Wait-ForVersion {
    param([string]$Version, [int]$Seconds)
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if ((Get-RegValue $script:PrimaryKey 'Version') -eq $Version) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return ((Get-RegValue $script:PrimaryKey 'Version') -eq $Version)
}

function Get-PayloadParity {
    param([string]$ManifestPath, [string]$InstallDir, [string[]]$AllowExtra)
    $man = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
    $seen = @{}; $missing = [System.Collections.Generic.List[string]]::new(); $corrupt = [System.Collections.Generic.List[string]]::new()
    foreach ($f in @($man.files)) {
        $rel = ([string]$f.path) -replace '/', '\'
        $seen[$rel.ToLowerInvariant()] = $true
        $full = Join-Path $InstallDir $rel
        if (-not (Test-Path -LiteralPath $full)) { $missing.Add($rel); continue }
        $wantSize = [int64]$f.size
        if ($null -eq $f.size) { $wantSize = [int64]$f.bytes }
        if ((Get-Item -LiteralPath $full).Length -ne $wantSize) { $corrupt.Add($rel); continue }
        if ((Get-Sha256 $full) -ne ([string]$f.sha256).ToLowerInvariant()) { $corrupt.Add($rel) }
    }
    $extras = [System.Collections.Generic.List[string]]::new()
    if (Test-Path -LiteralPath $InstallDir) {
        Get-ChildItem -LiteralPath $InstallDir -Recurse -File -Force | ForEach-Object {
            $rel = $_.FullName.Substring($InstallDir.Length + 1)
            if (-not $seen.ContainsKey($rel.ToLowerInvariant()) -and ($AllowExtra -notcontains $rel)) { $extras.Add($rel) }
        }
    }
    [pscustomobject]@{ FileCount = @($man.files).Count; Missing = @($missing); Corrupt = @($corrupt); Extras = @($extras) }
}

# =====================================================================
# Layout
# =====================================================================
$script:Work = $ReleaseRoot
$script:Evidence = Join-Path $ReleaseRoot 'evidence'
$script:LogPath = Join-Path $ReleaseRoot 'accept.log'
$script:SummaryPath = Join-Path $ReleaseRoot 'accept-summary.json'
$script:TemplatePath = Join-Path $PSScriptRoot 'helper098.ps1.in'
New-Item -ItemType Directory -Force -Path $script:Evidence | Out-Null

$script:LocalPrograms = Join-Path $env:LOCALAPPDATA 'Programs'
$script:InstDir = Join-Path $script:LocalPrograms 'Clipper'
$script:SiblingDir = Join-Path $script:LocalPrograms 'ClipperLauncher'
$script:DataDir = Join-Path $env:LOCALAPPDATA 'Clipper'
$script:CacheDir = Join-Path $script:DataDir 'updates\0.9.10'
$script:CacheInstaller = Join-Path $script:CacheDir 'ClipperSetup-0.9.10.exe'
$script:DeskLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Clipper.lnk'
$script:StartLnk = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Clipper.lnk'
$script:PrimaryKey = 'HKCU:\Software\Clipper'
$script:UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper'
$script:AppPathKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe'

Write-Log "acceptance start pid=$PID host=$env:COMPUTERNAME user=$env:USERNAME"
Write-Log "RUNNER_TEMP=$env:RUNNER_TEMP work=$script:Work"

$summary = [ordered]@{}
$helperRefusal = $null; $helperRetry = $null
$refusalStatus = $null; $retryStatus = $null
$installerExit = $null
$backupName = ''; $backupDir = ''
$snapAppBefore = @(); $snapBlockedBefore = @(); $snapDataBefore = @()
$regBefore = ''; $lnkBefore = ''

try {
    # =================================================================
    # 1. Route + environment guards
    # =================================================================
    $pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
    $exp = $pins.expected
    $base = $pins.baseline
    $cand = $pins.candidate
    $script:Cand = $cand

    function Guard { param([string]$Name, [scriptblock]$Test, [string]$Detail = '')
        try { $ok = [bool](& $Test) }
        catch { $ok = $false; $Detail = "$Detail | eval error: $($_.Exception.Message)" }
        Add-Check "G_$Name" $ok $Detail
    }

    Guard 'github_actions' { $env:GITHUB_ACTIONS -eq 'true' } "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
    Guard 'runner_environment' { $env:RUNNER_ENVIRONMENT -eq 'github-hosted' } "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
    Guard 'repository' { $env:GITHUB_REPOSITORY -eq $exp.repository } "GITHUB_REPOSITORY=$env:GITHUB_REPOSITORY"
    Guard 'ref' { $env:GITHUB_REF -eq $exp.ref } "GITHUB_REF=$env:GITHUB_REF"
    Guard 'runner_temp' { -not [string]::IsNullOrWhiteSpace($env:RUNNER_TEMP) } "RUNNER_TEMP=$env:RUNNER_TEMP"
    Guard 'work_under_temp' {
        $t = [string]$env:RUNNER_TEMP
        if ([string]::IsNullOrWhiteSpace($t)) { return $false }
        $w = [IO.Path]::GetFullPath($script:Work)
        $r = [IO.Path]::GetFullPath($t)
        $w.StartsWith($r, [StringComparison]::OrdinalIgnoreCase)
    } "work=$script:Work"
    Guard 'no_token_in_test' {
        [string]::IsNullOrWhiteSpace($env:GITHUB_TOKEN) -and [string]::IsNullOrWhiteSpace($env:GH_TOKEN)
    } 'acceptance step must not carry a token'

    Guard 'source_tag_commit' {
        $p = Join-Path $RepoRoot '.git'
        if (-not (Test-Path -LiteralPath $p)) { return $false }
        ((& git -C $RepoRoot rev-parse "v0.9.10^{commit}" 2>$null).Trim() -eq [string]$exp.source_commit)
    } "want $($exp.source_commit)"
    Guard 'source_version' {
        $init = Get-Content -LiteralPath (Join-Path $RepoRoot 'src\clipper\__init__.py') -Raw
        $init -match '__version__\s*=\s*"([^"]+)"' -and $Matches[1] -eq [string]$exp.source_version
    } "want $($exp.source_version)"
    Guard 'source_nsi_refusal' {
        $nsi = Get-Content -LiteralPath (Join-Path $RepoRoot 'packaging\clipper.nsi') -Raw
        $nsi -match 'SetErrorLevel 4' -and
        $nsi -match 'IfFileExists "\$\{PATH\}\\ClipperLauncher\.build\.json"' -and
        $nsi -match 'Function CheckLauncherTarget'
    } 'v0.9.10 launcher ownership/refusal source markers'

    Guard 'pristine_install_dir' { -not (Test-Path -LiteralPath $script:InstDir) }
    Guard 'pristine_launcher' { -not (Test-Path -LiteralPath $script:SiblingDir) }
    Guard 'pristine_data_dir' { -not (Test-Path -LiteralPath $script:DataDir) }
    Guard 'pristine_primary_key' { -not (Test-Path -LiteralPath $script:PrimaryKey) }
    Guard 'pristine_uninst_key' { -not (Test-Path -LiteralPath $script:UninstallKey) }
    Guard 'pristine_apppath_key' { -not (Test-Path -LiteralPath $script:AppPathKey) }
    Guard 'pristine_shortcuts' { -not (Test-Path -LiteralPath $script:DeskLnk) -and -not (Test-Path -LiteralPath $script:StartLnk) }
    Guard 'no_clipper_process' { @(Get-Process -Name 'Clipper', 'ClipperLauncher' -ErrorAction SilentlyContinue).Count -eq 0 }

    if ($script:Fail -gt 0) {
        Write-Log 'REFUSED: guard failed; no asset used, no installer run.'
        $summary = [ordered]@{ ok = $false; refused = $true; stage = 'guard'; checks = $script:Results }
        $summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $script:SummaryPath -Encoding utf8
        exit 1
    }
    Write-Log 'GUARDS OK: github-hosted, expected repo/ref, v0.9.10 source, dedicated temp, pristine image, no token'

    # =================================================================
    # 2. Re-verify every input byte locally (defense in depth)
    # =================================================================
    $handoffPath = Join-Path $AssetDir 'input-assets.json'
    Add-Check 'D_asset_dir_present' (Test-Path -LiteralPath $AssetDir) "asset_dir=$AssetDir"
    Add-Check 'D_handoff_present' (Test-Path -LiteralPath $handoffPath) 'fetch-assets.ps1 handoff'
    if (Test-Path -LiteralPath $handoffPath) {
        Copy-Item -LiteralPath $handoffPath -Destination (Join-Path $script:Evidence 'input-assets.json') -Force
    }

    $inputMap = [ordered]@{
        'baseline_installer' = @{ item = $base.installer; tag = $base.tag }
        'baseline_checksums' = @{ item = $base.checksums; tag = $base.tag }
        'candidate_installer' = @{ item = $cand.installer; tag = $cand.tag }
        'candidate_manifest' = @{ item = $cand.manifest; tag = $cand.tag }
        'candidate_checksums' = @{ item = $cand.checksums; tag = $cand.tag }
        'candidate_signature' = @{ item = $cand.signature; tag = $cand.tag }
    }
    foreach ($k in $inputMap.Keys) {
        $m = $inputMap[$k]
        $p = Join-Path $AssetDir ([string]$m.item.name)
        Invoke-Check "P_$k" {
            if (-not (Test-Path -LiteralPath $p)) { return $false }
            $sizeOk = (Get-Item -LiteralPath $p).Length -eq [int64]$m.item.bytes
            $sizeOk -and ((Get-Sha256 $p) -eq ([string]$m.item.sha256).ToLowerInvariant())
        }
    }

    $sumPath = Join-Path $AssetDir ([string]$cand.checksums.name)
    $baseSumPath = Join-Path $AssetDir ([string]$base.checksums.name)
    Invoke-Check 'P_base_checksums_list_installer' {
        (Get-Content -LiteralPath $baseSumPath -Raw) -match [regex]::Escape([string]$base.installer.sha256)
    }
    Invoke-Check 'P_cand_checksums_list_installer' {
        (Get-Content -LiteralPath $sumPath -Raw) -match [regex]::Escape([string]$cand.installer.sha256)
    }
    Invoke-Check 'P_cand_checksums_list_manifest' {
        (Get-Content -LiteralPath $sumPath -Raw) -match [regex]::Escape([string]$cand.manifest.sha256)
    }

    $sigPath = Join-Path $AssetDir ([string]$cand.signature.name)
    $verifier = Join-Path $PSScriptRoot 'verify-signature.py'
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    $pyArgs = @()
    if (-not $py) {
        $pyLauncher = (Get-Command py -ErrorAction SilentlyContinue).Source
        if ($pyLauncher) { $py = $pyLauncher; $pyArgs = @('-3') }
    }
    $sigOk = $false
    if ($py -and (Test-Path -LiteralPath $sigPath)) {
        $sigOut = & $py @pyArgs $verifier $sumPath $sigPath $RepoRoot 2>&1
        Write-Log "signature verifier: $($sigOut -join ' | ')"
        $sigOk = ($LASTEXITCODE -eq 0) -and (($sigOut -join "`n") -match 'signature_ok=True') -and
                 (($sigOut -join "`n") -match [regex]::Escape([string]$pins.pinned_public_key))
    }
    Add-Check 'P_signature_verified' $sigOk 'detached Ed25519 over SHA256SUMS-0.9.10.txt with pinned key'

    Invoke-Check 'P_manifest_shape' {
        $m = Get-Content -LiteralPath (Join-Path $AssetDir ([string]$cand.manifest.name)) -Raw | ConvertFrom-Json
        $m.version -eq [string]$cand.version -and @($m.files).Count -gt 1000 -and [int64]$m.total_bytes -gt 0
    }
    foreach ($slot in 'baseline', 'candidate') {
        $authPath = Join-Path $AssetDir ([string]$pins.$slot.installer.name)
        Invoke-Check "P_${slot}_authenticode" {
            (Get-AuthenticodeSignature -LiteralPath $authPath).Status.ToString() -eq [string]$pins.$slot.authenticode
        }
    }

    if ($script:Fail -gt 0) {
        Write-Log "REFUSED: $($script:Fail) input/precondition check(s) failed; no installer run."
        $summary = [ordered]@{ ok = $false; refused = $true; stage = 'preflight'; checks = $script:Results }
        $summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $script:SummaryPath -Encoding utf8
        exit 1
    }

    $baseInstaller = Join-Path $AssetDir ([string]$base.installer.name)
    $candInstaller = Join-Path $AssetDir ([string]$cand.installer.name)
    $candManifest = Join-Path $AssetDir ([string]$cand.manifest.name)
    $baseVer = [string]$base.version
    $candVer = [string]$cand.version
    $candCommit = [string]$cand.commit

    # =================================================================
    # 3. Baseline 0.9.8 install
    # =================================================================
    $rcBase = Invoke-Exe $baseInstaller @('/S') 'a1-install-098' 1500
    $null = Wait-ForVersion $baseVer 180
    $v1 = Get-RegValue $script:PrimaryKey 'Version'; $arp1 = Get-RegValue $script:UninstallKey 'DisplayVersion'
    $exe1 = if (Test-Path (Join-Path $script:InstDir 'Clipper.exe')) { (Get-Item (Join-Path $script:InstDir 'Clipper.exe')).VersionInfo.ProductVersion } else { $null }
    Write-Log "0.9.8 installed rc=$rcBase primary=$v1 arp=$arp1 exe=$exe1"
    Add-Check 'A1_install_exit_0' ($rcBase -eq 0)
    Add-Check 'A1_version' ($v1 -eq $baseVer -and $arp1 -eq $baseVer -and $exe1 -eq $baseVer) "primary=$v1 arp=$arp1 exe=$exe1"
    Add-Check 'A1_exe_present' (Test-Path -LiteralPath (Join-Path $script:InstDir 'Clipper.exe'))
    Add-Check 'A1_uninstaller_present' (Test-Path -LiteralPath (Join-Path $script:InstDir 'Uninstall.exe'))
    Add-Check 'A1_no_launcher_yet' (-not (Test-Path -LiteralPath $script:SiblingDir))
    Add-Check 'A1_no_update_cache_yet' (-not (Test-Path -LiteralPath $script:CacheDir))
    Add-Check 'A1_shortcuts' ((Test-Path -LiteralPath $script:DeskLnk) -and (Test-Path -LiteralPath $script:StartLnk))

    $smoke1 = Invoke-Exe (Join-Path $script:InstDir 'Clipper.exe') @('--smoke-test') 'a1-smoke-098' 300
    Add-Check 'A1_smoke_098' ($smoke1 -eq 0)

    # =================================================================
    # 4. Plant user data, user backup and unrelated install-root files
    # =================================================================
    New-Item -ItemType Directory -Force -Path `
        (Join-Path $script:InstDir 'bin'), `
        (Join-Path $script:InstDir 'licenses'), `
        (Join-Path $script:DataDir 'library\previews'), `
        (Join-Path $script:DataDir 'backups\user-backup-2026'), `
        (Join-Path $script:DataDir 'exports') | Out-Null

    Set-Content -LiteralPath (Join-Path $script:InstDir 'keep-me.txt') -Value 'sentinel-root' -Encoding utf8
    Set-Content -LiteralPath (Join-Path $script:InstDir 'bin\user-tool.txt') -Value 'sentinel-bin' -Encoding utf8
    Set-Content -LiteralPath (Join-Path $script:InstDir 'licenses\user-note.txt') -Value 'sentinel-lic' -Encoding utf8

    $lib = [ordered]@{
        schema = 1
        scans  = @([ordered]@{
                scan_id = 'sentinel-scan-0001'; created_at = '2026-12-01T10:00:00'; updated_at = '2026-12-01T10:00:00'
                input = 'C:\acceptance\neutral.mp4'
                summary = [ordered]@{ files = 1; clips = 1; kept = 1; settings = [ordered]@{} }
                files = @([ordered]@{
                        path = 'C:\acceptance\neutral.mp4'; name = 'neutral.mp4'
                        info = [ordered]@{ path = 'C:\acceptance\neutral.mp4'; duration = 10.0; width = 640; height = 360; fps = 30.0; has_audio = $false; video_codec = 'h264'; audio_codec = 'none'; size_bytes = 1024 }
                        clips = @([ordered]@{ start = 1.0; end = 5.0; duration = 4.0; peak = 3.0; score = 0.5; audio_score = 0.0; visual_score = 0.5; reason = 'Neutral sentinel clip'; id = 'sentinel-clip-0001'; keep = $true; note = 'sentinel'; tags = @('sentinel'); evidence = [ordered]@{}; exports = @() })
                        warnings = @(); clip_count = 1; error = $null; previews = @()
                    })
            })
    }
    $lib | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $script:DataDir 'library\library.json') -Encoding utf8
    '{"schema":1,"paused":false,"idle_only":true,"folders":[],"jobs":[],"seen":{}}' |
        Set-Content -LiteralPath (Join-Path $script:DataDir 'workflow.json') -Encoding utf8
    "; neutral settings sentinel`r`n" | Set-Content -LiteralPath (Join-Path $script:DataDir 'settings.ini') -Encoding utf8
    'neutral-preview' | Set-Content -LiteralPath (Join-Path $script:DataDir 'library\previews\sentinel.jpg') -Encoding ascii
    'user backup notes - keep me' | Set-Content -LiteralPath (Join-Path $script:DataDir 'backups\user-backup-2026\notes.txt') -Encoding utf8
    [System.IO.File]::WriteAllBytes((Join-Path $script:DataDir 'backups\user-backup-2026\export.bin'), [byte[]](0..255))
    'user-export-sentinel' | Set-Content -LiteralPath (Join-Path $script:DataDir 'exports\sentinel.txt') -Encoding utf8

    $rootSentinelHashes = @{}
    foreach ($rel in 'keep-me.txt', 'bin\user-tool.txt', 'licenses\user-note.txt') {
        $rootSentinelHashes[$rel] = Get-Sha256 (Join-Path $script:InstDir $rel)
    }
    Write-Log "planted root sentinels=$($rootSentinelHashes.Count) data=$script:DataDir"

    # =================================================================
    # 5. Synthesize the foreign sibling launcher folder
    # =================================================================
    New-Item -ItemType Directory -Force -Path `
        $script:SiblingDir, `
        (Join-Path $script:SiblingDir '_internal\runtime'), `
        (Join-Path $script:SiblingDir 'config') | Out-Null
    Set-Content -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.exe') -Value 'MZ-placeholder-not-a-real-executable' -Encoding ascii
    ([ordered]@{
            schema = 1; foreign = $true; note = 'QA placeholder - not a Clipper launcher'
            install_dir = $script:InstDir; owner = 'runner-foreign-folder'
        } | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath (Join-Path $script:SiblingDir 'launcher.json') -Encoding utf8
    Set-Content -LiteralPath (Join-Path $script:SiblingDir '_internal\runtime\python.placeholder') -Value 'foreign-runtime-sentinel' -Encoding utf8
    Set-Content -LiteralPath (Join-Path $script:SiblingDir 'config\user-secret.cfg') -Value 'foreign-config-sentinel' -Encoding utf8
    Set-Content -LiteralPath (Join-Path $script:SiblingDir 'user-notes.txt') -Value 'foreign-notes-sentinel' -Encoding utf8

    Add-Check 'B_blocked_folder_nonempty' (@(Get-ChildItem -LiteralPath $script:SiblingDir -Recurse -Force -File).Count -ge 4)
    Add-Check 'B_blocked_exe_placeholder' (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.exe'))
    Add-Check 'B_blocked_config_placeholder' (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'launcher.json'))
    Add-Check 'B_blocked_build_json_absent' (-not (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.build.json')))

    # =================================================================
    # 6. Before-refusal state
    # =================================================================
    $snapAppBefore = Get-TreeSnapshot $script:InstDir
    $snapBlockedBefore = Get-TreeSnapshot $script:SiblingDir
    $snapDataBefore = Get-TreeSnapshot $script:DataDir -Exclude @('updates', 'update.log', 'update-result.json')
    $regBefore = Get-RegView
    $lnkBefore = Get-ShortcutView
    Save-Snapshot (Join-Path $script:Evidence 'before-app-tree.json') $snapAppBefore
    Save-Snapshot (Join-Path $script:Evidence 'before-blocked-tree.json') $snapBlockedBefore
    Save-Snapshot (Join-Path $script:Evidence 'before-user-data-tree.json') $snapDataBefore
    Save-TextEvidence (Join-Path $script:Evidence 'before-registry.txt') $regBefore
    Save-TextEvidence (Join-Path $script:Evidence 'before-shortcuts.txt') $lnkBefore
    Write-Log "snapshot app_files=$($snapAppBefore.Count) blocked=$($snapBlockedBefore.Count) user_data=$($snapDataBefore.Count)"

    # =================================================================
    # 7. Stage the exact 0.9.10 installer in the 0.9.8 update cache
    # =================================================================
    New-Item -ItemType Directory -Force -Path $script:CacheDir | Out-Null
    Copy-Item -LiteralPath $candInstaller -Destination $script:CacheInstaller -Force
    Add-Check 'C_cache_copy_pinned' ((Get-Sha256 $script:CacheInstaller) -eq ([string]$cand.installer.sha256))

    # Sanity: the transcribed helper still carries the critical v0.9.8 lines.
    $templateCheck = New-Helper098 -Relaunch $true -Attempt 1
    $templateText = $templateCheck.Text
    Remove-Item -LiteralPath $templateCheck.Dir -Recurse -Force -ErrorAction SilentlyContinue
    Add-Check 'H_template_slash_s' ($templateText.Contains("Start-Process -FilePath `$installer -ArgumentList '/S'"))
    Add-Check 'H_template_failure_exit_91' ($templateText.Contains("Fail-Update 'installer-failed'"))
    Add-Check 'H_template_redigest' ($templateText.Contains('Test-InstallerDigest'))

    # =================================================================
    # 8. First invocation: 0.9.8 restart-equivalent, must refuse with 4
    # =================================================================
    $helperRefusal = New-Helper098 -Relaunch $true -Attempt 1
    Copy-Item -LiteralPath $helperRefusal.Script -Destination (Join-Path $script:Evidence 'helper-refusal.ps1') -Force
    $run1 = Invoke-Helper098 -Helper $helperRefusal -Tag 'refusal' -TimeoutSec 1500
    $helperRefusal = [pscustomobject]@{ ExitCode = $run1.ExitCode; HelperDirGone = $run1.HelperDirGone }

    $statusPath = Join-Path $script:DataDir 'update-result.json'
    if (Test-Path -LiteralPath $statusPath) {
        Copy-Item -LiteralPath $statusPath -Destination (Join-Path $script:Evidence 'update-result-refusal.json') -Force
        try { $refusalStatus = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json } catch { $refusalStatus = $null }
    }
    if (Test-Path -LiteralPath (Join-Path $script:DataDir 'update.log')) {
        Copy-Item -LiteralPath (Join-Path $script:DataDir 'update.log') -Destination (Join-Path $script:Evidence 'update-refusal.log') -Force
    }

    Add-Check 'R_helper_exit_91' ($run1.ExitCode -eq 91) "exit=$($run1.ExitCode)"
    Add-Check 'R_helper_dir_removed' ([bool]$run1.HelperDirGone)
    Add-Check 'R_outcome_installer_failed' ($refusalStatus -and $refusalStatus.outcome -eq 'installer-failed') "outcome=$($refusalStatus.outcome)"
    Add-Check 'R_detail_exit_4' ($refusalStatus -and [string]$refusalStatus.detail -match '^installer failed: 4$') "detail=$($refusalStatus.detail)"
    Add-Check 'R_status_key' ($refusalStatus -and $refusalStatus.key -eq '0.9.10:v0.9.10') "key=$($refusalStatus.key)"
    $installerExit = $null
    if ($refusalStatus -and [string]$refusalStatus.detail -match '^installer failed: (\d+)$') { $installerExit = [int]$Matches[1] }
    Add-Check 'R_installer_exit_4' ($installerExit -eq 4) "parsed installer exit=$installerExit"

    # =================================================================
    # 9. Refusal must leave every observed state unchanged
    # =================================================================
    $snapAppAfter = Get-TreeSnapshot $script:InstDir
    $snapBlockedAfter = Get-TreeSnapshot $script:SiblingDir
    $snapDataAfter = Get-TreeSnapshot $script:DataDir -Exclude @('updates', 'update.log', 'update-result.json')
    $regAfter = Get-RegView
    $lnkAfter = Get-ShortcutView
    Save-Snapshot (Join-Path $script:Evidence 'after-refusal-app-tree.json') $snapAppAfter
    Save-Snapshot (Join-Path $script:Evidence 'after-refusal-blocked-tree.json') $snapBlockedAfter
    Save-Snapshot (Join-Path $script:Evidence 'after-refusal-user-data-tree.json') $snapDataAfter
    Save-TextEvidence (Join-Path $script:Evidence 'after-refusal-registry.txt') $regAfter
    Save-TextEvidence (Join-Path $script:Evidence 'after-refusal-shortcuts.txt') $lnkAfter

    $diffApp = Compare-Snapshots $snapAppBefore $snapAppAfter
    $diffBlocked = Compare-Snapshots $snapBlockedBefore $snapBlockedAfter
    $diffData = Compare-Snapshots $snapDataBefore $snapDataAfter
    function Describe-Diff { param($D) "added=$($D.Added.Count) removed=$($D.Removed.Count) changed=$($D.Changed.Count)" }
    Add-Check 'R_app_tree_unchanged' $diffApp.Equal (Describe-Diff $diffApp)
    Add-Check 'R_blocked_tree_unchanged' $diffBlocked.Equal (Describe-Diff $diffBlocked)
    Add-Check 'R_user_data_unchanged' $diffData.Equal (Describe-Diff $diffData)
    Add-Check 'R_registry_unchanged' ($regBefore -eq $regAfter) 'byte-equal registry view'
    Add-Check 'R_shortcuts_unchanged' ($lnkBefore -eq $lnkAfter) 'file hash + target + args'
    Add-Check 'R_version_still_098' ((Get-RegValue $script:PrimaryKey 'Version') -eq $baseVer)
    Add-Check 'R_launcher_build_json_still_absent' (-not (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.build.json')))
    Add-Check 'R_no_app_process' (@(Get-Process -Name 'Clipper', 'ClipperLauncher' -ErrorAction SilentlyContinue).Count -eq 0)
    Add-Check 'R_cache_installer_unchanged' ((Get-Sha256 $script:CacheInstaller) -eq ([string]$cand.installer.sha256))
    if (-not $diffApp.Equal) { Write-Log "app diff added=$($diffApp.Added -join ',') removed=$($diffApp.Removed -join ',') changed=$($diffApp.Changed -join ',')" }
    if (-not $diffBlocked.Equal) { Write-Log "blocked diff added=$($diffBlocked.Added -join ',') removed=$($diffBlocked.Removed -join ',') changed=$($diffBlocked.Changed -join ',')" }
    if (-not $diffData.Equal) { Write-Log "data diff added=$($diffData.Added -join ',') removed=$($diffData.Removed -join ',') changed=$($diffData.Changed -join ',')" }

    # 0.9.8 is still functional after the refused upgrade.
    $smoke2 = Invoke-Exe (Join-Path $script:InstDir 'Clipper.exe') @('--smoke-test') 'a2-smoke-098-after-refusal' 300
    Add-Check 'R_098_still_smoke_ok' ($smoke2 -eq 0)
    Add-Check 'R_no_resurrected_launcher' (-not (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.build.json')))

    # =================================================================
    # 10. Rename ONLY the blocked folder in the runner
    # =================================================================
    $stamp = (Get-Date).ToString('yyyyMMddHHmmss')
    $backupName = "ClipperLauncher.foreign-backup-$stamp"
    $backupDir = Join-Path $script:LocalPrograms $backupName
    Rename-Item -LiteralPath $script:SiblingDir -NewName $backupName
    Add-Check 'N_original_sibling_removed' (-not (Test-Path -LiteralPath $script:SiblingDir))
    Add-Check 'N_backup_exists' (Test-Path -LiteralPath $backupDir)
    $snapBackupAfterRename = Get-TreeSnapshot $backupDir
    Save-Snapshot (Join-Path $script:Evidence 'backup-after-rename-tree.json') $snapBackupAfterRename
    $diffRename = Compare-Snapshots $snapBlockedBefore $snapBackupAfterRename
    Add-Check 'N_rename_preserved_content' $diffRename.Equal (Describe-Diff $diffRename)

    # =================================================================
    # 11. Retry: same invocation, relaunch disabled for CI determinism
    # =================================================================
    $helperRetry = New-Helper098 -Relaunch $false -Attempt 2
    Copy-Item -LiteralPath $helperRetry.Script -Destination (Join-Path $script:Evidence 'helper-retry.ps1') -Force
    $run2 = Invoke-Helper098 -Helper $helperRetry -Tag 'retry' -TimeoutSec 1800
    $helperRetry = [pscustomobject]@{ ExitCode = $run2.ExitCode; HelperDirGone = $run2.HelperDirGone }
    if (Test-Path -LiteralPath $statusPath) {
        Copy-Item -LiteralPath $statusPath -Destination (Join-Path $script:Evidence 'update-result-retry.json') -Force
        try { $retryStatus = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json } catch { $retryStatus = $null }
    }
    if (Test-Path -LiteralPath (Join-Path $script:DataDir 'update.log')) {
        Copy-Item -LiteralPath (Join-Path $script:DataDir 'update.log') -Destination (Join-Path $script:Evidence 'update-retry.log') -Force
    }
    Add-Check 'S_helper_exit_0' ($run2.ExitCode -eq 0) "exit=$($run2.ExitCode)"
    Add-Check 'S_helper_dir_removed' ([bool]$run2.HelperDirGone)
    Add-Check 'S_outcome_installed' ($retryStatus -and $retryStatus.outcome -eq 'installed') "outcome=$($retryStatus.outcome)"

    $null = Wait-ForVersion $candVer 240
    $v2 = Get-RegValue $script:PrimaryKey 'Version'; $arp2 = Get-RegValue $script:UninstallKey 'DisplayVersion'
    $exe2 = if (Test-Path (Join-Path $script:InstDir 'Clipper.exe')) { (Get-Item (Join-Path $script:InstDir 'Clipper.exe')).VersionInfo.ProductVersion } else { $null }
    $bi2 = if (Test-Path (Join-Path $script:InstDir 'BUILD_INFO.txt')) { Get-Content -LiteralPath (Join-Path $script:InstDir 'BUILD_INFO.txt') -Raw } else { '' }
    Write-Log "0.9.10 installed primary=$v2 arp=$arp2 exe=$exe2"
    Write-Log "BUILD_INFO: $($bi2 -replace "`r?`n", ' | ')"
    Add-Check 'S_version' ($v2 -eq $candVer -and $arp2 -eq $candVer -and $exe2 -eq $candVer) "primary=$v2 arp=$arp2 exe=$exe2"
    Add-Check 'S_buildinfo_commit' ($bi2 -match [regex]::Escape($candCommit))
    Add-Check 'S_buildinfo_version' ($bi2 -match [regex]::Escape($candVer))

    # =================================================================
    # 12. 0.9.10 payload + launcher
    # =================================================================
    $par = Get-PayloadParity $candManifest $script:InstDir @('Uninstall.exe', 'keep-me.txt', 'bin\user-tool.txt', 'licenses\user-note.txt')
    Write-Log "payload parity files=$($par.FileCount) missing=$($par.Missing.Count) corrupt=$($par.Corrupt.Count) extras=$($par.Extras.Count)"
    if ($par.Missing.Count) { Write-Log "  missing: $($par.Missing -join ', ')" }
    if ($par.Corrupt.Count) { Write-Log "  corrupt: $($par.Corrupt -join ', ')" }
    if ($par.Extras.Count) { Write-Log "  extras: $($par.Extras -join ', ')" }
    Add-Check 'S_payload_parity' ($par.Missing.Count -eq 0 -and $par.Corrupt.Count -eq 0 -and $par.Extras.Count -eq 0)

    Add-Check 'S_launcher_exe' (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.exe'))
    Add-Check 'S_launcher_internal' (Test-Path -LiteralPath (Join-Path $script:SiblingDir '_internal'))
    Add-Check 'S_launcher_json' (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'launcher.json'))
    Add-Check 'S_launcher_build_json' (Test-Path -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.build.json'))
    Add-Check 'S_launcher_replaced_placeholder' ((Get-Sha256 (Join-Path $script:SiblingDir 'ClipperLauncher.exe')) -ne (Get-Sha256 (Join-Path $backupDir 'ClipperLauncher.exe')))

    $bj = $null
    try { $bj = Get-Content -LiteralPath (Join-Path $script:SiblingDir 'ClipperLauncher.build.json') -Raw | ConvertFrom-Json } catch { }
    $bjFiles = if ($bj) { @($bj.files) } else { @() }
    Add-Check 'S_build_schema_entry' ($bj -and $bj.schema -eq 1 -and $bj.entry -eq 'ClipperLauncher.exe')
    Add-Check 'S_build_pinned_key' ($bj -and ((@($bj.pinned_public_keys) -join ',') -eq [string]$pins.pinned_public_key))
    Add-Check 'S_build_lists_internal' (($bjFiles | Where-Object { $_.path -like '_internal*' } | Measure-Object).Count -gt 0)
    $bjBad = [System.Collections.Generic.List[string]]::new()
    foreach ($f in $bjFiles) {
        $full = Join-Path $script:SiblingDir (([string]$f.path) -replace '/', '\')
        if (-not (Test-Path -LiteralPath $full)) { $bjBad.Add("missing:$($f.path)"); continue }
        if ((Get-Item -LiteralPath $full).Length -ne [int64]$f.bytes) { $bjBad.Add("size:$($f.path)"); continue }
        if ((Get-Sha256 $full) -ne ([string]$f.sha256).ToLowerInvariant()) { $bjBad.Add("sha:$($f.path)") }
    }
    Write-Log "launcher build.json files=$($bjFiles.Count) bad=$($bjBad.Count)"
    Add-Check 'S_build_all_files_match' ($bjFiles.Count -gt 0 -and $bjBad.Count -eq 0) $(if ($bjBad.Count) { ($bjBad | Select-Object -First 5) -join ', ' } else { '' })

    $lj = $null
    try { $lj = Get-Content -LiteralPath (Join-Path $script:SiblingDir 'launcher.json') -Raw | ConvertFrom-Json } catch { }
    Add-Check 'S_launcher_schema' ($lj -and $lj.schema -eq 1)
    Add-Check 'S_launcher_paths' ($lj -and ([string]$lj.install_dir).ToLowerInvariant() -eq $script:InstDir.ToLowerInvariant() -and -not [string]::IsNullOrWhiteSpace([string]$lj.transaction_root))
    Add-Check 'S_launcher_recovery' ($lj -and $lj.recovery_enabled -eq $true)
    Add-Check 'S_launcher_no_keys' ($lj -and -not ($lj.PSObject.Properties.Name -contains 'public_keys'))

    $ws = New-Object -ComObject WScript.Shell
    $dsc = $ws.CreateShortcut($script:DeskLnk); $ssc = $ws.CreateShortcut($script:StartLnk)
    Write-Log "desktop lnk target=[$($dsc.TargetPath)] args=[$($dsc.Arguments)]"
    Add-Check 'S_desktop_lnk_route' ($dsc.TargetPath.ToLowerInvariant() -eq (Join-Path $script:SiblingDir 'ClipperLauncher.exe').ToLowerInvariant() -and $dsc.Arguments.Trim() -eq 'route')
    Add-Check 'S_startmenu_lnk_route' ($ssc.TargetPath.ToLowerInvariant() -eq (Join-Path $script:SiblingDir 'ClipperLauncher.exe').ToLowerInvariant() -and $ssc.Arguments.Trim() -eq 'route')

    $arpIcon = Get-RegValue $script:UninstallKey 'DisplayIcon'; $arpLoc = Get-RegValue $script:UninstallKey 'InstallLocation'; $arpUn = Get-RegValue $script:UninstallKey 'UninstallString'
    $appPath = Get-RegValue $script:AppPathKey ''
    Add-Check 'S_arp_displayicon' ($arpIcon -and $arpIcon.ToLowerInvariant() -eq (Join-Path $script:InstDir 'Clipper.exe').ToLowerInvariant())
    Add-Check 'S_arp_installlocation' ($arpLoc -and $arpLoc.ToLowerInvariant() -eq $script:InstDir.ToLowerInvariant())
    Add-Check 'S_arp_uninstallstring' ($arpUn -match 'Uninstall\.exe')
    Add-Check 'S_apppaths_is_app_exe' ($appPath -and $appPath.ToLowerInvariant() -eq (Join-Path $script:InstDir 'Clipper.exe').ToLowerInvariant())

    # =================================================================
    # 13. User data and renamed backup must be intact after success
    # =================================================================
    $snapDataSuccess = Get-TreeSnapshot $script:DataDir -Exclude @('updates', 'update.log', 'update-result.json')
    $snapBackupSuccess = Get-TreeSnapshot $backupDir
    Save-Snapshot (Join-Path $script:Evidence 'after-success-user-data-tree.json') $snapDataSuccess
    Save-Snapshot (Join-Path $script:Evidence 'after-success-backup-tree.json') $snapBackupSuccess
    $diffDataS = Compare-Snapshots $snapDataBefore $snapDataSuccess
    $diffBackupS = Compare-Snapshots $snapBlockedBefore $snapBackupSuccess
    Add-Check 'S_user_data_intact' $diffDataS.Equal (Describe-Diff $diffDataS)
    Add-Check 'S_backup_intact' $diffBackupS.Equal (Describe-Diff $diffBackupS)

    $sentOk = $true
    foreach ($rel in $rootSentinelHashes.Keys) {
        $full = Join-Path $script:InstDir $rel
        if (-not (Test-Path -LiteralPath $full)) { $sentOk = $false; continue }
        if ((Get-Sha256 $full) -ne $rootSentinelHashes[$rel]) { $sentOk = $false }
    }
    Add-Check 'S_root_sentinels_intact' $sentOk

    $smoke3 = Invoke-Exe (Join-Path $script:InstDir 'Clipper.exe') @('--smoke-test') 'a3-smoke-0910' 300
    Add-Check 'S_0910_smoke_ok' ($smoke3 -eq 0)
    Add-Check 'S_cache_installer_cleaned' (-not (Test-Path -LiteralPath $script:CacheInstaller))
    Add-Check 'S_no_app_process' (@(Get-Process -Name 'Clipper', 'ClipperLauncher' -ErrorAction SilentlyContinue).Count -eq 0)
}
catch {
    Add-Check 'X_uncaught' $false $_.Exception.Message
    Write-Log "UNCAUGHT: $($_.Exception.Message)"
}

# =====================================================================
# 14. Summary
# =====================================================================
$summary = [ordered]@{
    ok = ($script:Fail -eq 0)
    failures = $script:Fail
    repository = $env:GITHUB_REPOSITORY
    ref = $env:GITHUB_REF
    qa_checkout_sha = $env:GITHUB_SHA
    run_id = $env:GITHUB_RUN_ID
    run_attempt = $env:GITHUB_RUN_ATTEMPT
    workflow = $env:GITHUB_WORKFLOW
    runner = $env:RUNNER_OS
    source = [ordered]@{
        tag = $pins.expected.source_tag
        commit = $pins.expected.source_commit
        version = $pins.expected.source_version
    }
    baseline = [ordered]@{
        version = if ($pins) { [string]$pins.baseline.version } else { '' }
        installer_sha256 = if (Test-Path (Join-Path $AssetDir 'ClipperSetup-0.9.8.exe')) { Get-Sha256 (Join-Path $AssetDir 'ClipperSetup-0.9.8.exe') } else { '' }
        manifest_published = $false
        signature_published = $false
        authenticode = 'NotSigned'
    }
    candidate = [ordered]@{
        version = if ($pins) { [string]$pins.candidate.version } else { '' }
        commit = if ($pins) { [string]$pins.candidate.commit } else { '' }
        installer_sha256 = if (Test-Path (Join-Path $AssetDir 'ClipperSetup-0.9.10.exe')) { Get-Sha256 (Join-Path $AssetDir 'ClipperSetup-0.9.10.exe') } else { '' }
        authenticode = 'NotSigned'
    }
    refusal = [ordered]@{
        helper = $helperRefusal
        status = $refusalStatus
        installer_exit = $installerExit
    }
    retry = [ordered]@{
        helper = $helperRetry
        status = $retryStatus
        renamed_foreign_folder = $backupName
    }
    helper_fidelity = [ordered]@{
        kind = 'transcribed v0.9.8 update._helper_script (no non-GUI entry in frozen 0.9.8)'
        template = 'acceptance/launcher-refusal/helper098.ps1.in'
        refusal_relaunch = $true
        retry_relaunch = $false
        pending_state_synthesized = $false
        installer_process = 'real public 0.9.10 ClipperSetup-0.9.10.exe'
    }
    checks = $script:Results
    limitations = @(
        '0.9.8 publishes no ClipperManifest and no Ed25519 .sig asset: it is pinned by release digest + SHA256SUMS; neither installer is Authenticode-signed.',
        'The frozen 0.9.8 app has no non-GUI update entry, so the helper script is a verbatim transcription started the same way, not a file emitted by the installed app.',
        'The 0.9.8 update-state.json pending record is not synthesized; the helper does not read it and the harness pins/verifies the installer bytes directly.',
        'The success retry disables the helper relaunch leg to keep user-data assertions deterministic on a non-interactive runner; the app is exercised with --smoke-test.',
        'No uninstall, compact-update, GUI or publication behavior is covered by this run.'
    )
}
$summary | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $script:SummaryPath -Encoding utf8
Write-Log "SUMMARY ok=$($summary.ok) failures=$($script:Fail)"
if ($script:Fail -eq 0) { exit 0 } else { exit 1 }
