# Publish one already signed and QA-passed release.
#
# Publication is a separate manual workflow behind an admin-controlled
# repository variable and a GitHub environment. This script never creates a
# tag, never overwrites an asset, and never publishes without:
#   * the exact signed artifact from the referenced successful run;
#   * a passed signed-static QA report;
#   * a passed packaged QA report proving install, smoke-test, uninstall,
#     payload/launcher/portable parity and user sentinels (plus the compact
#     apply/relaunch/fallback runtime checks in compact mode), all as strict
#     booleans, bound to the signed evidence;
#   * a remote tag that still resolves to the exact source commit.
#
# It uploads a draft first, re-downloads and hashes every asset, and only then
# clears the draft flag. A failure leaves a non-public draft behind.

param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$QaDir,
    [Parameter(Mandatory = $true)][string]$PlanArtifactPath,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$ReleaseTag,
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [Parameter(Mandatory = $true)][string]$OutDir
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release-common.ps1')

Assert-ReleaseContext -ForbidSigningKey
Assert-True ($Version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+$') "Invalid version '$Version'."
Assert-True ($Mode -cin @('full-only', 'compact')) "Invalid mode '$Mode'."
Assert-FullCommit $SourceCommit 'SourceCommit'
Assert-True ($ReleaseTag -ceq "v$Version") "ReleaseTag must be v$Version."
Assert-Hex64 $ExpectedPublicKey 'ExpectedPublicKey'
$ExpectedPublicKey = $ExpectedPublicKey.ToLowerInvariant()
$token = Get-EnvValue 'GH_TOKEN'
Assert-True ([bool]$token) "GH_TOKEN is required for the publication job."
$repo = $script:ExpectedRepository

$releaseDir = Join-Path $SignedRoot 'release'
$evidenceDir = Join-Path $SignedRoot 'evidence'
$reportPath = Join-Path $evidenceDir 'signing-report.json'
$buildReportPath = Join-Path $evidenceDir 'build-report.json'
$planPath = Join-Path $evidenceDir 'release-plan.json'
$staticQaPath = Join-Path $QaDir 'qa-static-report.json'
$packagedQaPath = Join-Path $QaDir 'qa-packaged-report.json'

$plan = Read-JsonFile $planPath
$buildReport = Read-JsonFile $buildReportPath
$signingReport = Read-JsonFile $reportPath
$staticQa = Read-JsonFile $staticQaPath
$packagedQa = Read-JsonFile $packagedQaPath
$planSha = Get-Sha256 $planPath
$buildReportSha = Get-Sha256 $buildReportPath
$signingReportSha = Get-Sha256 $reportPath

# A check must be present and be the JSON boolean `true`.  A missing property,
# null, a string such as "true", or the number 1 all stay blocked.
function Assert-StrictTrue {
    param($Value, [string]$Message)
    Assert-True ($Value -is [bool] -and $Value -eq $true) $Message
}

function Assert-PackagedCheck {
    param($Report, [string]$Name)
    Assert-True ($null -ne $Report.checks) "Packaged QA report has no checks; publication stays blocked."
    $property = $Report.checks.PSObject.Properties[$Name]
    Assert-True ($null -ne $property) "Packaged QA report is missing the '$Name' check; publication stays blocked."
    Assert-StrictTrue $property.Value "Packaged QA did not prove '$Name' (a strict boolean true is required)."
}

# The signed evidence must carry the same plan that the accepted build run
# uploaded separately; do not trust a plan reconstructed from the bundle.
Assert-True ((Get-Sha256 $PlanArtifactPath) -ceq $planSha) "The signed release plan does not match the immutable release-plan artifact from the accepted build run."

Assert-PlanMatchesInputs -Plan $plan
Assert-SourceTree `
    -SourceRoot $SourceRoot `
    -SourceCommit $SourceCommit `
    -Version $Version `
    -Mode $Mode `
    -ExpectedPublicKey $ExpectedPublicKey
Assert-True ((Get-EnvValue 'GITHUB_SHA').ToLowerInvariant() -ceq $SourceCommit) "SourceCommit must equal the trusted dispatch commit GITHUB_SHA."
Assert-True ([string]$plan.source_commit -ceq $SourceCommit) "The signed artifact was built from a different source commit."
Assert-True ([string]$plan.main_dispatch_sha -ceq $SourceCommit) "The signed plan was not dispatched from the exact source commit."
Assert-True ([string]$plan.version -ceq $Version) "The signed artifact has a different version."
Assert-True ([string]$plan.mode -ceq $Mode) "The signed artifact has a different mode."
Assert-True ([string]$plan.release_tag -ceq $ReleaseTag) "The signed artifact has a different release tag."
Assert-True ([string]$plan.public_key -ceq $ExpectedPublicKey) "The signed artifact has a different pinned key."
Assert-True ([string]$plan.workflow_ref -ceq "$repo/.github/workflows/release-future.yml@refs/heads/main") "The signed plan was not produced by release-future on main."
$requestedRunId = Get-EnvValue 'INPUT_RUN_ID'
Assert-True ($requestedRunId -cmatch '^[0-9]+$') "INPUT_RUN_ID must be numeric."
Assert-True ([string]$plan.run_id -ceq $requestedRunId) "The signed artifact was produced by run '$($plan.run_id)', not the requested run '$requestedRunId'."

Assert-True ([string]$staticQa.kind -ceq 'clipper-signed-static-qa') "Not a signed static QA report."
Assert-True ($staticQa.passed -eq $true) "Signed static QA did not pass."
Assert-True ([string]$staticQa.source_commit -ceq $SourceCommit) "Signed static QA is for a different source commit."
Assert-True ([string]$staticQa.version -ceq $Version) "Signed static QA is for a different version."
Assert-True ([string]$staticQa.mode -ceq $Mode) "Signed static QA is for a different mode."
Assert-True ([string]$staticQa.release_tag -ceq $ReleaseTag) "Signed static QA is for a different release tag."
Assert-True ([string]$staticQa.plan_sha256 -ceq $planSha) "Signed static QA is not bound to this plan."
Assert-True ([string]$staticQa.build_report_sha256 -ceq $buildReportSha) "Signed static QA is not bound to this build."
Assert-True ([string]$staticQa.signing_report_sha256 -ceq $signingReportSha) "Signed static QA is not bound to this signature."

Assert-True ([string]$packagedQa.kind -ceq 'clipper-packaged-qa') "No packaged QA report is present; publication stays blocked."
Assert-StrictTrue $packagedQa.passed "Packaged QA did not pass; publication stays blocked."
Assert-True ([string]$packagedQa.repository -ceq $repo) "Packaged QA report is for a different repository."
Assert-True ([string]$packagedQa.source_commit -ceq $SourceCommit) "Packaged QA is for a different source commit."
Assert-True ([string]$packagedQa.version -ceq $Version) "Packaged QA is for a different version."
Assert-True ([string]$packagedQa.mode -ceq $Mode) "Packaged QA is for a different mode."
Assert-True ([string]$packagedQa.release_tag -ceq $ReleaseTag) "Packaged QA is for a different release tag."
Assert-True ([string]$packagedQa.public_key -ceq $ExpectedPublicKey) "Packaged QA was measured against a different pinned key."

# Every mode must carry the full packaged proof, including launcher/portable
# parity and user sentinels, not only the install/smoke/uninstall subset.
$fullPackagedChecks = @(
    'install',
    'smoke_test',
    'uninstall',
    'payload_parity',
    'launcher_parity',
    'portable_parity',
    'sentinels_preserved'
)
foreach ($check in $fullPackagedChecks) {
    Assert-PackagedCheck -Report $packagedQa -Name $check
}

# Compact publication additionally needs the runtime proof that static checks
# cannot substitute for.  A missing or non-true field blocks publication even
# when the full-only checks passed.
if ($Mode -ceq 'compact') {
    foreach ($check in @(
        'base_authenticated',
        'compact_runtime',
        'compact_apply_relaunch',
        'automatic_full_fallback',
        'fallback_once',
        'fallback_no_manual_restart'
    )) {
        Assert-PackagedCheck -Report $packagedQa -Name $check
    }
    Assert-True ([string]$packagedQa.base_version -ceq $BaseVersion) "Packaged QA authenticated a different compact base version."
    Assert-True ([string]$packagedQa.base_version -ceq [string]$plan.base.version) "Packaged QA base version does not match the signed plan."

    # Every base pin that the immutable plan carries must be reproduced exactly.
    # The plan schema (resolve-release-plan.ps1) carries version, release_tag,
    # manifest, checksums, signature and portable pins; it has no installer pin.
    Assert-True ([string]$packagedQa.base_manifest_sha256 -ceq [string]$plan.base.manifest_sha256) "Packaged QA base manifest pin does not match the signed plan."
    Assert-True ([string]$packagedQa.base_checksums_sha256 -ceq [string]$plan.base.checksums_sha256) "Packaged QA base checksums pin does not match the signed plan."
    Assert-True ([string]$packagedQa.base_signature_sha256 -ceq [string]$plan.base.signature_sha256) "Packaged QA base signature pin does not match the signed plan."
    Assert-True ([string]$packagedQa.base_portable_sha256 -ceq [string]$plan.base.portable_sha256) "Packaged QA base portable pin does not match the signed plan."

    # The plan does not pin the base installer digest.  Join it to the exact
    # base-authentication evidence written while verify_base_assets.py parsed
    # the signed base checksums: that report records the installer digest it
    # checked against the authenticated sums.  Its four plan-pinned inputs are
    # re-checked here, and its installer digest must equal the packaged report.
    # Publication does not re-download the base sums (they are not in the signed
    # target bundle), so this is a QA-evidence join, not an independent hash.
    Assert-Hex64 ([string]$packagedQa.base_installer_sha256) 'Packaged QA base_installer_sha256'
    $baseAuth = Read-JsonFile (Join-Path $QaDir 'base-authenticate.json')
    Assert-StrictTrue $baseAuth.ok "Compact base authentication did not report ok."
    Assert-StrictTrue $baseAuth.authenticated "Compact base checksums were not authenticated."
    Assert-True ([string]$baseAuth.base_version -ceq $BaseVersion) "Compact base authentication is for a different base version."
    Assert-True ([string]$baseAuth.manifest_sha256 -ceq [string]$plan.base.manifest_sha256) "Compact base authentication manifest pin does not match the signed plan."
    Assert-True ([string]$baseAuth.checksums_sha256 -ceq [string]$plan.base.checksums_sha256) "Compact base authentication checksums pin does not match the signed plan."
    Assert-True ([string]$baseAuth.signature_sha256 -ceq [string]$plan.base.signature_sha256) "Compact base authentication signature pin does not match the signed plan."
    Assert-True ([string]$baseAuth.portable_sha256 -ceq [string]$plan.base.portable_sha256) "Compact base authentication portable pin does not match the signed plan."
    Assert-True ([string]$baseAuth.installer_sha256 -ceq [string]$packagedQa.base_installer_sha256) "Packaged QA base installer digest does not match the authenticated base evidence."
}
else {
    Assert-True (-not [string]$packagedQa.base_version) "Full-only packaged QA must not claim a compact base version."
}

# Re-run the signed-artifact gate on this runner before any remote write.
$reverifyDir = Join-Path $OutDir 'reverify'
& (Join-Path $PSScriptRoot 'verify-signed-release.ps1') `
    -SignedRoot $SignedRoot `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -ExpectedPublicKey $ExpectedPublicKey `
    -SourceRoot $SourceRoot `
    -OutDir $reverifyDir `
    -PlanSha256 (Get-Sha256 $planPath) `
    -BuildReportSha256 (Get-Sha256 $buildReportPath) `
    -SigningReportSha256 (Get-Sha256 $reportPath)
Assert-True ($LASTEXITCODE -eq 0) "The signed-artifact gate failed on the publication runner."

$tarballNames = @(Get-PinnedTarballNames $SourceRoot)
$artifactRecords = Assert-ReleaseChecksumSet `
    -ReleaseDir $releaseDir `
    -Version $Version `
    -Mode $Mode `
    -BaseVersion $BaseVersion `
    -TarballNames $tarballNames

$installer = "ClipperSetup-$Version.exe"
$portable = "clipper-$Version-windows-x64-native.zip"
Assert-True ([string]$packagedQa.installer_sha256 -ceq $artifactRecords[$installer].sha256) "Packaged QA installer hash does not match the signed artifact."
Assert-True ([string]$packagedQa.portable_sha256 -ceq $artifactRecords[$portable].sha256) "Packaged QA portable hash does not match the signed artifact."

# The packaged report is written by the unprivileged QA job, not by the release
# key.  It must nevertheless carry the exact signed-envelope digests.  These are
# required (not optional): a report that omits or rewrites them cannot pass.
$envelopeBindings = [ordered]@{
    plan_sha256           = $planSha
    build_report_sha256   = $buildReportSha
    signing_report_sha256 = $signingReportSha
}
foreach ($field in $envelopeBindings.Keys) {
    $property = $packagedQa.PSObject.Properties[$field]
    Assert-True ($null -ne $property) "Packaged QA report is missing the signed-envelope binding '$field'."
    Assert-True ([string]$property.Value -ceq $envelopeBindings[$field]) "Packaged QA report '$field' is not bound to the exact signed envelope."
}

# Target manifest/payload/envelope evidence must also describe the exact signed
# bytes, not merely a matching version string.
Assert-True ([string]$packagedQa.manifest_sha256 -ceq $artifactRecords["ClipperManifest-$Version.json"].sha256) "Packaged QA target manifest digest does not match the signed artifact."
if ($Mode -ceq 'compact') {
    # The signed target bundle does carry the base manifest.  Bind the actual
    # signed bytes to the immutable plan base pin here, independently of the
    # QA report.
    Assert-True ($artifactRecords["ClipperManifest-$BaseVersion.json"].sha256 -ceq [string]$plan.base.manifest_sha256) "The signed base manifest does not match the signed plan base pin."
    Assert-True ([string]$packagedQa.payload_sha256 -ceq $artifactRecords["ClipperPayload-$Version.zip"].sha256) "Packaged QA compact payload digest does not match the signed artifact."
    Assert-True ([string]$packagedQa.envelope_sha256 -ceq $artifactRecords["ClipperPayload-$Version.json"].sha256) "Packaged QA compact envelope digest does not match the signed artifact."
}

# The tag must already exist and still resolve to the exact source commit.
function Assert-RemoteTagCommit {
    $refRaw = (& gh api "repos/$repo/git/ref/tags/$ReleaseTag" 2>$null | Out-String).Trim()
    Assert-True ($LASTEXITCODE -eq 0 -and [bool]$refRaw) "Could not read the remote tag $ReleaseTag."
    $ref = $refRaw | ConvertFrom-Json
    $tagSha = [string]$ref.object.sha
    if ([string]$ref.object.type -ceq 'tag') {
        $tagRaw = (& gh api "repos/$repo/git/tags/$tagSha" 2>$null | Out-String).Trim()
        Assert-True ($LASTEXITCODE -eq 0 -and [bool]$tagRaw) "Could not peel the annotated tag $ReleaseTag."
        $tagSha = [string](($tagRaw | ConvertFrom-Json).object.sha)
    }
    Assert-True ($tagSha -ceq $SourceCommit) "Remote tag $ReleaseTag resolves to $tagSha, not $SourceCommit. Refusing to publish."
}
Assert-RemoteTagCommit

# A release may not already exist. 404 is the only accepted "missing" signal.
$releaseRaw = (& gh api --include "repos/$repo/releases/tags/$ReleaseTag" 2>&1 | Out-String)
$releaseStatus = $null
foreach ($line in ($releaseRaw -split "`n")) {
    $match = [regex]::Match($line.Trim(), '^HTTP/\S+\s+(\d{3})')
    if ($match.Success) { $releaseStatus = [int]$match.Groups[1].Value; break }
}
Assert-True ($null -ne $releaseStatus) "Could not determine whether release $ReleaseTag already exists."
Assert-True ($releaseStatus -eq 404) "Release $ReleaseTag already exists (HTTP $releaseStatus); refusing to overwrite it."

