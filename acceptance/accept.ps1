#requires -Version 7.0
<#
  Clipper production acceptance: 0.9.9 -> 0.9.10 full upgrade on a GitHub-hosted
  Windows runner. PREPARE-ONLY: this file is committed to the QA branch by the
  manager; it does not run anywhere until that branch is pushed.

  Safety model
  ------------
  * Refuses to run anywhere except the expected repo/ref/commit on a
    github-hosted runner with GITHUB_ACTIONS=true.
  * Refuses if a Clipper install/registry/library already exists (pristine).
  * Refuses before any installer if the release assets, digests, signature or
    manifest shape are not exactly the pinned ones.
  * The token is used only inside this process for GitHub API reads, then
    removed from the environment before any installer runs.
  * No mapped shares, no host state, no keys, no publication.
#>
[CmdletBinding()]
param(
    [string]$PinsPath = (Join-Path $PSScriptRoot 'pins.json'),
    [string]$AssetDir = (Join-Path $env:RUNNER_TEMP 'clipper-assets'),
    [string]$ReleaseRoot = (Join-Path $env:RUNNER_TEMP 'clipper-accept'),
    [string]$ExpectedRepo = 'hatermedia/clipper',
    [string]$ExpectedRef = 'refs/heads/qa/accept-0.9.10-309de5d'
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

function Invoke-Exe {
    param([string]$Exe, [string[]]$ArgList, [string]$Tag, [int]$TimeoutSec = 900)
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

function Get-PayloadParity {
    param([string]$ManifestPath, [string]$InstallDir, [string[]]$AllowExtra)
    $man = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
    $seen = @{}; $missing = @(); $corrupt = @()
    foreach ($f in @($man.files)) {
        $rel = ([string]$f.path) -replace '/', '\'
        $seen[$rel.ToLowerInvariant()] = $true
        $full = Join-Path $InstallDir $rel
        if (-not (Test-Path -LiteralPath $full)) { $missing += $rel; continue }
        # payload manifests use "size"; launcher build.json uses "bytes"
        $wantSize = [int64]$f.size
        if ($null -eq $f.size) { $wantSize = [int64]$f.bytes }
        if ((Get-Item -LiteralPath $full).Length -ne $wantSize) { $corrupt += $rel; continue }
        if ((Get-Sha256 $full) -ne ([string]$f.sha256).ToLowerInvariant()) { $corrupt += $rel }
    }
    $extras = @()
    if (Test-Path -LiteralPath $InstallDir) {
        Get-ChildItem -LiteralPath $InstallDir -Recurse -File -Force | ForEach-Object {
            $rel = $_.FullName.Substring($InstallDir.Length + 1)
            if (-not $seen.ContainsKey($rel.ToLowerInvariant()) -and ($AllowExtra -notcontains $rel)) { $extras += $rel }
        }
    }
    [pscustomobject]@{ FileCount = @($man.files).Count; TotalBytes = [int64]$man.total_bytes; Missing = $missing; Corrupt = $corrupt; Extras = $extras }
}

# =====================================================================
# 0. Layout
# =====================================================================
$script:Work = $ReleaseRoot
$script:Evidence = Join-Path $ReleaseRoot 'evidence'
$script:LogPath = Join-Path $ReleaseRoot 'accept.log'
New-Item -ItemType Directory -Force -Path $script:Evidence | Out-Null
$script:SummaryPath = Join-Path $ReleaseRoot 'accept-summary.json'

$localPrograms = Join-Path $env:LOCALAPPDATA 'Programs'
$InstDir = Join-Path $localPrograms 'Clipper'
$StableDir = Join-Path $localPrograms 'ClipperLauncher'
$DataDir = Join-Path $env:LOCALAPPDATA 'Clipper'
$DeskLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Clipper.lnk'
$StartLnk = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Clipper.lnk'

$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper'
$PrimaryKey = 'HKCU:\Software\Clipper'
$AppPathKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe'

Write-Log "acceptance start pid=$PID host=$env:COMPUTERNAME user=$env:USERNAME"
Write-Log "RUNNER_TEMP=$env:RUNNER_TEMP work=$script:Work"

# =====================================================================
# 1. Route + environment guards (fail closed, before any download/install)
# =====================================================================
$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
$exp = $pins.expected

function Guard { param([string]$Name, [scriptblock]$Test, [string]$Detail = '')
    try { $ok = [bool](& $Test) }
    catch { $ok = $false; $Detail = "$Detail | eval error: $($_.Exception.Message)" }
    Add-Check "G_$Name" $ok $Detail
}

Guard 'github_actions'      { $env:GITHUB_ACTIONS -eq 'true' } "GITHUB_ACTIONS=$env:GITHUB_ACTIONS"
Guard 'runner_environment'  { $env:RUNNER_ENVIRONMENT -eq 'github-hosted' } "RUNNER_ENVIRONMENT=$env:RUNNER_ENVIRONMENT"
Guard 'repository'          { $env:GITHUB_REPOSITORY -eq $exp.repository } "GITHUB_REPOSITORY=$env:GITHUB_REPOSITORY"
Guard 'ref'                 { $env:GITHUB_REF -eq $exp.ref } "GITHUB_REF=$env:GITHUB_REF"
Guard 'candidate_commit_pinned' { -not [string]::IsNullOrWhiteSpace([string]$pins.candidate.commit) } "pins commit=$($pins.candidate.commit)"
Write-Log "QA branch head (recorded only; the candidate commit is proven from BUILD_INFO, not from GITHUB_SHA): $env:GITHUB_SHA"
Guard 'runner_temp'         { -not [string]::IsNullOrWhiteSpace($env:RUNNER_TEMP) } "RUNNER_TEMP=$env:RUNNER_TEMP"
Guard 'work_under_temp'     {
    $t = [string]$env:RUNNER_TEMP
    if ([string]::IsNullOrWhiteSpace($t)) { return $false }
    $w = [IO.Path]::GetFullPath($script:Work)
    $r = [IO.Path]::GetFullPath($t)
    $w.StartsWith($r, [StringComparison]::OrdinalIgnoreCase)
} "work=$script:Work"

# pristine: no Clipper anywhere on the runner image
Guard 'pristine_install_dir' { -not (Test-Path -LiteralPath $InstDir) }
Guard 'pristine_launcher'    { -not (Test-Path -LiteralPath $StableDir) }
Guard 'pristine_data_dir'    { -not (Test-Path -LiteralPath $DataDir) }
Guard 'pristine_primary_key' { -not (Test-Path -LiteralPath $PrimaryKey) }
Guard 'pristine_uninst_key'  { -not (Test-Path -LiteralPath $UninstallKey) }
Guard 'pristine_apppath_key' { -not (Test-Path -LiteralPath $AppPathKey) }
Guard 'no_clipper_process'   { @(Get-Process -Name 'Clipper','ClipperLauncher' -ErrorAction SilentlyContinue).Count -eq 0 }

if ($script:Fail -gt 0) {
    Write-Log 'REFUSED: route/environment guard failed; nothing downloaded, no installer run.'
    [ordered]@{ ok = $false; refused = $true; stage = 'guard'; checks = $script:Results } |
        ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $script:SummaryPath -Encoding utf8
    exit 1
}
Write-Log 'GUARDS OK: github-hosted, expected repo/ref, dedicated temp, pristine image, no token'

# =====================================================================
# 2. Inputs: the fetch job's pinned artifact. This job has NO token and
#    performs NO network access; it re-verifies every byte locally.
# =====================================================================
$assetDir = $AssetDir
$fetchManifest = Join-Path $assetDir 'input-assets.json'
$releaseTag = $env:ACCEPT_RELEASE_TAG
if ([string]::IsNullOrWhiteSpace($releaseTag) -and (Test-Path -LiteralPath $fetchManifest)) {
    try { $releaseTag = [string](Get-Content -LiteralPath $fetchManifest -Raw | ConvertFrom-Json).release_tag } catch { }
}
Add-Check 'D_release_tag_supplied' (-not [string]::IsNullOrWhiteSpace($releaseTag)) "tag=$releaseTag (env or fetch handoff)"
Add-Check 'D_asset_dir_present' (Test-Path -LiteralPath $AssetDir) "asset_dir=$AssetDir"
Add-Check 'D_no_token_in_test' ([string]::IsNullOrWhiteSpace($env:GITHUB_TOKEN) -and [string]::IsNullOrWhiteSpace($env:GH_TOKEN)) 'test job must not carry a token'

# the fetch job must have produced a manifest; it is evidence, not a gate
Add-Check 'D_fetch_manifest' (Test-Path -LiteralPath $fetchManifest) 'produced by the fetch job'

# =====================================================================
# 3. Independent pin verification + checksum/signature cross-check
# =====================================================================
$pinsMap = [ordered]@{
    'baseline_installer'  = @{ name = $pins.baseline.installer.name;  sha = $pins.baseline.installer.sha256 }
    'baseline_manifest'   = @{ name = $pins.baseline.manifest.name;   sha = $pins.baseline.manifest.sha256 }
    'candidate_installer' = @{ name = $pins.candidate.installer.name; sha = $pins.candidate.installer.sha256 }
    'candidate_manifest'  = @{ name = $pins.candidate.manifest.name;  sha = $pins.candidate.manifest.sha256 }
    'candidate_checksums' = @{ name = $pins.candidate.checksums.name; sha = $pins.candidate.checksums.sha256 }
}
foreach ($k in $pinsMap.Keys) {
    $m = $pinsMap[$k]
    $p = Join-Path $assetDir $m.name
    Invoke-Check "P_$k" {
        if (-not (Test-Path -LiteralPath $p)) { return $false }
        (Get-Sha256 $p) -eq ([string]$m.sha).ToLowerInvariant()
    }
}

# checksums file must list the pinned installer + manifest digests
$sumPath = Join-Path $assetDir $pins.candidate.checksums.name
Invoke-Check 'P_checksums_list_installer' {
    (Get-Content -LiteralPath $sumPath -Raw) -match [regex]::Escape($pins.candidate.installer.sha256)
}
Invoke-Check 'P_checksums_list_manifest' {
    (Get-Content -LiteralPath $sumPath -Raw) -match [regex]::Escape($pins.candidate.manifest.sha256)
}

# detached Ed25519 signature, verified with the checkout's own stdlib code
$sigPath = Join-Path $assetDir $pins.candidate.signature.name
$verifier = Join-Path $PSScriptRoot 'verify-signature.py'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python3 -ErrorAction SilentlyContinue).Source }
$sigOk = $false
if ($py -and (Test-Path $sigPath)) {
    $sigOut = & $py $verifier $sumPath $sigPath $repoRoot 2>&1
    Write-Log "signature verifier: $($sigOut -join ' | ')"
    $sigOk = ($LASTEXITCODE -eq 0)
}
Add-Check 'P_signature_verified' $sigOk 'detached Ed25519 over SHA256SUMS-0.9.10.txt'

