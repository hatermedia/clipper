# Supplemental packaged-QA proof for Clipper 0.9.14 (full-only).
#
# Scope: repair ONLY the missing packaged uninstall evidence for the exact
# signed 0.9.14 installer produced by build run 48941688288. This is a
# read-only, no-key, disposable-hosted-runner harness. It never builds, signs,
# publishes, tags, or edits the product. It does not claim the original failed
# response run succeeded; it produces supplemental evidence for the checks the
# original harness could not complete because of a QA-only manifest-path bug.
#
# The original run (48943322598) failed at:
#   "Uninstall left payload-managed files behind: "
# Root cause: .github/release/qa-packaged/run.ps1 used $manifest.files where
# $manifest was the manifest file *path* (a string), yielding a single empty
# relative path. The production fix at 5e5ec9a replaces that with the reviewed
# Get-ManifestLeftovers helper, which reads the exact authenticated manifest
# bytes once, re-checks the digest, validates the manifest with the updater's
# constrained loader, and rejects empty/tampered/wrong-version manifests.
#
# This harness extracts that exact production function from the 5e5ec9a
# checkout, verifies the production file blob and the extracted function text
# against pins, runs focused helper regressions on the hosted PowerShell, and
# then proves: install exact signed installer -> safe silent uninstall -> every
# signed-manifest payload file, the stable launcher, and the Clipper registry
# entries are removed -> the exact planted user sentinels are byte-identical.
#
# It verifies the detached Ed25519 signature over the exact 653-byte
# SHA256SUMS-0.9.14.txt with the reviewed checkout's pure-stdlib verifier
# (packaging/sign_release.py) and the pinned release public key. The signature
# hex is supplied through a masked environment variable and is never logged;
# only its 129-byte file SHA-256 is recorded.

param(
    [Parameter(Mandatory = $true)][string]$BundleRoot,
    [Parameter(Mandatory = $true)][string]$StaticRoot,
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [Parameter(Mandatory = $true)][string]$ArtifactVerificationPath,
    [string]$SignatureHex = $env:SIGNATURE_HEX,
    [Parameter(Mandatory = $true)][string]$OutDir
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Pins = [ordered]@{
    version                    = '0.9.14'
    mode                       = 'full-only'
    release_tag                = 'v0.9.14'
    source_commit              = '70cef4d0001ed37e5b5748b256c138d5040eedb8'
    qa_source_commit           = '5e5ec9a397d1a41589ea1e7d76dd14a5861461fa'
    fix_commit                 = '5e5ec9a397d1a41589ea1e7d76dd14a5861461fa'
    fix_parent                 = '70cef4d0001ed37e5b5748b256c138d5040eedb8'
    helper_blob_sha            = 'aacbed6ae4b73876d594f33d0d2675f06752b09e'
    helper_function_sha256     = '4916bed1db6237cb639959692a0f7f44dbb83b6cf70f033007180017c757271f'
    original_build_run_id      = '48941688288'
    original_response_run_id   = '48943322598'
    original_response_job_id   = '150533214356'
    unsigned_artifact_id       = '16603676681'
    unsigned_artifact_name     = 'clipper-0.9.14-full-only-unsigned'
    unsigned_artifact_digest   = 'c12640b783b447fd12a69328bd08427bb05f5c6d756b0d766e1f1db850ec741a'
    unsigned_artifact_bytes    = '932010998'
    static_artifact_id         = '16603677044'
    static_artifact_digest     = '8f50a1c6ac0ef9833352406ea03f5da9059f2f2df0ab77c5cf7e157ba49d3cd1'
    public_key                 = '6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b'
    installer_sha256           = '5ad97449a0d5f6c74f0985d16db8edc0a2151649890850382b246be1f9a9d847'
    installer_bytes            = '404098205'
    manifest_sha256            = '9dbf469f4d4be4c1b397924f3e88b9e4bd95bafbcfa4d6abe912ff976f482692'
    manifest_bytes             = '208178'
    manifest_file_count        = '1420'
    manifest_total_bytes       = '1058889070'
    portable_sha256            = 'df9168ea165879dc8469da50519e1f98d6d1c9155f11552177abf535437d89e3'
    portable_bytes             = '506288332'
    checksums_sha256           = '5edf945d83b600b0da81abf27f17baed509cc80816e1e14340b40ea7bd6972dd'
    checksums_bytes            = '653'
    plan_sha256                = '3bdbe1cfc6b65c7f349a84d4673bc4e95f2b22cc9dc8f31cdf009a3093dff8d5'
    build_report_sha256        = '8816761b2b80cfd75602d1929bb86ffa8af84248dd404508ed233c2ae9d41f0b'
    signature_file_sha256      = '37a2928c41cdb63a3cd940eaa7ddff78201cd7ff9b15c6479cf9e574d574a2aa'
    signature_file_bytes       = '129'
    install_dir                = '%LOCALAPPDATA%\Programs\Clipper'
    launcher_dir               = '%LOCALAPPDATA%\Programs\ClipperLauncher'
    user_state_dir             = '%LOCALAPPDATA%\Clipper'
}

$script:ResolvedOutDir = [IO.Path]::GetFullPath($OutDir)
New-Item -ItemType Directory -Force -Path $script:ResolvedOutDir | Out-Null
$script:LogPath = Join-Path $script:ResolvedOutDir 'qa-supplement.log'
$script:Checks = [ordered]@{
    artifact_metadata            = $false
    artifact_archive_digest      = $false
    static_artifact_digest       = $false
    source_tree_exact            = $false
    fix_delta_exact              = $false
    helper_extracted             = $false
    helper_regression            = $false
    signature_file_pin           = $false
    signature_verified           = $false
    checksums_exact              = $false
    plan_binding                 = $false
    build_report_binding         = $false
    static_qa_binding            = $false
    artifact_hash_pins           = $false
    clean_runner                 = $false
    install                      = $false
    installed_metadata           = $false
    launcher_installed           = $false
    sentinels_planted            = $false
    uninstall                    = $false
    managed_files_removed        = $false
    launcher_removed             = $false
    registry_removed             = $false
    sentinels_preserved          = $false
}
$script:Failures = New-Object System.Collections.ArrayList
$script:InstallAttempted = $false
$script:UninstallAttempted = $false
$script:InstallDir = $null
$script:LauncherDir = $null
$script:UserStateDir = $null
$script:InstallExe = $null
$script:ManagedFiles = 0
$script:RemainingManagedFiles = @()
$script:RemainingInstallFiles = @()
$script:RemainingInstallDirs = @()
$script:RemainingTreeSha256 = $null
$script:LauncherTreeSha256 = $null
$script:LauncherKeyFiles = [ordered]@{}
$script:InstallerExitCode = $null
$script:UninstallExitCode = $null
$script:InstalledClipperSha256 = $null
$script:UninstallerSha256 = $null
$script:HelperRegression = [ordered]@{}
$script:SentinelHashes = [ordered]@{}
$script:ArtifactVerification = $null
$script:ArtifactVerificationSha256 = $null
$script:SourceRoot = [IO.Path]::GetFullPath($SourceRoot)
$script:Python = $null
$script:RepoRoot = $null
$script:SentinelRelative = @(
    'keep-me.txt',
    'userdata\notes.txt',
    'bin\user-sentinel.txt',
    'licenses\user-sentinel.txt'
)
$script:SentinelTxnRelative = @('qacheck-user-state\sentinel.bin')
$script:SentinelExpected = @{}

function Write-QaLog {
    param([string]$Message)
    $line = ('{0} {1}' -f ([DateTime]::UtcNow.ToString('o')), $Message)
    Write-Host $line
    try { Add-Content -LiteralPath $script:LogPath -Value $line -Encoding utf8 } catch { }
}

function Add-Failure {
    param([string]$Message)
    [void]$script:Failures.Add($Message)
    Write-QaLog ('FAIL: ' + $Message)
}

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Assert-Hex64 {
    param([string]$Value, [string]$Label)
    Assert-True ($Value -cmatch '^[0-9a-f]{64}\z') "$Label must be exactly 64 lowercase hex characters."
}

function Get-Sha256Text {
    param([string]$Text)
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Text)
        return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
    }
    finally { $sha.Dispose() }
}