$allDigests = @{}
foreach ($name in $artifactRecords.Keys) { $allDigests[$name] = $artifactRecords[$name].sha256 }
$assetPaths = @()
foreach ($name in ($artifactRecords.Keys | Sort-Object)) {
    $path = if ($tarballNames -contains $name) {
        Join-Path (Join-Path $releaseDir 'ffmpeg-source') $name
    } else {
        Join-Path $releaseDir $name
    }
    Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Release asset is missing: $name"
    Assert-True ((Get-Sha256 $path) -ceq $artifactRecords[$name].sha256) "Release asset changed before upload: $name"
    $assetPaths += $path
}
$checksumAssets = [ordered]@{
    "SHA256SUMS-$Version.txt" = [string]$signingReport.checksums_sha256
    'SHA256SUMS.txt'          = [string]$signingReport.checksums_sha256
    "SHA256SUMS-$Version.txt.sig" = [string]$signingReport.signature_sha256
}
foreach ($name in $checksumAssets.Keys) {
    $path = Join-Path $releaseDir $name
    Assert-True (Test-Path -LiteralPath $path -PathType Leaf) "Release checksum asset is missing: $name"
    Assert-True ((Get-Sha256 $path) -ceq $checksumAssets[$name]) "Release checksum asset does not match the signing report: $name"
    $allDigests[$name] = $checksumAssets[$name]
    $assetPaths += $path
}