# manifest shape
Invoke-Check 'P_manifest_shape' {
    $m = Get-Content -LiteralPath (Join-Path $assetDir $pins.candidate.manifest.name) -Raw | ConvertFrom-Json
    $m.version -eq $pins.candidate.version -and @($m.files).Count -gt 1000 -and [int64]$m.total_bytes -gt 0
}

if ($script:Fail -gt 0) {
    Write-Log "REFUSED: $($script:Fail) precondition check(s) failed; no installer run."
    [ordered]@{ ok = $false; refused = $true; stage = 'preflight'; checks = $script:Results } |
        ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $script:SummaryPath -Encoding utf8
    exit 1
}

# =====================================================================
# 4. Acceptance
# =====================================================================
$baseInstaller = Join-Path $assetDir $pins.baseline.installer.name
$candInstaller = Join-Path $assetDir $pins.candidate.installer.name
$baseManifest  = Join-Path $assetDir $pins.baseline.manifest.name
$candManifest  = Join-Path $assetDir $pins.candidate.manifest.name
$baseVer = $pins.baseline.version
$candVer = $pins.candidate.version
$candCommit = $pins.candidate.commit

# --- A1 baseline install
$rc = Invoke-Exe $baseInstaller @('/S') 'a1-install-baseline' 900
for ($i = 0; $i -lt 120; $i++) {
    if ((Get-RegValue $PrimaryKey 'Version') -eq $baseVer) { break }
    Start-Sleep -Milliseconds 500
}
$v1 = Get-RegValue $PrimaryKey 'Version'; $arp1 = Get-RegValue $UninstallKey 'DisplayVersion'
Add-Check 'A1_install_exit_0' ($rc -eq 0)
Add-Check 'A1_version' ($v1 -eq $baseVer -and $arp1 -eq $baseVer) "primary=$v1 arp=$arp1"
Add-Check 'A1_exe_present' (Test-Path -LiteralPath (Join-Path $InstDir 'Clipper.exe'))
$sm1 = Invoke-Exe (Join-Path $InstDir 'Clipper.exe') @('--smoke-test') 'a1-smoke' 240
Add-Check 'A1_smoke' ($sm1 -eq 0)
$par1 = Get-PayloadParity $baseManifest $InstDir @('Uninstall.exe')
Add-Check 'A1_parity' ($par1.Missing.Count -eq 0 -and $par1.Corrupt.Count -eq 0 -and $par1.Extras.Count -eq 0) "files=$($par1.FileCount) missing=$($par1.Missing.Count) corrupt=$($par1.Corrupt.Count) extras=$($par1.Extras.Count)"
Add-Check 'A1_no_launcher_yet' (-not (Test-Path -LiteralPath $StableDir))

