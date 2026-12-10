# Collect the unsigned 0.9.13 build outputs, compact assets, hashes, and source
# identity into a layout that is uploaded as three artifacts and later consumed
# by the trusted sign step. Read-only with respect to source; it moves build
# outputs.
#
# Output layout:
#   <OutDir>\build\      installer, portable zip, manifest, compact set, checksum pair
#   <OutDir>\dist\       clipper-<version>-target-dist.zip (the exact tree)
#   <OutDir>\evidence\   hashes, identity, logs, BUILD_INFO, launcher metadata

param(
    [Parameter(Mandatory = $true)][string]$RepoRoot,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [Parameter(Mandatory = $true)][string]$EvidenceDir,
    [string]$BridgeVersion = ""
)

$ErrorActionPreference = 'Stop'

function Fail([string]$Message) {
    Write-Host "::error::$Message"
    exit 1
}

function Hash([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$buildDir = Join-Path $OutDir 'build'
$distOut = Join-Path $OutDir 'dist'
$evidenceOut = Join-Path $OutDir 'evidence'
foreach ($dir in @($buildDir, $distOut, $evidenceOut)) { New-Item -ItemType Directory -Force $dir | Out-Null }

$release = Join-Path $RepoRoot 'packaging\release'
$dist = Join-Path $RepoRoot 'packaging\desktop-dist\Clipper'
$python = Join-Path $RepoRoot '.venv\Scripts\python.exe'

$artifacts = [ordered]@{
    installer = Join-Path $release "ClipperSetup-$Version.exe"
    portable  = Join-Path $release "clipper-$Version-windows-x64-native.zip"
    manifest  = Join-Path $release "ClipperManifest-$Version.json"
    sums      = Join-Path $release "SHA256SUMS-$Version.txt"
    generic   = Join-Path $release 'SHA256SUMS.txt'
}
if ($BridgeVersion) {
    $artifacts.payload = Join-Path $release "ClipperPayload-$Version.zip"
    $artifacts.envelope = Join-Path $release "ClipperPayload-$Version.json"
    $artifacts.base_manifest = Join-Path $release "ClipperManifest-$BridgeVersion.json"
}
foreach ($name in $artifacts.Keys) {
    if (-not (Test-Path -LiteralPath $artifacts[$name] -PathType Leaf)) {
        Fail "Missing build artefact ($name): $($artifacts[$name])"
    }
}
if (Test-Path -LiteralPath "$($artifacts.sums).sig") {
    Fail "A signature exists next to the checksums; this build must be unsigned."
}
if (-not (Test-Path -LiteralPath $dist -PathType Container)) { Fail "Target dist tree is missing: $dist" }
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { Fail "Build venv python is missing." }

# 1. Payload parity: the manifest must describe the tree that was packaged.
& $python (Join-Path $RepoRoot 'packaging\check_payload_parity.py') verify `
    --manifest $artifacts.manifest --installed $dist 2>&1 |
    Tee-Object -FilePath (Join-Path $EvidenceDir 'payload-parity.log')
if ($LASTEXITCODE -ne 0) { Fail "Installed tree does not match the same-build manifest." }

# 1b. The registry guard must have run in the source suite; it is the proof the
# suite did not write real HKCU version metadata on the runner.
$junit = Join-Path $EvidenceDir 'pytest.xml'
if (-not (Test-Path -LiteralPath $junit -PathType Leaf)) { Fail "pytest.xml is missing; the source suite did not report." }
$junitText = Get-Content -LiteralPath $junit -Raw
if ($junitText -notmatch 'test_registry_guard') { Fail "tests/test_registry_guard.py did not run." }
if ($junitText -match 'failures="[1-9]' -or $junitText -match 'errors="[1-9]') {
    Fail "pytest reported failures or errors in the JUnit output."
}

# 2. Hashes of the artefacts that will be staged and signed later.
$hashLines = [System.Collections.Generic.List[string]]::new()
$hashLines.Add("# Clipper $Version unsigned QA build")
foreach ($name in $artifacts.Keys) {
    $path = $artifacts[$name]
    $hashLines.Add(("{0}  {1}  {2}" -f (Hash $path), (Get-Item -LiteralPath $path).Length, (Split-Path -Leaf $path)))
}

# 3. Deterministic tree digest for the target payload tree.
$treeFiles = @(Get-ChildItem -LiteralPath $dist -Recurse -File | Sort-Object FullName)
$treeBytes = 0
$treeLines = @()
foreach ($file in $treeFiles) {
    $relative = $file.FullName.Substring($dist.Length + 1).Replace('\', '/')
    $treeBytes += $file.Length
    $treeLines += ("{0}  {1}  {2}" -f (Hash $file.FullName), $file.Length, $relative)
}
$treeDigest = [System.Security.Cryptography.SHA256]::Create()
$treePayload = [System.Text.Encoding]::UTF8.GetBytes(($treeLines -join "`n"))
$treeHash = -join ($treeDigest.ComputeHash($treePayload) | ForEach-Object { $_.ToString('x2') })
$treeDigest.Dispose()
$hashLines.Add(("tree  {0} files  {1} bytes  sha256:{2}  packaging/desktop-dist/Clipper" -f $treeFiles.Count, $treeBytes, $treeHash))
$hashLines | Set-Content -LiteralPath (Join-Path $EvidenceDir 'hashes.txt') -Encoding utf8

# 4. BUILD_INFO and launcher provenance.
$buildInfo = Join-Path $dist 'BUILD_INFO.txt'
if (-not (Test-Path -LiteralPath $buildInfo -PathType Leaf)) { Fail "BUILD_INFO.txt is missing from the payload." }
Copy-Item -LiteralPath $buildInfo -Destination (Join-Path $EvidenceDir 'BUILD_INFO.txt') -Force
$buildInfoText = Get-Content -LiteralPath $buildInfo -Raw
$commit = (& git -C $RepoRoot rev-parse HEAD | Out-String).Trim()
if ($buildInfoText -notmatch "(?m)^Clipper $([regex]::Escape($Version))\r?$") {
    Fail "BUILD_INFO.txt does not report Clipper $Version."
}
if ($buildInfoText -notmatch "(?m)^Commit: $([regex]::Escape($commit))\r?$") {
    Fail "BUILD_INFO.txt does not record the candidate commit $commit."
}

# 5. Evidence bundle.
$identity = Get-Content -LiteralPath (Join-Path $EvidenceDir 'identity.json') -Raw | ConvertFrom-Json
$evidence = [ordered]@{
    version = $Version
    signed = $false
    candidate_commit = $commit
    candidate_branch = $identity.candidate_branch
    repository = $identity.repository
    artifacts = @{}
    target_dist = [ordered]@{ files = $treeFiles.Count; bytes = $treeBytes; digest = "sha256:$treeHash" }
    collected_at_utc = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
}
foreach ($name in $artifacts.Keys) {
    $path = $artifacts[$name]
    $evidence.artifacts[(Split-Path -Leaf $path)] = [ordered]@{
        bytes = (Get-Item -LiteralPath $path).Length
        sha256 = (Hash $path)
    }
}
$evidence | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'evidence.json') -Encoding utf8

# 6. Move the uploadable outputs into the artifact layout.
foreach ($name in $artifacts.Keys) {
    Move-Item -LiteralPath $artifacts[$name] -Destination (Join-Path $buildDir (Split-Path -Leaf $artifacts[$name])) -Force
}
foreach ($file in @('build_desktop.log', 'build_installer.log', 'nsis-verbose.log', 'pytest.log', 'payload-parity.log', 'pip-freeze.txt', 'identity.json', 'evidence.json', 'hashes.txt', 'BUILD_INFO.txt', 'ClipperLauncher.build.json', 'launcher-bundle-dir.txt', 'compact-stage.json', 'compact-verify.json')) {
    $source = Join-Path $EvidenceDir $file
    if (Test-Path -LiteralPath $source -PathType Leaf) {
        Copy-Item -LiteralPath $source -Destination (Join-Path $evidenceOut $file) -Force
    }
}

# 7. Zip the exact target tree so the trusted machine can re-derive the payload.
$distZip = Join-Path $distOut "clipper-$Version-target-dist.zip"
Compress-Archive -Path (Join-Path $dist '*') -DestinationPath $distZip -CompressionLevel Optimal -Force
$distHash = Hash $distZip
$hashLines.Add(("{0}  {1}  {2}" -f $distHash, (Get-Item -LiteralPath $distZip).Length, (Split-Path -Leaf $distZip)))
$hashLines | Set-Content -LiteralPath (Join-Path $evidenceOut 'hashes.txt') -Encoding utf8
$hashLines | Set-Content -LiteralPath (Join-Path $EvidenceDir 'hashes.txt') -Encoding utf8

Write-Host "Collected $($artifacts.Count) artefacts and a $($treeFiles.Count)-file target tree."
Write-Host "Target dist digest: sha256:$treeHash"
Write-Host "Target dist zip: $distZip (sha256 $distHash)"
exit 0