$notes = Join-Path $SourceRoot "docs\RELEASE_NOTES_v$Version.md"
if (-not (Test-Path -LiteralPath $notes -PathType Leaf)) {
    $notes = Join-Path $SourceRoot "docs\RELEASE_NOTES_$Version.md"
}

$ghArgs = @(
    'release', 'create', $ReleaseTag,
    '--repo', $repo,
    '--draft',
    '--verify-tag',
    '--title', "Clipper $ReleaseTag"
)
if (Test-Path -LiteralPath $notes -PathType Leaf) {
    $ghArgs += @('--notes-file', $notes)
}
else {
    $ghArgs += '--generate-notes'
}
$ghArgs += $assetPaths

Write-Host "Creating a draft release $ReleaseTag with $($assetPaths.Count) assets."
$strict = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& gh @ghArgs
$createCode = $LASTEXITCODE
$ErrorActionPreference = $strict
Assert-True ($createCode -eq 0) "gh release create --draft failed ($createCode)."

# Verify the uploaded draft assets byte-for-byte before making anything public.
$verifyDir = Join-Path $OutDir 'draft-assets'
New-Item -ItemType Directory -Force $verifyDir | Out-Null
& gh release download $ReleaseTag --repo $repo --dir $verifyDir --pattern '*'
Assert-True ($LASTEXITCODE -eq 0) "Could not download the draft assets for verification ($LASTEXITCODE)."