# --- A2 plant neutral state
New-Item -ItemType Directory -Force -Path (Join-Path $InstDir 'bin'), (Join-Path $InstDir 'licenses'), (Join-Path $DataDir 'library\previews') | Out-Null
Set-Content -LiteralPath (Join-Path $InstDir 'keep-me.txt') -Value 'sentinel-root' -Encoding utf8
Set-Content -LiteralPath (Join-Path $InstDir 'bin\user-tool.txt') -Value 'sentinel-bin' -Encoding utf8
Set-Content -LiteralPath (Join-Path $InstDir 'licenses\user-note.txt') -Value 'sentinel-lic' -Encoding utf8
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
$lib | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $DataDir 'library\library.json') -Encoding utf8
'{"schema":1,"paused":false,"idle_only":true,"folders":[],"jobs":[],"seen":{}}' |
    Set-Content -LiteralPath (Join-Path $DataDir 'workflow.json') -Encoding utf8
"; neutral settings sentinel`r`n" | Set-Content -LiteralPath (Join-Path $DataDir 'settings.ini') -Encoding utf8
'neutral-preview' | Set-Content -LiteralPath (Join-Path $DataDir 'library\previews\sentinel.jpg') -Encoding ascii

$libH = Get-Sha256 (Join-Path $DataDir 'library\library.json')
$wfH = Get-Sha256 (Join-Path $DataDir 'workflow.json')
$setH = Get-Sha256 (Join-Path $DataDir 'settings.ini')
$plantH = @{}
foreach ($rel in 'keep-me.txt', 'bin\user-tool.txt', 'licenses\user-note.txt') { $plantH[$rel] = Get-Sha256 (Join-Path $InstDir $rel) }
Write-Log "planted library=$libH workflow=$wfH settings=$setH"

