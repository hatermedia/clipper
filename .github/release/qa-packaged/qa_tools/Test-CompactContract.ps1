# Test-CompactContract.ps1 - executable data-shape contract tests for compact QA.
#
# Synthetic temp files and stubs only. This never imports the product, starts an
# app, runs an installer, activates an update or touches a runner profile.

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$qa = Split-Path -Parent $here
$release = Split-Path -Parent $qa
. (Join-Path $release 'release-common.ps1')
. (Join-Path $qa 'compact.ps1')

$script:TestPass = 0
$script:TestFail = 0
$script:TestMessages = New-Object System.Collections.ArrayList

function Assert-Test {
    param([bool]$Condition, [string]$Name)
    if ($Condition) {
        $script:TestPass++
        Write-Host ('PASS ' + $Name)
    }
    else {
        $script:TestFail++
        $message = 'FAIL ' + $Name
        [void]$script:TestMessages.Add($message)
        Write-Host $message
    }
}

function Expect-Throw {
    param([string]$Name, [scriptblock]$Block)
    $threw = $false
    try { & $Block | Out-Null } catch { $threw = $true }
    Assert-Test $threw $Name
}

$script:CompactVersion = '9.8.7'
$script:CompactBaseVersion = '9.8.6'
$script:CompactContract = [pscustomobject]@{ setup_interlock_protocol = 1 }
$script:CompactPayloadSha256 = ''
$script:CompactEnvelopeSha256 = ''
$script:CompactBaseManifestSha256 = ''
$work = Join-Path ([IO.Path]::GetTempPath()) ('clipper-compact-contract-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $work | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
$ascii = [System.Text.Encoding]::ASCII

try {
    $installerName = "ClipperSetup-$script:CompactVersion.exe"
    $manifestName = "ClipperManifest-$script:CompactVersion.json"
    $payloadName = "ClipperPayload-$script:CompactVersion.zip"
    $envelopeName = "ClipperPayload-$script:CompactVersion.json"
    $baseManifestName = "ClipperManifest-$script:CompactBaseVersion.json"
    $sumsName = "SHA256SUMS-$script:CompactVersion.txt"

    [IO.File]::WriteAllText((Join-Path $work $installerName), 'synthetic installer bytes', $utf8)
    [IO.File]::WriteAllText((Join-Path $work $manifestName), '{"version":"9.8.7","files":[]}', $utf8)
    [IO.File]::WriteAllText((Join-Path $work $payloadName), 'synthetic compact payload bytes', $utf8)
    [IO.File]::WriteAllText((Join-Path $work $baseManifestName), '{"version":"9.8.6","files":[]}', $utf8)
    $manifestSha = Get-Sha256 (Join-Path $work $manifestName)
    $envelope = [ordered]@{
        setup_interlock_protocol = 1
        target_version = $script:CompactVersion
        base_version = $script:CompactBaseVersion
        target_manifest_sha256 = $manifestSha
    }
    [IO.File]::WriteAllText((Join-Path $work $envelopeName), (($envelope | ConvertTo-Json -Compress) + "`n"), $utf8)

    $covered = @($installerName, $manifestName, $payloadName, $envelopeName, $baseManifestName)
    $lines = @()
    foreach ($name in $covered) {
        $lines += ((Get-Sha256 (Join-Path $work $name)) + '  ' + $name)
    }
    $sumsPath = Join-Path $work $sumsName
    [IO.File]::WriteAllText($sumsPath, (($lines -join "`n") + "`n"), $ascii)
    $sigPath = $sumsPath + '.sig'
    [IO.File]::WriteAllText($sigPath, 'synthetic detached signature bytes', $utf8)
    $signing = [pscustomobject]@{
        checksums_sha256 = (Get-Sha256 $sumsPath)
        signature_sha256 = (Get-Sha256 $sigPath)
    }

    Assert-CompactTargetAssets -ReleaseDir $work -StaticQa $null -SigningReport $signing
    Assert-Test ($script:CompactPayloadSha256 -eq (Get-Sha256 (Join-Path $work $payloadName))) 'checksum coverage sets the payload digest'
    Assert-Test ($script:CompactEnvelopeSha256 -eq (Get-Sha256 (Join-Path $work $envelopeName))) 'checksum coverage sets the envelope digest'
    Assert-Test ($script:CompactBaseManifestSha256 -eq (Get-Sha256 (Join-Path $work $baseManifestName))) 'checksum coverage sets the base manifest digest'

    # The signed checksum file and detached signature are metadata. They must not
    # be required as coverage entries; the positive call above passes without
    # listing either, which is the regression this test locks in.
    $originalSums = [IO.File]::ReadAllText($sumsPath)
    $withoutInstaller = @($lines | Where-Object { $_ -notmatch [regex]::Escape($installerName) })
    [IO.File]::WriteAllText($sumsPath, (($withoutInstaller -join "`n") + "`n"), $ascii)
    $signingMissing = [pscustomobject]@{
        checksums_sha256 = (Get-Sha256 $sumsPath)
        signature_sha256 = (Get-Sha256 $sigPath)
    }
    Expect-Throw 'missing covered installer is refused' {
        Assert-CompactTargetAssets -ReleaseDir $work -StaticQa $null -SigningReport $signingMissing
    }
    [IO.File]::WriteAllText($sumsPath, $originalSums, $ascii)

    $digest = ('a' * 64)
    $inner = [pscustomobject]@{
        version = $script:CompactVersion
        base_version = $script:CompactBaseVersion
        envelope_digest = $digest
    }
    $wrapped = [pscustomobject]@{ staged = $inner }
    $chosen = Select-CompactStagedSummary -Response $wrapped -TargetVersion $script:CompactVersion -BaseVersion $script:CompactBaseVersion -EnvelopeSha256 $digest
    Assert-Test ($chosen.envelope_digest -eq $digest) 'selects the inner staged summary'
    $chosenProjected = Select-CompactStagedSummary -Response $inner -TargetVersion $script:CompactVersion -BaseVersion $script:CompactBaseVersion -EnvelopeSha256 $digest
    Assert-Test ($chosenProjected.version -eq $script:CompactVersion) 'accepts an already projected staged summary'
    $emptyDigest = [pscustomobject]@{ version = $script:CompactVersion; base_version = $script:CompactBaseVersion; envelope_digest = '' }
    Expect-Throw 'empty staged digest is refused' {
        Select-CompactStagedSummary -Response $emptyDigest -TargetVersion $script:CompactVersion -BaseVersion $script:CompactBaseVersion -EnvelopeSha256 $digest
    }
    $wrongVersion = [pscustomobject]@{ version = '9.8.99'; base_version = $script:CompactBaseVersion; envelope_digest = $digest }
    Expect-Throw 'mismatched staged version is refused' {
        Select-CompactStagedSummary -Response $wrongVersion -TargetVersion $script:CompactVersion -BaseVersion $script:CompactBaseVersion -EnvelopeSha256 $digest
    }

    $build = Join-Path $work 'build'
    New-Item -ItemType Directory -Force -Path $build | Out-Null
    [IO.File]::WriteAllText((Join-Path $build 'BUILD_INFO.txt'), "Clipper $script:CompactVersion`nCommit: synthetic`n", $utf8)
    Assert-Test ((Get-CompactBuildInfoVersion $build) -eq $script:CompactVersion) 'parses real BUILD_INFO first line'
    [IO.File]::WriteAllText((Join-Path $build 'BUILD_INFO.txt'), "Not Clipper`n", $utf8)
    Assert-Test ($null -eq (Get-CompactBuildInfoVersion $build)) 'rejects malformed BUILD_INFO'
    Remove-Item -LiteralPath (Join-Path $build 'BUILD_INFO.txt') -Force
    Assert-Test ($null -eq (Get-CompactBuildInfoVersion $build)) 'missing BUILD_INFO is null, not a throw'

    $partial = Join-Path $work 'partial.json'
    [IO.File]::WriteAllText($partial, '{"a":', $utf8)
    Assert-Test ($null -eq (Get-CompactJsonOrNull $partial)) 'partial JSON is null, not a throw'

    $txnRoot = Join-Path $work 'txn'
    New-Item -ItemType Directory -Force -Path $txnRoot | Out-Null
    [IO.File]::WriteAllText((Join-Path $txnRoot 'ClipperPayload-9.8.7.json'), '{"signed":true}', $utf8)
    [IO.File]::WriteAllText((Join-Path $txnRoot 'ClipperManifest-9.8.6.json'), '{}', $utf8)
    [IO.File]::WriteAllText((Join-Path $txnRoot 'SHA256SUMS-9.8.7.txt'), 'sums', $utf8)
    [IO.File]::WriteAllText((Join-Path $txnRoot 'unrelated.txt'), 'x', $utf8)
    $envelopePath = Join-Path $txnRoot 'ClipperPayload-9.8.7.json'
    $envelopeEvidence = Get-CompactEnvelopeEvidence -Root $txnRoot -Expected $envelopePath
    Assert-Test $envelopeEvidence.expected_exists 'staged envelope evidence detects the exact expected file'
    Assert-Test (@($envelopeEvidence.matching_files).Count -eq 3) 'staged envelope evidence lists only signed-chain candidates'
    Assert-Test (@($envelopeEvidence.matching_files | Where-Object { $_.name -eq 'unrelated.txt' }).Count -eq 0) 'staged envelope evidence ignores unrelated files'
    Assert-Test (-not $envelopeEvidence.staged_dir) 'staged envelope evidence reports a missing staged directory'

    Expect-Throw 'Wait-Compact propagates a programming error' {
        Wait-Compact -TimeoutSeconds 2 -IntervalMs 50 -Probe { throw 'synthetic programming error' }
    }
    $timed = Wait-Compact -TimeoutSeconds 1 -IntervalMs 50 -Probe { return $null }
    Assert-Test ($null -eq $timed) 'Wait-Compact preserves a normal timeout'
    $quick = Wait-Compact -TimeoutSeconds 2 -IntervalMs 50 -Probe { return 'ok' }
    Assert-Test ($quick -eq 'ok') 'Wait-Compact returns the first truthy value'
}
catch {
    $script:TestFail++
    $message = 'FAIL unhandled: ' + $_.Exception.Message
    [void]$script:TestMessages.Add($message)
    Write-Host $message
}
finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host ('compact contract tests: ' + $script:TestPass + ' passed, ' + $script:TestFail + ' failed')
if ($script:TestFail -ne 0) {
    foreach ($message in $script:TestMessages) { Write-Host $message }
    exit 1
}
exit 0