$downloaded = @(Get-ChildItem -LiteralPath $verifyDir -Recurse -File)
$expectedNames = @($assetPaths | ForEach-Object { Split-Path -Leaf $_ } | Sort-Object)
$downloadedNames = @($downloaded | ForEach-Object { $_.Name } | Sort-Object)
Assert-True (($expectedNames -join "`n") -ceq ($downloadedNames -join "`n")) "The draft asset set does not match the signed asset set."
foreach ($file in $downloaded) {
    Assert-True ($allDigests.ContainsKey($file.Name)) "Unexpected draft asset: $($file.Name)"
    Assert-True ((Get-Sha256 $file.FullName) -ceq $allDigests[$file.Name]) "Draft asset digest mismatch: $($file.Name)"
}

# Re-check the immutable tag immediately before clearing the draft flag.
Assert-RemoteTagCommit
& gh release edit $ReleaseTag --repo $repo --draft=false --latest
Assert-True ($LASTEXITCODE -eq 0) "Could not publish the verified draft ($LASTEXITCODE)."

$published = (& gh release view $ReleaseTag --repo $repo --json isDraft,isPrerelease,tagName,url | Out-String).Trim()
Assert-True ($LASTEXITCODE -eq 0 -and [bool]$published) "Could not read back the published release."
$publishedJson = $published | ConvertFrom-Json
Assert-True ($publishedJson.isDraft -eq $false) "Release $ReleaseTag is still a draft."
Assert-True ($publishedJson.isPrerelease -eq $false) "Release $ReleaseTag is a prerelease."
Assert-True ([string]$publishedJson.tagName -ceq $ReleaseTag) "Published release has an unexpected tag."

$report = [ordered]@{
    schema              = 1
    kind                = 'clipper-publication-report'
    repository          = $repo
    source_commit       = $SourceCommit
    version             = $Version
    mode                = $Mode
    release_tag         = $ReleaseTag
    public_key          = $ExpectedPublicKey
    asset_count         = $assetPaths.Count
    public_url          = [string]$publishedJson.url
    published_at_utc    = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
}
Write-JsonFile (Join-Path $OutDir 'publish-report.json') $report
Write-Host "Published $ReleaseTag with $($assetPaths.Count) verified assets."
exit 0