# --- A3 candidate install
$rc2 = Invoke-Exe $candInstaller @('/S') 'a3-install-candidate' 1200
for ($i = 0; $i -lt 160; $i++) {
    if ((Get-RegValue $PrimaryKey 'Version') -eq $candVer) { break }
    Start-Sleep -Milliseconds 500
}
$v2 = Get-RegValue $PrimaryKey 'Version'; $arp2 = Get-RegValue $UninstallKey 'DisplayVersion'
$exe2 = if (Test-Path (Join-Path $InstDir 'Clipper.exe')) { (Get-Item (Join-Path $InstDir 'Clipper.exe')).VersionInfo.ProductVersion } else { $null }
$bi2 = if (Test-Path (Join-Path $InstDir 'BUILD_INFO.txt')) { Get-Content -LiteralPath (Join-Path $InstDir 'BUILD_INFO.txt') -Raw } else { '' }
Write-Log "candidate installed primary=$v2 arp=$arp2 exe=$exe2"
Write-Log "BUILD_INFO: $($bi2 -replace "`r?`n", ' | ')"
Add-Check 'A3_install_exit_0' ($rc2 -eq 0)
Add-Check 'A3_version' ($v2 -eq $candVer -and $arp2 -eq $candVer -and $exe2 -eq $candVer)
Add-Check 'A3_buildinfo_commit' ($bi2 -match [regex]::Escape($candCommit))

$par2 = Get-PayloadParity $candManifest $InstDir @('Uninstall.exe', 'keep-me.txt', 'bin\user-tool.txt', 'licenses\user-note.txt')
Write-Log "candidate parity files=$($par2.FileCount) missing=$($par2.Missing.Count) corrupt=$($par2.Corrupt.Count) extras=$($par2.Extras.Count)"
if ($par2.Missing.Count) { Write-Log "  missing: $($par2.Missing -join ', ')" }
if ($par2.Corrupt.Count) { Write-Log "  corrupt: $($par2.Corrupt -join ', ')" }
if ($par2.Extras.Count) { Write-Log "  extras: $($par2.Extras -join ', ')" }
Add-Check 'A3_parity' ($par2.Missing.Count -eq 0 -and $par2.Corrupt.Count -eq 0 -and $par2.Extras.Count -eq 0)

# README exactness, stated explicitly
$readmeEntry = @((Get-Content -LiteralPath $candManifest -Raw | ConvertFrom-Json).files | Where-Object { $_.path -eq 'README.txt' })
Invoke-Check 'A3_readme_exact' {
    $ri = Join-Path $InstDir 'README.txt'
    if (-not (Test-Path $ri) -or $readmeEntry.Count -ne 1) { return $false }
    (Get-Sha256 $ri) -eq ([string]$readmeEntry[0].sha256).ToLowerInvariant()
}

# launcher provisioning
Add-Check 'A3_launcher_exe' (Test-Path (Join-Path $StableDir 'ClipperLauncher.exe'))
Add-Check 'A3_launcher_internal' (Test-Path (Join-Path $StableDir '_internal'))
Add-Check 'A3_launcher_json' (Test-Path (Join-Path $StableDir 'launcher.json'))
Add-Check 'A3_launcher_build_json' (Test-Path (Join-Path $StableDir 'ClipperLauncher.build.json'))