function Get-TreeDigest {
    param([string]$Root)
    Assert-True (Test-Path -LiteralPath $Root -PathType Container) "Tree digest root is missing: $Root"
    $lines = @()
    foreach ($file in @(Get-ChildItem -LiteralPath $Root -Recurse -File -Force | Sort-Object FullName)) {
        $relative = $file.FullName.Substring($Root.Length).TrimStart('\').Replace('\', '/')
        $lines += ($relative + '  ' + (Get-Sha256 $file.FullName))
    }
    return Get-Sha256Text (($lines -join "`n") + "`n")
}

function Get-ProductionFunctionText {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$ExpectedBlobSha,
        [Parameter(Mandatory = $true)][string]$ExpectedFunctionSha256
    )
    Assert-True (Test-Path -LiteralPath $Path -PathType Leaf) "Production helper source is missing: $Path"
    $relative = '.github/release/qa-packaged/run.ps1'
    $blob = (& git -C $script:SourceRoot hash-object -- $relative | Out-String).Trim()
    Assert-True ($LASTEXITCODE -eq 0) 'Could not hash the production QA harness blob.'
    Assert-True ($blob -ceq $ExpectedBlobSha) "Production QA harness blob is $blob, expected $ExpectedBlobSha."
    $tokens = $null
    $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
    Assert-True ($errors.Count -eq 0) "Could not parse the production QA harness: $($errors[0].Message)"
    $functions = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq $Name
    }, $true))
    Assert-True ($functions.Count -eq 1) "Expected exactly one $Name function in the production QA harness, found $($functions.Count)."
    $text = $functions[0].Extent.Text.Replace("`r`n", "`n")
    $actual = Get-Sha256Text $text
    Assert-True ($actual -ceq $ExpectedFunctionSha256) "Extracted $Name text SHA-256 is $actual, expected $ExpectedFunctionSha256."
    Write-QaLog ("Extracted production {0} from blob {1}; function text SHA-256 {2}." -f $Name, $blob, $actual)
    return $text
}

function Expect-HelperFailure {
    param([scriptblock]$Action, [string]$Pattern, [string]$Label)
    try {
        & $Action | Out-Null
    }
    catch {
        Assert-True ($_.Exception.Message -match $Pattern) "$Label failed with an unexpected diagnostic: $($_.Exception.Message)"
        return $true
    }
    throw "$Label unexpectedly succeeded."
}