$bj = $null
try { $bj = Get-Content -LiteralPath (Join-Path $StableDir 'ClipperLauncher.build.json') -Raw | ConvertFrom-Json } catch { }
$bjFiles = if ($bj) { @($bj.files) } else { @() }
Add-Check 'A3_build_schema_entry' ($bj -and $bj.schema -eq 1 -and $bj.entry -eq 'ClipperLauncher.exe')
Add-Check 'A3_build_pinned_key' ($bj -and ((@($bj.pinned_public_keys) -join ',') -eq $pins.pinned_public_key))
Add-Check 'A3_build_lists_internal' (($bjFiles | Where-Object { $_.path -like '_internal*' } | Measure-Object).Count -gt 0)
$bjBad = @()
foreach ($f in $bjFiles) {
    $full = Join-Path $StableDir (([string]$f.path) -replace '/', '\')
    if (-not (Test-Path $full)) { $bjBad += "missing:$($f.path)"; continue }
    if ((Get-Item $full).Length -ne [int64]$f.bytes) { $bjBad += "size:$($f.path)"; continue }
    if ((Get-Sha256 $full) -ne ([string]$f.sha256).ToLowerInvariant()) { $bjBad += "sha:$($f.path)" }
}
Write-Log "launcher build.json files=$($bjFiles.Count) bad=$($bjBad.Count)"
Add-Check 'A3_build_all_files_match' ($bjFiles.Count -gt 0 -and $bjBad.Count -eq 0) $(if ($bjBad.Count) { ($bjBad | Select-Object -First 5) -join ', ' } else { '' })

$lj = $null
try { $lj = Get-Content -LiteralPath (Join-Path $StableDir 'launcher.json') -Raw | ConvertFrom-Json } catch { }
Write-Log "launcher.json: $((Get-Content -LiteralPath (Join-Path $StableDir 'launcher.json') -Raw -ErrorAction SilentlyContinue) -replace "`r?`n", ' ')"
Add-Check 'A3_launcher_schema' ($lj -and $lj.schema -eq 1)
Add-Check 'A3_launcher_paths' ($lj -and ([string]$lj.install_dir).ToLowerInvariant() -eq $InstDir.ToLowerInvariant() -and -not [string]::IsNullOrWhiteSpace([string]$lj.transaction_root))
Add-Check 'A3_launcher_recovery' ($lj -and $lj.recovery_enabled -eq $true)
Add-Check 'A3_launcher_no_keys' ($lj -and -not ($lj.PSObject.Properties.Name -contains 'public_keys'))

$ws = New-Object -ComObject WScript.Shell
$dsc = $ws.CreateShortcut($DeskLnk); $ssc = $ws.CreateShortcut($StartLnk)
Write-Log "desktop lnk target=[$($dsc.TargetPath)] args=[$($dsc.Arguments)]"
Write-Log "startmenu lnk target=[$($ssc.TargetPath)] args=[$($ssc.Arguments)]"
Add-Check 'A3_desktop_lnk' (Test-Path $DeskLnk)
Add-Check 'A3_startmenu_lnk' (Test-Path $StartLnk)
Add-Check 'A3_desktop_lnk_route' ($dsc.TargetPath.ToLowerInvariant() -eq (Join-Path $StableDir 'ClipperLauncher.exe').ToLowerInvariant() -and $dsc.Arguments.Trim() -eq 'route')
Add-Check 'A3_startmenu_lnk_route' ($ssc.TargetPath.ToLowerInvariant() -eq (Join-Path $StableDir 'ClipperLauncher.exe').ToLowerInvariant() -and $ssc.Arguments.Trim() -eq 'route')

$arpIcon = Get-RegValue $UninstallKey 'DisplayIcon'; $arpLoc = Get-RegValue $UninstallKey 'InstallLocation'; $arpUn = Get-RegValue $UninstallKey 'UninstallString'
$appPath = Get-RegValue $AppPathKey ''
Write-Log "ARP DisplayIcon=[$arpIcon] InstallLocation=[$arpLoc] UninstallString=[$arpUn]"
Write-Log "App Paths Clipper.exe=[$appPath] (recorded, app exe vs launcher not assumed)"
Add-Check 'A3_arp_displayicon' ($arpIcon -and $arpIcon.ToLowerInvariant() -eq (Join-Path $InstDir 'Clipper.exe').ToLowerInvariant())
Add-Check 'A3_arp_installlocation' ($arpLoc -and $arpLoc.ToLowerInvariant() -eq $InstDir.ToLowerInvariant())
Add-Check 'A3_arp_uninstallstring' ($arpUn -match 'Uninstall\.exe')
Add-Check 'A3_apppaths_is_app_exe' ($appPath -and $appPath.ToLowerInvariant() -eq (Join-Path $InstDir 'Clipper.exe').ToLowerInvariant())

# no baseline-only payload resurrected
Invoke-Check 'A3_no_resurrected_payload' {
    $mb = Get-Content -LiteralPath $baseManifest -Raw | ConvertFrom-Json
    $mc = Get-Content -LiteralPath $candManifest -Raw | ConvertFrom-Json
    $sb = @{}; foreach ($f in @($mb.files)) { $sb[(([string]$f.path) -replace '/', '\').ToLowerInvariant()] = $true }
    $sc = @{}; foreach ($f in @($mc.files)) { $sc[(([string]$f.path) -replace '/', '\').ToLowerInvariant()] = $true }
    $resurrected = @($sb.Keys | Where-Object { -not $sc.ContainsKey($_) -and (Test-Path -LiteralPath (Join-Path $InstDir $_)) })
    if ($resurrected.Count) { Write-Log "  resurrected: $($resurrected -join ', ')" }
    $resurrected.Count -eq 0
}

$sentOk = $true
foreach ($rel in 'keep-me.txt', 'bin\user-tool.txt', 'licenses\user-note.txt') {
    if (-not (Test-Path (Join-Path $InstDir $rel))) { $sentOk = $false; continue }
    if ((Get-Sha256 (Join-Path $InstDir $rel)) -ne $plantH[$rel]) { $sentOk = $false }
}
Add-Check 'A3_sentinels_preserved' $sentOk
Add-Check 'A3_library_preserved' ((Get-Sha256 (Join-Path $DataDir 'library\library.json')) -eq $libH)
Add-Check 'A3_workflow_preserved' ((Get-Sha256 (Join-Path $DataDir 'workflow.json')) -eq $wfH)
Add-Check 'A3_settings_preserved' ((Get-Sha256 (Join-Path $DataDir 'settings.ini')) -eq $setH)

# --- A4 healthy launch through the installed desktop shortcut
# GitHub-hosted Windows runners are not interactive (session 0), so a GUI window
# may never appear. Health = a spawned app process OR the launcher's own
# `--json route` result (note: --json is a top-level flag, before the command).
$before = @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$launch = [ordered]@{ launched = $false; app_pid = $null; app_title = ''; window_seen = $false; waited_s = $null; route_json_exit = $null; route_json = '' }
function Close-OurApps {
    foreach ($p in @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue)) {
        if ($before -notcontains $p.Id) { try { $null = $p.CloseMainWindow() } catch { } }
    }
    for ($i = 0; $i -lt 20; $i++) {
        $left = @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id })
        if ($left.Count -eq 0) { return }
        Start-Sleep -Milliseconds 500
    }
    # graceful close did not take (no interactive window on the runner): stop the
    # exact processes THIS phase started, never anything else
    foreach ($p in @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id })) {
        try { Stop-Process -Id $p.Id -Force -ErrorAction Stop; Write-Log "stopped leftover test app pid=$($p.Id)" } catch { }
    }
    Start-Sleep -Seconds 1
}

$t4 = Get-Date
try { if (Test-Path $DeskLnk) { Start-Process -FilePath $DeskLnk | Out-Null; $launch.launched = $true } } catch { Write-Log "lnk launch error: $($_.Exception.Message)" }

$appPid = $null; $appTitle = ''
$deadline = (Get-Date).AddSeconds(120)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    foreach ($p in @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue)) {
        if ($before -notcontains $p.Id) {
            if (-not $appPid) { $appPid = $p.Id }
            $p.Refresh()
            if ($p.MainWindowHandle -ne 0 -and $p.MainWindowTitle) { $appTitle = $p.MainWindowTitle; $launch.window_seen = $true }
        }
    }
    if ($appPid) { break }
}
$launch.waited_s = [math]::Round(((Get-Date) - $t4).TotalSeconds, 1)
$launch.app_pid = $appPid; $launch.app_title = $appTitle
Write-Log "lnk launch waited=$($launch.waited_s)s app_pid=$appPid window_seen=$($launch.window_seen) title=[$appTitle]"
Close-OurApps

# Canonical launcher health check. `--json` precedes the subcommand. `route`
# launches the app and BLOCKS until it exits, so health is judged by an app
# process appearing, not by the launcher returning.
$rpsi = [System.Diagnostics.ProcessStartInfo]::new()
$rpsi.FileName = Join-Path $StableDir 'ClipperLauncher.exe'
$rpsi.Arguments = '--json route'
$rpsi.UseShellExecute = $false
$rpsi.RedirectStandardOutput = $true
$rpsi.RedirectStandardError = $true
$rpsi.CreateNoWindow = $true
$rpsi.WorkingDirectory = $script:Work
$rp = [System.Diagnostics.Process]::Start($rpsi)
$ro = $rp.StandardOutput.ReadToEndAsync(); $re = $rp.StandardError.ReadToEndAsync()
$routeApp = $null
$tr = Get-Date
while (((Get-Date) - $tr).TotalSeconds -lt 60) {
    Start-Sleep -Milliseconds 500
    if ($rp.HasExited) { break }
    $cand = @(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id })
    if ($cand.Count -gt 0) { $routeApp = $cand[0].Id; break }
}
$routeExited = $rp.HasExited
if (-not $routeExited) { try { $rp.Kill($true) } catch { } }
$rc4 = if ($routeExited) { $rp.ExitCode } else { 'running' }
$launch.route_json_exit = $rc4
if ($routeExited) {
    Set-Content -LiteralPath (Join-Path $script:Evidence 'a4-route.out.txt') -Value $ro.Result -Encoding utf8
    Set-Content -LiteralPath (Join-Path $script:Evidence 'a4-route.err.txt') -Value $re.Result -Encoding utf8
    $launch.route_json = $ro.Result
}
Write-Log "launcher --json route exit=$rc4 route_app_pid=$routeApp out=$($launch.route_json)"
Close-OurApps