function Get-Sha256 {
    param([string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-Sha256OrNull {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    return (Get-Sha256 $Path)
}

function Read-Json {
    param([string]$Path)
    Assert-True (Test-Path -LiteralPath $Path -PathType Leaf) "JSON file is missing: $Path"
    return (Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json)
}

function Assert-FilePin {
    param([string]$Path, [string]$Sha256, [string]$Bytes, [string]$Label)
    Assert-True (Test-Path -LiteralPath $Path -PathType Leaf) "$Label is missing: $Path"
    $length = [int64](Get-Item -LiteralPath $Path).Length
    Assert-True ($length -eq [int64]$Bytes) "$Label size is $length, expected $Bytes."
    $actual = Get-Sha256 $Path
    Assert-True ($actual -ceq $Sha256) "$Label SHA-256 is $actual, expected $Sha256."
}

function Read-ChecksumMap {
    param([string]$Path)
    Assert-True (Test-Path -LiteralPath $Path -PathType Leaf) "Checksum file is missing: $Path"
    $map = @{}
    foreach ($line in (Get-Content -LiteralPath $Path)) {
        if (-not $line) { continue }
        if ($line -cnotmatch '^([0-9a-f]{64})  ([^\\/]+)$') {
            throw "Unparseable checksum line in ${Path}: '$line'"
        }
        $digest = $Matches[1]
        $name = $Matches[2]
        if ($map.ContainsKey($name)) { throw "Duplicate checksum entry for $name in $Path" }
        $map[$name] = $digest
    }
    return $map
}

function Wait-ForExit {
    param([System.Diagnostics.Process]$Process, [int]$TimeoutSeconds, [string]$What)
    if (-not $Process.WaitForExit($TimeoutSeconds * 1000)) {
        try { & taskkill.exe /PID $Process.Id /T /F | Out-Null } catch { try { $Process.Kill() } catch { } }
        throw "$What did not finish within $TimeoutSeconds seconds."
    }
}

function Assert-NoCredentialEnv {
    foreach ($name in @('GH_TOKEN', 'GITHUB_TOKEN', 'CLIPPER_SIGNING_KEY', 'CLIPPER_SIGN_KEY_PATH', 'CLIPPER_SIGN_SOURCE')) {
        Assert-True (-not [Environment]::GetEnvironmentVariable($name)) "Credential variable $name is present in the supplemental QA environment."
    }
}

function Get-SentinelMap {
    param([string[]]$Relative, [string]$Root)
    $map = @{}
    foreach ($r in $Relative) {
        $map[$r] = (Get-Sha256OrNull (Join-Path $Root ($r -replace '/', '\')))
    }
    return $map
}

function Assert-SentinelMap {
    param([hashtable]$Expected, [string]$Root, [string]$Label)
    $missing = @()
    $changed = @()
    foreach ($key in $Expected.Keys) {
        $path = Join-Path $Root ($key -replace '/', '\')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { $missing += $key; continue }
        if ((Get-Sha256 $path) -cne [string]$Expected[$key]) { $changed += $key }
    }
    if ($missing.Count -gt 0 -or $changed.Count -gt 0) {
        throw "$Label did not preserve user sentinels (missing: $($missing -join ', '); changed: $($changed -join ', '))."
    }
}

function Stop-QaProcesses {
    $stopped = 0
    foreach ($name in @('Clipper', 'ClipperLauncher', 'Uninstall')) {
        $procs = @(Get-Process -Name $name -ErrorAction SilentlyContinue)
        foreach ($proc in $procs) {
            try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue; $stopped++ } catch { }
        }
    }
    $au = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like 'Au_*' })
    foreach ($proc in $au) {
        try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue; $stopped++ } catch { }
    }
    return $stopped
}

function Write-Report {
    $failed = @($script:Checks.Keys | Where-Object { $script:Checks[$_] -ne $true })
    $ok = ($failed.Count -eq 0 -and $script:Failures.Count -eq 0)
    $report = [ordered]@{
        schema                        = 1
        kind                          = 'clipper-packaged-qa-supplement'
        supplemental                  = $true
        repository                    = 'hatermedia/clipper'
        passed                        = $ok
        version                       = $Pins.version
        mode                          = $Pins.mode
        release_tag                   = $Pins.release_tag
        source_commit                 = $Pins.source_commit
        artifact_source_commit        = $Pins.source_commit
        qa_source_commit              = $Pins.qa_source_commit
        fix_commit                    = $Pins.fix_commit
        helper_blob_sha               = $Pins.helper_blob_sha
        helper_function_sha256        = $Pins.helper_function_sha256
        helper_regression             = $script:HelperRegression
        original_failed_run_id        = $Pins.original_response_run_id
        original_failed_job_id        = $Pins.original_response_job_id
        original_failed_check         = 'uninstall'
        original_conclusion_unchanged = $true
        request_sha256                = 'ca137d3d5201419f5a2e54e8d2e9d6361c60683859ae2daf5cce70f162c807db'
        unsigned_artifact_id          = $Pins.unsigned_artifact_id
        unsigned_artifact_digest      = $Pins.unsigned_artifact_digest
        static_artifact_id            = $Pins.static_artifact_id
        static_artifact_digest        = $Pins.static_artifact_digest
        artifact_verification_sha256  = $script:ArtifactVerificationSha256
        artifact_verification         = $script:ArtifactVerification
        public_key                    = $Pins.public_key
        signature_file_sha256         = $Pins.signature_file_sha256
        signature_file_bytes          = [int]$Pins.signature_file_bytes
        checksums_sha256              = $Pins.checksums_sha256
        plan_sha256                   = $Pins.plan_sha256
        build_report_sha256           = $Pins.build_report_sha256
        installer_sha256              = $Pins.installer_sha256
        portable_sha256               = $Pins.portable_sha256
        manifest_sha256               = $Pins.manifest_sha256
        manifest_file_count           = [int]$Pins.manifest_file_count
        manifest_total_bytes          = [int64]$Pins.manifest_total_bytes
        managed_files_checked         = $script:ManagedFiles
        remaining_managed_files       = @($script:RemainingManagedFiles)
        remaining_install_files       = @($script:RemainingInstallFiles)
        remaining_install_dirs        = @($script:RemainingInstallDirs)
        remaining_install_tree_sha256 = $script:RemainingTreeSha256
        launcher_tree_sha256          = $script:LauncherTreeSha256
        launcher_key_files            = $script:LauncherKeyFiles
        sentinel_hashes               = $script:SentinelHashes
        installer_exit_code           = $script:InstallerExitCode
        uninstall_exit_code           = $script:UninstallExitCode
        installed_clipper_sha256      = $script:InstalledClipperSha256
        uninstaller_sha256            = $script:UninstallerSha256
        checks                        = $script:Checks
        guard                         = [ordered]@{
            ref            = $env:GITHUB_REF
            event          = $env:GITHUB_EVENT_NAME
            repository     = $env:GITHUB_REPOSITORY
            actor          = $env:GITHUB_ACTOR
            runner         = $env:RUNNER_ENVIRONMENT
            os             = $env:RUNNER_OS
            arch           = $env:RUNNER_ARCH
            credentials    = 'absent'
            hosted_runner  = ($env:RUNNER_ENVIRONMENT -ceq 'github-hosted')
            powershell     = $PSVersionTable.PSVersion.ToString()
        }
        failures                      = @($script:Failures)
        completed_at_utc              = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    $path = Join-Path $script:ResolvedOutDir 'qa-supplement-report.json'
    [IO.File]::WriteAllText($path, ($report | ConvertTo-Json -Depth 12), (New-Object System.Text.UTF8Encoding($false)))
    Write-QaLog ('Supplemental packaged QA ' + $(if ($ok) { 'PASSED' } else { 'FAILED' }) + ': ' + $path)
    return $ok
}

$ok = $false
$transcript = $false
try {
    try { Start-Transcript -Path (Join-Path $script:ResolvedOutDir 'transcript.txt') -Force | Out-Null; $transcript = $true } catch { }
    Write-QaLog "=== Clipper $($Pins.version) supplemental packaged QA (uninstall/sentinels) ==="
    Write-QaLog "Original failed response run $($Pins.original_response_run_id) remains failed; this is supplemental evidence only."

    Assert-True ([bool]$env:LOCALAPPDATA) 'LOCALAPPDATA is not set.'
    Assert-True ($env:RUNNER_ENVIRONMENT -ceq 'github-hosted') "RUNNER_ENVIRONMENT is '$env:RUNNER_ENVIRONMENT', not github-hosted."
    Assert-True ($env:RUNNER_OS -ceq 'Windows') "RUNNER_OS is '$env:RUNNER_OS', not Windows."
    Assert-True ($env:RUNNER_ARCH -ceq 'X64') "RUNNER_ARCH is '$env:RUNNER_ARCH', not X64."
    Assert-True ($env:GITHUB_REPOSITORY -ceq 'hatermedia/clipper') "Unexpected repository '$env:GITHUB_REPOSITORY'."
    Assert-NoCredentialEnv

    $SignatureHex = $SignatureHex.Trim()
    Assert-True ($SignatureHex -cmatch '^[0-9a-f]{128}\z') 'SignatureHex must be exactly 128 lowercase hex characters.'

    # --- Pinned bundle bytes ------------------------------------------------
    $releaseDir = Join-Path $BundleRoot 'release'
    $evidenceDir = Join-Path $BundleRoot 'evidence'
    $installer = Join-Path $releaseDir 'ClipperSetup-0.9.14.exe'
    $manifestPath = Join-Path $releaseDir 'ClipperManifest-0.9.14.json'
    $portable = Join-Path $releaseDir 'clipper-0.9.14-windows-x64-native.zip'
    $versionedSums = Join-Path $releaseDir 'SHA256SUMS-0.9.14.txt'
    $genericSums = Join-Path $releaseDir 'SHA256SUMS.txt'

    Assert-FilePin $installer $Pins.installer_sha256 $Pins.installer_bytes 'ClipperSetup-0.9.14.exe'
    Assert-FilePin $manifestPath $Pins.manifest_sha256 $Pins.manifest_bytes 'ClipperManifest-0.9.14.json'
    Assert-FilePin $portable $Pins.portable_sha256 $Pins.portable_bytes 'clipper-0.9.14-windows-x64-native.zip'
    Assert-FilePin $versionedSums $Pins.checksums_sha256 $Pins.checksums_bytes 'SHA256SUMS-0.9.14.txt'
    Assert-FilePin $genericSums $Pins.checksums_sha256 $Pins.checksums_bytes 'SHA256SUMS.txt'
    $script:Checks['artifact_hash_pins'] = $true

    # --- Workflow artifact-fetch verification (independent local rehash) ---
    Assert-True (Test-Path -LiteralPath $ArtifactVerificationPath -PathType Leaf) "Artifact verification record is missing: $ArtifactVerificationPath"
    $script:ArtifactVerificationSha256 = Get-Sha256 $ArtifactVerificationPath
    $artifactVerification = Read-Json $ArtifactVerificationPath
    Assert-True ([int]$artifactVerification.schema -eq 1) 'Artifact verification record has an unsupported schema.'
    foreach ($pair in @(
        @('unsigned', $Pins.unsigned_artifact_id, $Pins.unsigned_artifact_name, $Pins.unsigned_artifact_digest, $Pins.unsigned_artifact_bytes, $Pins.original_build_run_id),
        @('static', $Pins.static_artifact_id, 'clipper-0.9.14-full-only-qa', $Pins.static_artifact_digest, '1172', $Pins.original_response_run_id)
    )) {
        $key = [string]$pair[0]
        $record = $artifactVerification.$key
        Assert-True ($null -ne $record) "Artifact verification record has no $key entry."
        Assert-True ([string]$record.id -ceq [string]$pair[1]) "$key artifact id mismatch."
        Assert-True ([string]$record.name -ceq [string]$pair[2]) "$key artifact name mismatch."
        Assert-True ([string]$record.api_digest -ceq ('sha256:' + [string]$pair[3])) "$key API digest mismatch."
        Assert-True ([string]$record.local_digest -ceq ('sha256:' + [string]$pair[3])) "$key local rehash mismatch."
        Assert-True ([int64]$record.api_bytes -eq [int64]$pair[4]) "$key API size mismatch."
        Assert-True ([int64]$record.local_bytes -eq [int64]$pair[4]) "$key local size mismatch."
        Assert-True ([string]$record.workflow_run_id -ceq [string]$pair[5]) "$key workflow run mismatch."
        Assert-True ([string]$record.head_sha -ceq $Pins.source_commit) "$key source commit mismatch."
        Assert-True ($record.ok -eq $true) "$key artifact verification did not report ok."
    }
    $script:ArtifactVerification = $artifactVerification
    $script:Checks['artifact_metadata'] = $true
    $script:Checks['artifact_archive_digest'] = $true
    $script:Checks['static_artifact_digest'] = $true
    Write-QaLog 'Workflow artifact metadata and local zip rehashes independently re-checked against the exact pins.'

    # --- Source tree: exact signed commit plus the reviewed QA-only fix ------
    $head = (& git -C $SourceRoot rev-parse HEAD | Out-String).Trim()
    Assert-True ($LASTEXITCODE -eq 0 -and $head -ceq $Pins.qa_source_commit) "Source HEAD '$head' is not $($Pins.qa_source_commit)."
    $dirty = @(& git -C $SourceRoot status --porcelain)
    Assert-True ($LASTEXITCODE -eq 0) 'git status failed in the source checkout.'
    Assert-True ($dirty.Count -eq 0) ('Source checkout is not clean: ' + ($dirty -join '; '))
    $fixParent = (& git -C $SourceRoot rev-parse "$($Pins.fix_commit)^" | Out-String).Trim()
    Assert-True ($LASTEXITCODE -eq 0 -and $fixParent -ceq $Pins.fix_parent) "Fix commit parent '$fixParent' is not $($Pins.fix_parent)."
    $fixChanged = @(& git -C $SourceRoot diff --name-only $Pins.fix_parent $Pins.fix_commit)
    Assert-True ($LASTEXITCODE -eq 0) 'Could not diff the reviewed QA-only fix commit.'
    $allowedFix = @(
        '.github/release/qa-packaged/run.ps1',
        'tests/test_packaged_qa_manifest_proof.py'
    )
    $unexpectedFix = @($fixChanged | Where-Object { $_ -notin $allowedFix })
    Assert-True ($unexpectedFix.Count -eq 0) "The QA-only fix commit changes unexpected paths: $($unexpectedFix -join ', ')"
    Assert-True ($fixChanged.Count -eq $allowedFix.Count) "The QA-only fix commit does not change exactly the reviewed two files: $($fixChanged -join ', ')"
    $script:Checks['source_tree_exact'] = $true
    $script:Checks['fix_delta_exact'] = $true

    # --- Exact detached signature over the exact checksum bytes ------------
    $tempRoot = $env:RUNNER_TEMP
    if (-not $tempRoot) { $tempRoot = [IO.Path]::GetTempPath() }
    $sigDir = Join-Path $tempRoot 'qa-supplement-signature'
    Remove-Item -LiteralPath $sigDir -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $sigDir | Out-Null
    $sumsCopy = Join-Path $sigDir 'SHA256SUMS-0.9.14.txt'
    Copy-Item -LiteralPath $versionedSums -Destination $sumsCopy -Force
    $sigPath = "$sumsCopy.sig"
    [IO.File]::WriteAllText($sigPath, $SignatureHex + "`n", (New-Object System.Text.ASCIIEncoding))
    Assert-True ([int64](Get-Item -LiteralPath $sigPath).Length -eq [int64]$Pins.signature_file_bytes) "Canonical signature is not $($Pins.signature_file_bytes) bytes."
    $sigSha = Get-Sha256 $sigPath
    Assert-True ($sigSha -ceq $Pins.signature_file_sha256) "Detached signature SHA-256 is $sigSha, expected $($Pins.signature_file_sha256)."
    $script:Checks['signature_file_pin'] = $true

    $python = (Get-Command python -ErrorAction Stop).Source
    $signRelease = Join-Path $SourceRoot 'packaging\sign_release.py'
    Assert-True (Test-Path -LiteralPath $signRelease -PathType Leaf) "The reviewed verifier is missing: $signRelease"
    $verifyOut = (& $python $signRelease verify $sumsCopy --public-key $Pins.public_key 2>&1 | Out-String).Trim()
    Assert-True ($LASTEXITCODE -eq 0) "The detached signature did not verify with the pinned key: $verifyOut"
    Assert-True ($verifyOut -match 'signature OK') "The verifier did not report signature OK: $verifyOut"
    Write-QaLog 'Detached Ed25519 signature verified over the exact 653-byte SHA256SUMS-0.9.14.txt.'
    $script:Checks['signature_verified'] = $true

    $sums = Read-ChecksumMap $versionedSums
    $generic = Read-ChecksumMap $genericSums
    Assert-True ($sums.Count -eq $generic.Count) 'The two checksum files list different counts.'
    foreach ($name in $sums.Keys) {
        Assert-True ($generic.ContainsKey($name) -and $generic[$name] -ceq $sums[$name]) "Checksum files disagree about $name."
    }
    foreach ($pair in @(
        @('ClipperSetup-0.9.14.exe', $Pins.installer_sha256),
        @('ClipperManifest-0.9.14.json', $Pins.manifest_sha256),
        @('clipper-0.9.14-windows-x64-native.zip', $Pins.portable_sha256)
    )) {
        Assert-True ($sums.ContainsKey([string]$pair[0])) "Signed checksums have no entry for $($pair[0])."
        Assert-True ($sums[[string]$pair[0]] -ceq [string]$pair[1]) "Signed checksums disagree with the pinned hash for $($pair[0])."
    }
    $script:Checks['checksums_exact'] = $true

    # --- Plan/build/static bindings ---------------------------------------
    Assert-FilePin (Join-Path $evidenceDir 'release-plan.json') $Pins.plan_sha256 '648' 'release-plan.json'
    Assert-FilePin (Join-Path $evidenceDir 'build-report.json') $Pins.build_report_sha256 '2203' 'build-report.json'
    $plan = Read-Json (Join-Path $evidenceDir 'release-plan.json')
    Assert-True ([string]$plan.source_commit -ceq $Pins.source_commit) 'Plan source commit mismatch.'
    Assert-True ([string]$plan.version -ceq $Pins.version) 'Plan version mismatch.'
    Assert-True ([string]$plan.mode -ceq $Pins.mode) 'Plan mode mismatch.'
    Assert-True ([string]$plan.release_tag -ceq $Pins.release_tag) 'Plan release tag mismatch.'
    Assert-True ([string]$plan.public_key -ceq $Pins.public_key) 'Plan public key mismatch.'
    Assert-True ([string]$plan.run_id -ceq $Pins.original_build_run_id) 'Plan run id is not the original build run.'
    $script:Checks['plan_binding'] = $true

    $buildReport = Read-Json (Join-Path $evidenceDir 'build-report.json')
    Assert-True ([string]$buildReport.kind -ceq 'clipper-unsigned-build') 'Not an unsigned build report.'
    Assert-True ($buildReport.signed -eq $false) 'The unsigned build report claims to be signed.'
    Assert-True ([string]$buildReport.source_commit -ceq $Pins.source_commit) 'Build report source commit mismatch.'
    Assert-True ([string]$buildReport.version -ceq $Pins.version) 'Build report version mismatch.'
    Assert-True ([string]$buildReport.mode -ceq $Pins.mode) 'Build report mode mismatch.'
    Assert-True ([string]$buildReport.public_key -ceq $Pins.public_key) 'Build report public key mismatch.'
    Assert-True ([string]$buildReport.plan_sha256 -ceq $Pins.plan_sha256) 'Build report plan hash mismatch.'
    $script:Checks['build_report_binding'] = $true

    $staticReportPath = Join-Path $StaticRoot 'qa-static-report.json'
    $static = Read-Json $staticReportPath
    Assert-True ([string]$static.kind -ceq 'clipper-signed-static-qa') 'Not a signed static QA report.'
    Assert-True ($static.passed -eq $true) 'Signed static QA did not pass.'
    Assert-True ([string]$static.source_commit -ceq $Pins.source_commit) 'Static QA source commit mismatch.'
    Assert-True ([string]$static.version -ceq $Pins.version) 'Static QA version mismatch.'
    Assert-True ([string]$static.mode -ceq $Pins.mode) 'Static QA mode mismatch.'
    Assert-True ([string]$static.release_tag -ceq $Pins.release_tag) 'Static QA release tag mismatch.'
    Assert-True ([string]$static.public_key -ceq $Pins.public_key) 'Static QA public key mismatch.'
    Assert-True ([string]$static.plan_sha256 -ceq $Pins.plan_sha256) 'Static QA plan hash mismatch.'
    Assert-True ([string]$static.build_report_sha256 -ceq $Pins.build_report_sha256) 'Static QA build report hash mismatch.'
    foreach ($pair in @(
        @('ClipperSetup-0.9.14.exe', $Pins.installer_sha256, $Pins.installer_bytes),
        @('ClipperManifest-0.9.14.json', $Pins.manifest_sha256, $Pins.manifest_bytes),
        @('clipper-0.9.14-windows-x64-native.zip', $Pins.portable_sha256, $Pins.portable_bytes)
    )) {
        $asset = $static.assets.PSObject.Properties[[string]$pair[0]]
        Assert-True ($null -ne $asset) "Static QA has no asset record for $($pair[0])."
        Assert-True ([string]$asset.Value.sha256 -ceq [string]$pair[1]) "Static QA digest mismatch for $($pair[0])."
        Assert-True ([int64]$asset.Value.bytes -eq [int64]$pair[2]) "Static QA size mismatch for $($pair[0])."
    }
    $script:Checks['static_qa_binding'] = $true

    # --- Exact production helper + pure focused regression ----------------
    # The helper is extracted from the reviewed 5e5ec9a production harness,
    # after pinning the whole production file blob and the extracted function
    # text. It is then executed in this scope (Assert-True / Assert-Hex64,
    # $script:Python and $script:RepoRoot are available) for the real proof.
    $script:Python = $python
    $script:RepoRoot = $SourceRoot
    $productionHarness = Join-Path $SourceRoot '.github\release\qa-packaged\run.ps1'
    $helperText = Get-ProductionFunctionText `
        -Path $productionHarness `
        -Name 'Get-ManifestLeftovers' `
        -ExpectedBlobSha $Pins.helper_blob_sha `
        -ExpectedFunctionSha256 $Pins.helper_function_sha256
    Invoke-Expression $helperText
    Assert-True ([bool](Get-Command Get-ManifestLeftovers -ErrorAction SilentlyContinue)) 'The extracted Get-ManifestLeftovers function is not callable.'
    $script:Checks['helper_extracted'] = $true

    $regRoot = Join-Path $tempRoot 'qa-supplement-helper-regression'
    Remove-Item -LiteralPath $regRoot -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $regRoot | Out-Null
    $sentinelRoot = Join-Path $regRoot 'sentinel-only'
    $oneManagedRoot = Join-Path $regRoot 'one-managed'
    New-Item -ItemType Directory -Force -Path $sentinelRoot | Out-Null
    New-Item -ItemType Directory -Force -Path $oneManagedRoot | Out-Null
    [IO.File]::WriteAllText((Join-Path $sentinelRoot 'keep-me.txt'), "sentinel`n", (New-Object System.Text.UTF8Encoding($false)))
    [IO.File]::WriteAllText((Join-Path $oneManagedRoot 'keep-me.txt'), "sentinel`n", (New-Object System.Text.UTF8Encoding($false)))
    [IO.File]::WriteAllText((Join-Path $oneManagedRoot 'BUILD_INFO.txt'), "managed`n", (New-Object System.Text.UTF8Encoding($false)))

    $sentinelLeft = @(Get-ManifestLeftovers -ManifestPath $manifestPath -ExpectedSha256 $Pins.manifest_sha256 -ExpectedVersion $Pins.version -Root $sentinelRoot)
    Assert-True ($sentinelLeft.Count -eq 0) "The path-string false positive returned $($sentinelLeft.Count) leftover(s) for a sentinel-only tree."
    $script:HelperRegression['path_string_false_positive_absent'] = $true

    $managedLeft = @(Get-ManifestLeftovers -ManifestPath $manifestPath -ExpectedSha256 $Pins.manifest_sha256 -ExpectedVersion $Pins.version -Root $oneManagedRoot)
    Assert-True ($managedLeft.Count -eq 1 -and [string]$managedLeft[0] -ceq 'BUILD_INFO.txt') "The helper did not identify exactly BUILD_INFO.txt (got: $($managedLeft -join ', '))."
    $script:HelperRegression['true_managed_leftover_detected'] = $true

    $tamperedManifest = Join-Path $regRoot 'ClipperManifest-tampered.json'
    Copy-Item -LiteralPath $manifestPath -Destination $tamperedManifest -Force
    [IO.File]::AppendAllText($tamperedManifest, ' ')
    $script:HelperRegression['tampered_manifest_rejected'] = Expect-HelperFailure -Label 'Tampered manifest' -Pattern 'manifest bytes changed' -Action {
        Get-ManifestLeftovers -ManifestPath $tamperedManifest -ExpectedSha256 $Pins.manifest_sha256 -ExpectedVersion $Pins.version -Root $sentinelRoot
    }
    $script:HelperRegression['wrong_version_rejected'] = Expect-HelperFailure -Label 'Wrong-version manifest' -Pattern 'not 0\.0\.0' -Action {
        Get-ManifestLeftovers -ManifestPath $manifestPath -ExpectedSha256 $Pins.manifest_sha256 -ExpectedVersion '0.0.0' -Root $sentinelRoot
    }
    $script:HelperRegression['missing_manifest_rejected'] = Expect-HelperFailure -Label 'Missing manifest' -Pattern 'manifest is missing' -Action {
        Get-ManifestLeftovers -ManifestPath (Join-Path $regRoot 'missing.json') -ExpectedSha256 $Pins.manifest_sha256 -ExpectedVersion $Pins.version -Root $sentinelRoot
    }
    $script:Checks['helper_regression'] = $true
    $script:ManagedFiles = [int]$Pins.manifest_file_count
    $manifestSummary = Read-Json $manifestPath
    Assert-True ([int]$manifestSummary.file_count -eq [int]$Pins.manifest_file_count) "Manifest file_count is $($manifestSummary.file_count), expected $($Pins.manifest_file_count)."
    Assert-True ([int64]$manifestSummary.total_bytes -eq [int64]$Pins.manifest_total_bytes) "Manifest total_bytes is $($manifestSummary.total_bytes), expected $($Pins.manifest_total_bytes)."
    Write-QaLog 'Production Get-ManifestLeftovers extracted, blob/text pinned, and focused regressions passed.'

    # --- Clean disposable runner ------------------------------------------
    $script:InstallDir = Join-Path $env:LOCALAPPDATA 'Programs\Clipper'
    $script:LauncherDir = Join-Path $env:LOCALAPPDATA 'Programs\ClipperLauncher'
    $script:UserStateDir = Join-Path $env:LOCALAPPDATA 'Clipper'
    $script:InstallExe = Join-Path $script:InstallDir 'Clipper.exe'
    $uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper'
    $primaryKey = 'HKCU:\Software\Clipper'
    $appPathsKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe'
    $hatermediaKey = 'HKCU:\Software\hatermedia\Clipper'

    $cleanProblems = New-Object System.Collections.ArrayList
    foreach ($key in @($uninstallKey, $primaryKey, $appPathsKey, $hatermediaKey)) {
        if (Test-Path -LiteralPath $key) { [void]$cleanProblems.Add('existing registry key ' + $key) }
    }
    foreach ($dir in @($script:InstallDir, $script:LauncherDir, $script:UserStateDir)) {
        if (Test-Path -LiteralPath $dir) { [void]$cleanProblems.Add('existing path ' + $dir) }
    }
    foreach ($name in @('Clipper', 'ClipperLauncher', 'Uninstall')) {
        if (@(Get-Process -Name $name -ErrorAction SilentlyContinue).Count -gt 0) { [void]$cleanProblems.Add('existing process ' + $name) }
    }
    if (@(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like 'Au_*' }).Count -gt 0) {
        [void]$cleanProblems.Add('existing Au_ uninstaller process')
    }
    Assert-True ($cleanProblems.Count -eq 0) ('The hosted runner is not clean: ' + ($cleanProblems -join ' | '))
    $script:Checks['clean_runner'] = $true

    # --- Install the exact signed installer -------------------------------
    Write-QaLog 'Installing the exact signed ClipperSetup-0.9.14.exe silently'
    $script:InstallAttempted = $true
    $proc = Start-Process -FilePath $installer -ArgumentList '/S' -PassThru
    Wait-ForExit $proc 900 'candidate installer 0.9.14'
    $script:InstallerExitCode = [int]$proc.ExitCode
    Assert-True ($proc.ExitCode -eq 0) "Installer exited with code $($proc.ExitCode)."
    $proc.Dispose()

    Assert-True (Test-Path -LiteralPath $script:InstallExe -PathType Leaf) "Installer did not create $($script:InstallExe)."
    $script:InstalledClipperSha256 = Get-Sha256 $script:InstallExe
    $info = (Get-Item -LiteralPath $script:InstallExe).VersionInfo
    Assert-True ($info.FileVersion -ceq $Pins.version -and $info.ProductVersion -ceq $Pins.version) "Installed version is FileVersion '$($info.FileVersion)' / ProductVersion '$($info.ProductVersion)', expected $($Pins.version)."
    Assert-True (Test-Path -LiteralPath $uninstallKey) 'Installer did not write the uninstall registry entry.'
    $entry = Get-ItemProperty -LiteralPath $uninstallKey
    Assert-True ($entry.DisplayVersion -ceq $Pins.version) "DisplayVersion is '$($entry.DisplayVersion)', expected $($Pins.version)."
    Assert-True ($entry.InstallLocation -ceq $script:InstallDir) "InstallLocation is '$($entry.InstallLocation)', expected '$($script:InstallDir)'."
    Assert-True (Test-Path -LiteralPath $primaryKey) 'Installer did not write Software\Clipper.'
    $primary = Get-ItemProperty -LiteralPath $primaryKey
    Assert-True ($primary.Version -ceq $Pins.version) "Software\Clipper Version is '$($primary.Version)', expected $($Pins.version)."
    Assert-True (Test-Path -LiteralPath $appPathsKey) 'Installer did not write the App Paths entry.'
    $buildInfo = Join-Path $script:InstallDir 'BUILD_INFO.txt'
    Assert-True (Test-Path -LiteralPath $buildInfo -PathType Leaf) 'Installed BUILD_INFO.txt is missing.'
    $buildLines = @(Get-Content -LiteralPath $buildInfo)
    Assert-True ($buildLines -contains "Clipper $($Pins.version)") 'Installed BUILD_INFO.txt does not report the exact version.'
    Assert-True ($buildLines -contains "Commit: $($Pins.source_commit)") 'Installed BUILD_INFO.txt does not report the exact source commit.'
    $script:Checks['install'] = $true
    $script:Checks['installed_metadata'] = $true

    $launcherMetaPath = Join-Path $evidenceDir 'ClipperLauncher.build.json'
    $launcherMeta = Read-Json $launcherMetaPath
    Assert-True ([int]$launcherMeta.schema -eq 1) 'Unsupported launcher metadata schema.'
    Assert-True ([string]$launcherMeta.entry -ceq 'ClipperLauncher.exe') 'Launcher metadata has an unexpected entry point.'
    $launcherKeys = @($launcherMeta.pinned_public_keys | ForEach-Object { ([string]$_).ToLowerInvariant() })
    Assert-True ($launcherKeys.Count -eq 1 -and $launcherKeys[0] -ceq $Pins.public_key) 'The launcher does not pin the exact release key.'
    $installedLauncherExe = Join-Path $script:LauncherDir 'ClipperLauncher.exe'
    $installedLauncherConfig = Join-Path $script:LauncherDir 'launcher.json'
    $installedLauncherMeta = Join-Path $script:LauncherDir 'ClipperLauncher.build.json'
    foreach ($path in @($installedLauncherExe, $installedLauncherConfig, $installedLauncherMeta)) {
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "The provisioned launcher is missing $path."
    }
    Assert-True ((Get-Sha256 $installedLauncherMeta) -ceq (Get-Sha256 $launcherMetaPath)) 'The installed launcher build metadata differs from the signed evidence.'
    $expectedLauncherFiles = @{}
    foreach ($file in @($launcherMeta.files)) {
        $relative = [string]$file.path
        $expectedLauncherFiles[(($relative -replace '\\', '/').ToLowerInvariant())] = $true
        $path = Join-Path $script:LauncherDir ($relative -replace '/', '\')
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "The installed launcher is missing $relative."
        Assert-True ([int64](Get-Item -LiteralPath $path).Length -eq [int64]$file.bytes) "Installed launcher size mismatch for $relative."
        Assert-True ((Get-Sha256 $path) -ceq ([string]$file.sha256).ToLowerInvariant()) "Installed launcher hash mismatch for $relative."
    }
    foreach ($item in @(Get-ChildItem -LiteralPath $script:LauncherDir -Recurse -File -Force)) {
        $relative = $item.FullName.Substring($script:LauncherDir.Length).TrimStart('\').Replace('\', '/')
        if ($relative -cin @('launcher.json', 'ClipperLauncher.build.json')) { continue }
        Assert-True ($expectedLauncherFiles.ContainsKey($relative.ToLowerInvariant())) "The installed launcher has an unexpected file: $relative"
    }
    $launcherConfig = Get-Content -LiteralPath $installedLauncherConfig -Raw | ConvertFrom-Json
    Assert-True ([string]$launcherConfig.install_dir -ieq $script:InstallDir) 'launcher.json does not point at the install directory.'
    Assert-True ([string]$launcherConfig.transaction_root -ieq $script:UserStateDir) 'launcher.json does not point at the user state root.'
    foreach ($name in @('ClipperLauncher.exe', 'launcher.json', 'ClipperLauncher.build.json')) {
        $script:LauncherKeyFiles[$name] = Get-Sha256 (Join-Path $script:LauncherDir $name)
    }
    $script:LauncherTreeSha256 = Get-TreeDigest $script:LauncherDir
    $script:Checks['launcher_installed'] = $true
    Write-QaLog "Installed version, registry, BUILD_INFO and stable launcher verified (launcher tree $($script:LauncherTreeSha256))."

    # --- Plant exact user sentinels ---------------------------------------
    Write-QaLog 'Planting exact user sentinels in the install tree and user state root'
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $stamp = [DateTime]::UtcNow.ToString('o')
    New-Item -ItemType Directory -Force -Path (Join-Path $script:InstallDir 'userdata') | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $script:InstallDir 'bin') | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $script:InstallDir 'licenses') | Out-Null
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'keep-me.txt'), "clipper-qa-sentinel $stamp`n", $utf8)
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'userdata\notes.txt'), "clipper-qa-notes $stamp`n", $utf8)
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'bin\user-sentinel.txt'), "clipper-qa-bin $stamp`n", $utf8)
    [IO.File]::WriteAllText((Join-Path $script:InstallDir 'licenses\user-sentinel.txt'), "clipper-qa-license $stamp`n", $utf8)
    New-Item -ItemType Directory -Force -Path (Join-Path $script:UserStateDir 'qacheck-user-state') | Out-Null
    [IO.File]::WriteAllBytes((Join-Path $script:UserStateDir 'qacheck-user-state\sentinel.bin'), [byte[]](1..64))
    $installSentinelMap = Get-SentinelMap -Relative $script:SentinelRelative -Root $script:InstallDir
    $txnSentinelMap = Get-SentinelMap -Relative $script:SentinelTxnRelative -Root $script:UserStateDir
    foreach ($key in $installSentinelMap.Keys) {
        $script:SentinelHashes[('install/' + $key)] = $installSentinelMap[$key]
        Assert-True ($null -ne $installSentinelMap[$key]) "Sentinel was not written: $key"
    }
    foreach ($key in $txnSentinelMap.Keys) {
        $script:SentinelHashes[('user-state/' + $key)] = $txnSentinelMap[$key]
        Assert-True ($null -ne $txnSentinelMap[$key]) "User-state sentinel was not written: $key"
    }
    $script:SentinelExpected = @{ install = $installSentinelMap; txn = $txnSentinelMap }
    $script:Checks['sentinels_planted'] = $true

    # --- Silent uninstall with bounded state poll -------------------------
    $uninstaller = Join-Path $script:InstallDir 'Uninstall.exe'
    Assert-True (Test-Path -LiteralPath $uninstaller -PathType Leaf) "Uninstaller is missing: $uninstaller"
    $script:UninstallerSha256 = Get-Sha256 $uninstaller
    Write-QaLog "Running $uninstaller /S (sha256 $($script:UninstallerSha256))"
    $script:UninstallAttempted = $true
    $proc = Start-Process -FilePath $uninstaller -ArgumentList '/S' -PassThru
    try {
        if (-not $proc.WaitForExit(120000)) {
            Write-QaLog 'Uninstaller launcher did not exit within 120s; verifying removal state instead.'
        }
        else {
            $script:UninstallExitCode = [int]$proc.ExitCode
            Write-QaLog "Uninstaller launcher exit code: $($proc.ExitCode)"
        }
    }
    catch {
        Write-QaLog "Could not read the uninstaller launcher exit state ($($_.Exception.Message)); verifying removal state instead."
    }
    finally {
        try { $proc.Dispose() } catch { }
    }

    $deadline = (Get-Date).AddSeconds(300)
    do {
        Start-Sleep -Milliseconds 500
        $leftover = @()
        if (Test-Path -LiteralPath $script:InstallExe) { $leftover += 'Clipper.exe' }
        if (Test-Path -LiteralPath $uninstaller) { $leftover += 'Uninstall.exe' }
        if (Test-Path -LiteralPath (Join-Path $script:InstallDir '_internal')) { $leftover += '_internal' }
        if (Test-Path -LiteralPath $uninstallKey) { $leftover += 'uninstall registry key' }
        if (Test-Path -LiteralPath $primaryKey) { $leftover += 'Software\Clipper registry key' }
        if (Test-Path -LiteralPath $appPathsKey) { $leftover += 'App Paths registry entry' }
        if (Test-Path -LiteralPath $hatermediaKey) { $leftover += 'hatermedia registry key' }
        if (Test-Path -LiteralPath $script:LauncherDir) { $leftover += 'stable launcher directory' }
        $uninstallProcs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Uninstall' -or $_.ProcessName -like 'Au_*' })
    } while (($leftover.Count -gt 0 -or $uninstallProcs.Count -gt 0) -and (Get-Date) -lt $deadline)

    Assert-True ($leftover.Count -eq 0) "Uninstall of Clipper $($Pins.version) did not remove: $($leftover -join ', ')."
    Assert-True ($uninstallProcs.Count -eq 0) "An uninstaller process was still running after 300 seconds: $($uninstallProcs[0].ProcessName)."
    $script:Checks['uninstall'] = $true

    # --- Production helper managed-file proof -----------------------------
    # Get-ManifestLeftovers is the exact reviewed 5e5ec9a production function,
    # extracted above after blob/function-text pinning. It validates the
    # authenticated manifest bytes before enumerating anything.
    $remaining = @(Get-ManifestLeftovers -ManifestPath $manifestPath -ExpectedSha256 $Pins.manifest_sha256 -ExpectedVersion $Pins.version -Root $script:InstallDir)
    $script:RemainingManagedFiles = @($remaining)
    if ($script:RemainingManagedFiles.Count -gt 0) {
        throw "Uninstall left payload-managed files behind: $($script:RemainingManagedFiles | Select-Object -First 5 | ForEach-Object { $_ })"
    }
    $script:Checks['managed_files_removed'] = $true
    Write-QaLog "The pinned production Get-ManifestLeftovers helper proved all $($script:ManagedFiles) signed-manifest payload paths absent after uninstall."

    Assert-True (-not (Test-Path -LiteralPath $script:LauncherDir)) "Uninstall left the stable launcher directory: $($script:LauncherDir)"
    $script:Checks['launcher_removed'] = $true

    foreach ($key in @($uninstallKey, $primaryKey, $appPathsKey, $hatermediaKey)) {
        Assert-True (-not (Test-Path -LiteralPath $key)) "Uninstall left registry key: $key"
    }
    $script:Checks['registry_removed'] = $true

    Assert-SentinelMap -Expected $script:SentinelExpected.install -Root $script:InstallDir -Label 'Uninstall'
    Assert-SentinelMap -Expected $script:SentinelExpected.txn -Root $script:UserStateDir -Label 'Uninstall'
    $script:Checks['sentinels_preserved'] = $true

    # Prove the install tree now contains only the planted sentinels (and their
    # ancestor folders). This catches a payload file the manifest enumeration
    # might miss while still allowing the exact user files to survive.
    $remainingFiles = @(Get-ChildItem -LiteralPath $script:InstallDir -Recurse -File -Force -ErrorAction Stop | ForEach-Object {
        $_.FullName.Substring($script:InstallDir.Length).TrimStart('\').Replace('\', '/')
    })
    $script:RemainingInstallFiles = $remainingFiles
    $expected = @($script:SentinelRelative | ForEach-Object { $_ -replace '\\', '/' })
    $unexpected = @($remainingFiles | Where-Object { $_ -notin $expected })
    Assert-True ($unexpected.Count -eq 0) "Uninstall left unexpected install-tree files: $($unexpected -join ', ')"
    $remainingDirs = @(Get-ChildItem -LiteralPath $script:InstallDir -Recurse -Directory -Force -ErrorAction Stop | ForEach-Object {
        $_.FullName.Substring($script:InstallDir.Length).TrimStart('\').Replace('\', '/')
    })
    $script:RemainingInstallDirs = $remainingDirs
    $script:RemainingTreeSha256 = Get-TreeDigest $script:InstallDir
    $allowedDirs = @('userdata', 'bin', 'licenses')
    $unexpectedDirs = @($remainingDirs | Where-Object { $_ -notin $allowedDirs })
    Assert-True ($unexpectedDirs.Count -eq 0) "Uninstall left unexpected install-tree directories: $($unexpectedDirs -join ', ')"

    Write-QaLog 'Uninstall verified: signed-manifest payload, launcher and registry removed; exact user sentinels preserved.'
}
catch {
    Add-Failure $_.Exception.Message
    Write-QaLog ('STACK: ' + $_.ScriptStackTrace)
    Write-Host "::error::$($_.Exception.Message)"
}
finally {
    if ($script:InstallAttempted -and -not $script:Checks['uninstall'] -and (Test-Path -LiteralPath (Join-Path $script:InstallDir 'Uninstall.exe') -PathType Leaf)) {
        Write-QaLog 'Cleanup: the uninstall was not proved; attempting the shipped uninstaller once more.'
        try {
            $proc = Start-Process -FilePath (Join-Path $script:InstallDir 'Uninstall.exe') -ArgumentList '/S' -PassThru
            if (-not $proc.WaitForExit(120000)) { Write-QaLog 'Cleanup uninstaller did not exit within 120s.' }
            $proc.Dispose()
        }
        catch { Write-QaLog "Cleanup uninstaller failed: $($_.Exception.Message)" }
    }
    if ($script:InstallAttempted) {
        $stopped = Stop-QaProcesses
        if ($stopped -gt 0) { Write-QaLog "Cleanup stopped $stopped Clipper/uninstaller process(es)." }
    }
    $ok = Write-Report
    if ($transcript) { try { Stop-Transcript | Out-Null } catch { } }
}

if ($ok) { exit 0 } else { exit 1 }