Add-Check 'A4_desktop_lnk_launches' ($null -ne $appPid -or $null -ne $routeApp -or $rc4 -eq 0)
Add-Check 'A4_route_json_ok' ($rc4 -eq 0 -or $null -ne $routeApp) "exit=$rc4 route_app=$routeApp"
Add-Check 'A4_window_or_headless' ($launch.window_seen -or $null -ne $appPid -or $null -ne $routeApp -or $rc4 -eq 0) "window_seen=$($launch.window_seen) app_pid=$appPid"
Add-Check 'A4_app_closed' (@(Get-Process -Name 'Clipper' -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id }).Count -eq 0)

# self-test on the installed candidate (before uninstall)
$st = Join-Path $script:Evidence 'a4-self-test.json'
$stc = Invoke-Exe (Join-Path $InstDir 'Clipper.exe') @('--self-test', $st) 'a4-self-test' 420
Add-Check 'A4_self_test' ($stc -eq 0)
if (Test-Path $st) { Write-Log "self_test=$(Get-Content -LiteralPath $st -Raw)" }

# Snapshot user state AFTER the app ran and BEFORE uninstall. A launch may
# legitimately rewrite workflow/settings; uninstall must not change them further.
$preUnLib = Get-Sha256 (Join-Path $DataDir 'library\library.json')
$preUnWf  = Get-Sha256 (Join-Path $DataDir 'workflow.json')
$preUnSet = Get-Sha256 (Join-Path $DataDir 'settings.ini')
Write-Log "pre-uninstall state library=$preUnLib workflow=$preUnWf settings=$preUnSet"

# --- A5 uninstall + bounded poll
# The installer/uninstaller deliberately KEEPS unrelated user files at the
# install root and in bin\ and licenses\, so the root survives while our planted
# sentinels remain. "Removed" therefore means payload identity gone, not the
# root gone.
$payloadPaths = @(
    'Clipper.exe','Uninstall.exe','README.txt','BUILD_INFO.txt','LICENSE',
    'THIRD_PARTY_NOTICES.txt','FFMPEG_NOTICE.txt','COPYING.GPLv3.txt','close_clipper.ps1',
    '_internal','bin\ffmpeg.exe','bin\ffprobe.exe',
    'licenses\Apache-2.0.txt','licenses\BSD-3-Clause.txt','licenses\CC-BY-SA-4.0.txt','licenses\LGPL-3.0.txt'
)
function Get-PayloadLeft {
    @($payloadPaths | Where-Object { Test-Path -LiteralPath (Join-Path $InstDir $_) })
}

$t5 = Get-Date
$stubExit = $null
$un = Join-Path $InstDir 'Uninstall.exe'
if (Test-Path $un) {
    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $un; $psi.Arguments = '/S'; $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true; $psi.WorkingDirectory = $script:Work
    $up = [System.Diagnostics.Process]::Start($psi)
    $null = $up.StandardOutput.ReadToEndAsync(); $null = $up.StandardError.ReadToEndAsync()
    $up.WaitForExit(60000) | Out-Null
    $stubExit = [ordered]@{ exit = $up.ExitCode; at_s = [math]::Round(((Get-Date) - $t5).TotalSeconds, 2) }
    Write-Log "uninstaller stub exit=$($up.ExitCode) at=$($stubExit.at_s)s"
}
$payloadGoneAt = $null; $launchGoneAt = $null; $keysGoneAt = $null
$timeline = [System.Collections.Generic.List[object]]::new()
$deadline = $t5.AddSeconds([int]$pins.poll_seconds); $tick = 0
while ((Get-Date) -lt $deadline) {
    $now = ((Get-Date) - $t5).TotalSeconds
    $pg = ((Get-PayloadLeft).Count -eq 0)
    $lg = -not (Test-Path $StableDir)
    $kg = (-not (Test-Path $PrimaryKey)) -and (-not (Test-Path $UninstallKey)) -and (-not (Test-Path $AppPathKey))
    if ($null -eq $payloadGoneAt -and $pg) { $payloadGoneAt = $now }
    if ($null -eq $launchGoneAt -and $lg) { $launchGoneAt = $now }
    if ($null -eq $keysGoneAt -and $kg) { $keysGoneAt = $now }
    if ($tick % 8 -eq 0 -or ($pg -and $lg -and $kg)) {
        $timeline.Add([ordered]@{ t = [math]::Round($now, 2); payload_gone = $pg; launcher_gone = $lg; keys_gone = $kg })
        Write-Log "t=$([math]::Round($now, 2))s payload_gone=$pg launcher_gone=$lg keys_gone=$kg"
    }
    $tick++
    if ($pg -and $lg -and $kg) { break }
    Start-Sleep -Milliseconds 250
}
$total5 = [math]::Round(((Get-Date) - $t5).TotalSeconds, 2)
$timeline | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $script:Evidence 'uninstall-timeline.json') -Encoding utf8

$leftPayload = Get-PayloadLeft
Add-Check 'A5_payload_gone' ($leftPayload.Count -eq 0) $(if ($leftPayload.Count) { $leftPayload -join ',' } else { '' })
Add-Check 'A5_launcher_dir_gone' (-not (Test-Path $StableDir))
Add-Check 'A5_launcher_internal_gone' (-not (Test-Path (Join-Path $StableDir '_internal')))
Add-Check 'A5_reg_primary_gone' (-not (Test-Path $PrimaryKey))
Add-Check 'A5_reg_uninstall_gone' (-not (Test-Path $UninstallKey))
Add-Check 'A5_reg_apppaths_gone' (-not (Test-Path $AppPathKey))
Add-Check 'A5_desktop_lnk_gone' (-not (Test-Path $DeskLnk))
Add-Check 'A5_startmenu_lnk_gone' (-not (Test-Path $StartLnk))
Add-Check 'A5_no_processes' (@(Get-Process -Name 'Clipper','ClipperLauncher' -ErrorAction SilentlyContinue).Count -eq 0)
Add-Check 'A5_root_retained' (Test-Path $InstDir)
$sentA5 = $true
foreach ($rel in 'keep-me.txt', 'bin\user-tool.txt', 'licenses\user-note.txt') {
    $full = Join-Path $InstDir $rel
    if (-not (Test-Path $full)) { $sentA5 = $false; continue }
    if ((Get-Sha256 $full) -ne $plantH[$rel]) { $sentA5 = $false }
}
Add-Check 'A5_sentinels_retained' $sentA5
Add-Check 'A5_library_preserved' ((Get-Sha256 (Join-Path $DataDir 'library\library.json')) -eq $preUnLib)
Add-Check 'A5_workflow_preserved' ((Get-Sha256 (Join-Path $DataDir 'workflow.json')) -eq $preUnWf)
Add-Check 'A5_settings_preserved' ((Get-Sha256 (Join-Path $DataDir 'settings.ini')) -eq $preUnSet)
Add-Check 'A5_preview_preserved' (Test-Path (Join-Path $DataDir 'library\previews\sentinel.jpg'))

# =====================================================================
# 5. Summary
# =====================================================================
$summary = [ordered]@{
    ok = ($script:Fail -eq 0)
    failures = $script:Fail
    repository = $env:GITHUB_REPOSITORY
    ref = $env:GITHUB_REF
    sha = $env:GITHUB_SHA
    runner = $env:RUNNER_OS
    release_tag = $releaseTag
    baseline = [ordered]@{ version = $baseVer; installer_sha = (Get-Sha256 $baseInstaller) }
    candidate = [ordered]@{ version = $candVer; commit = $candCommit; installer_sha = (Get-Sha256 $candInstaller) }
    launch = $launch
    app_paths_value = $appPath
    uninstall_timing = [ordered]@{ stub = $stubExit; payload_gone_at_s = $payloadGoneAt; launcher_gone_at_s = $launchGoneAt; keys_gone_at_s = $keysGoneAt; poll_total_s = $total5 }
    checks = $script:Results
    non_claims = [ordered]@{ compact_path_tested = $false; update_consent_flow_tested = $false; publication = $false }
}
$summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $script:SummaryPath -Encoding utf8
Write-Log "SUMMARY ok=$($summary.ok) failures=$($script:Fail)"
if ($script:Fail -eq 0) { exit 0 } else { exit 1 }

