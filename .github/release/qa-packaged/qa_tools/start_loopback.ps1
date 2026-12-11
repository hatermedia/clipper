# start_loopback.ps1 - runner-only HTTPS fixture for the signed target release.
#
# Creates a disposable certificate and trusts it ONLY per process via
# SSL_CERT_FILE / REQUESTS_CA_BUNDLE. It never adds the certificate to a trust
# store; if the per-process probe fails the fixture refuses instead of changing
# the store. It maps api.github.com/github.com to 127.0.0.1 in the disposable
# runner hosts file (needed for URL interception) and starts the strict fixture
# on 127.0.0.1:443. stop_loopback.ps1 restores the hosts file.
#
# This is a transport fixture only. It does not touch the product's Ed25519
# signature verification or the pinned production key.

param(
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [Parameter(Mandatory = $true)][string]$Repository,
    [Parameter(Mandatory = $true)][string]$Tag,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$BaseVersion,
    [Parameter(Mandatory = $true)][string]$StateDir,
    [int]$Port = 443
)

$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'The loopback fixture may only start on a disposable GitHub-hosted Windows runner.'
}
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
$statePath = Join-Path $StateDir 'loopback-state.json'
$readyPath = Join-Path $StateDir 'ready.json'
$accessPath = Join-Path $StateDir 'loopback-access.jsonl'
$outPath = Join-Path $StateDir 'loopback.out.txt'
$errPath = Join-Path $StateDir 'loopback.err.txt'
$certPem = Join-Path $StateDir 'loopback-cert.pem'
$keyPem = Join-Path $StateDir 'loopback-key.pem'
$caPem = Join-Path $StateDir 'loopback-ca.pem'
$hosts = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
$hostsBackup = Join-Path $StateDir 'hosts.backup'
$stepLog = Join-Path $StateDir 'start-steps.log'
$server = $null
$hostsChanged = $false
$savedSsl = $env:SSL_CERT_FILE
$savedRequests = $env:REQUESTS_CA_BUNDLE

function Step {
    param([string]$Message)
    $line = "$([DateTime]::UtcNow.ToString('o')) $Message"
    Add-Content -LiteralPath $stepLog -Value $line -Encoding utf8
    Write-Host $line
}

function Find-Python {
    foreach ($name in @('python', 'python3', 'py')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

function Invoke-Probe {
    param([string]$Python, [string]$Url, [string]$CaFile)
    $probe = Join-Path $PSScriptRoot 'ssl_probe.py'
    $out = Join-Path $StateDir 'ssl-probe.out.txt'
    $err = Join-Path $StateDir 'ssl-probe.err.txt'
    $argStr = '"{0}" "{1}"' -f $probe, $Url
    $p = Start-Process -FilePath $Python -ArgumentList $argStr -PassThru -NoNewWindow -RedirectStandardOutput $out -RedirectStandardError $err
    $exited = $p.WaitForExit(30000)
    if (-not $exited) { try { $p.Kill() } catch { } }
    $text = ''
    if (Test-Path -LiteralPath $out) { $text = Get-Content -LiteralPath $out -Raw }
    return [pscustomobject]@{ exit = $(if ($exited) { $p.ExitCode } else { $null }); text = $text; err = $err }
}

function Restore-Hosts {
    if ($hostsChanged -and (Test-Path -LiteralPath $hostsBackup)) {
        Copy-Item -LiteralPath $hostsBackup -Destination $hosts -Force
        try { & ipconfig /flushdns | Out-Null } catch { }
    }
}

try {
    $python = Find-Python
    if (-not $python) { throw 'python not found for the loopback fixture' }
    if (-not (Test-Path -LiteralPath $hosts)) { throw ('hosts file not found: ' + $hosts) }
    if (-not (Test-Path -LiteralPath $AssetsDir -PathType Container)) { throw ('asset directory missing: ' + $AssetsDir) }

    Step 'cert-create'
    $rsa = [System.Security.Cryptography.RSA]::Create(2048)
    $san = [System.Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
    [void]$san.AddDnsName('api.github.com')
    [void]$san.AddDnsName('github.com')
    $req = [System.Security.Cryptography.X509Certificates.CertificateRequest]::new(
        'CN=github.com', $rsa,
        [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $req.CertificateExtensions.Add([System.Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($true, $false, 0, $true))
    $req.CertificateExtensions.Add([System.Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new(
        [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature -bor [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyEncipherment, $false))
    $req.CertificateExtensions.Add($san.Build())
    $cert = $req.CreateSelfSigned([DateTimeOffset]::UtcNow.AddDays(-1), [DateTimeOffset]::UtcNow.AddDays(1))
    $pfx = $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Pfx, '')
    $cert = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($pfx, '', [System.Security.Cryptography.X509Certificates.X509KeyStorageFlags]::Exportable)

    Step 'cert-export'
    $pkcs8 = $rsa.ExportPkcs8PrivateKey()
    $keyText = "-----BEGIN PRIVATE KEY-----`n" + [Convert]::ToBase64String($pkcs8, [Base64FormattingOptions]::InsertLineBreaks) + "`n-----END PRIVATE KEY-----`n"
    $certText = "-----BEGIN CERTIFICATE-----`n" + [Convert]::ToBase64String($cert.RawData, [Base64FormattingOptions]::InsertLineBreaks) + "`n-----END CERTIFICATE-----`n"
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($keyPem, $keyText, $utf8)
    [IO.File]::WriteAllText($certPem, $certText, $utf8)
    [IO.File]::WriteAllText($caPem, $certText, $utf8)

    $initial = [ordered]@{
        pid = 0
        port = $Port
        repository = $Repository
        tag = $Tag
        version = $Version
        base_version = $BaseVersion
        ca_thumbprint = $cert.Thumbprint
        trust_mode = 'pending'
        hosts = $hosts
        hosts_backup = $hostsBackup
        cert_pem = $certPem
        ca_pem = $caPem
        key_pem = $keyPem
        access_log = $accessPath
        ready_file = $readyPath
        out_log = $outPath
        err_log = $errPath
        started = ([DateTime]::UtcNow.ToString('o'))
    }
    $initial | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8

    Step 'hosts-copy'
    Copy-Item -LiteralPath $hosts -Destination $hostsBackup -Force
    $text = [IO.File]::ReadAllText($hosts)
    foreach ($name in @('api.github.com', 'github.com')) {
        $m = [regex]::Match($text, '(?m)^\s*([0-9.]+)\s+' + [regex]::Escape($name) + '\s*$')
        if ($m.Success -and $m.Groups[1].Value -ne '127.0.0.1') {
            throw ('hosts already maps ' + $name + ' to ' + $m.Groups[1].Value + '; refusing to override')
        }
    }
    $append = ''
    foreach ($name in @('api.github.com', 'github.com')) {
        if ($text -notmatch ('(?m)^\s*127\.0\.0\.1\s+' + [regex]::Escape($name) + '\s*$')) {
            $append += ("`r`n127.0.0.1 " + $name)
        }
    }
    if ($append) {
        $hostsChanged = $true
        [IO.File]::AppendAllText($hosts, $append + "`r`n")
        Step 'hosts-appended'
    }
    else {
        Step 'hosts-already-mapped'
    }
    try { & ipconfig /flushdns | Out-Null } catch { }

    $serverScript = Join-Path $PSScriptRoot 'loopback_fixture.py'
    $arg = '"{0}" --repository "{1}" --tag "{2}" --version "{3}" --base-version "{4}" --assets-dir "{5}" --cert "{6}" --key "{7}" --access-log "{8}" --ready-file "{9}" --port {10}' -f $serverScript, $Repository, $Tag, $Version, $BaseVersion, $AssetsDir, $certPem, $keyPem, $accessPath, $readyPath, $Port
    Step 'server-start'
    $server = Start-Process -FilePath $python -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $outPath -RedirectStandardError $errPath

    $deadline = (Get-Date).AddSeconds(40)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        if (Test-Path -LiteralPath $readyPath) { $ready = $true; break }
        $server.Refresh()
        if ($server.HasExited) { break }
        Start-Sleep -Milliseconds 250
    }
    if (-not $ready) {
        $err = ''
        if (Test-Path -LiteralPath $errPath) { $err = Get-Content -LiteralPath $errPath -Raw }
        throw ('loopback fixture did not become ready: ' + $err)
    }

    Step 'ssl-env-probe'
    $env:SSL_CERT_FILE = $caPem
    $env:REQUESTS_CA_BUNDLE = $caPem
    $probeUrl = 'https://api.github.com/repos/' + $Repository + '/releases/tags/' + $Tag
    $probe = Invoke-Probe -Python $python -Url $probeUrl -CaFile $caPem
    if ($probe.exit -ne 0) {
        throw ('per-process SSL_CERT_FILE trust was not honored; refusing to change the runner trust store (no store fallback). probe=' + $probe.text)
    }

    Step 'state-final'
    $state = [ordered]@{
        pid = $server.Id
        port = $Port
        repository = $Repository
        tag = $Tag
        version = $Version
        base_version = $BaseVersion
        ca_thumbprint = $cert.Thumbprint
        trust_mode = 'per_process'
        hosts = $hosts
        hosts_backup = $hostsBackup
        cert_pem = $certPem
        ca_pem = $caPem
        key_pem = $keyPem
        access_log = $accessPath
        ready_file = $readyPath
        out_log = $outPath
        err_log = $errPath
        started = ([DateTime]::UtcNow.ToString('o'))
    }
    $state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8
    Step 'done'
    return [pscustomobject]$state
}
catch {
    if ($server) { try { Stop-Process -Id $server.Id -Force } catch { } }
    Restore-Hosts
    if ($null -ne $savedSsl) { $env:SSL_CERT_FILE = $savedSsl } else { Remove-Item Env:\SSL_CERT_FILE -ErrorAction SilentlyContinue }
    if ($null -ne $savedRequests) { $env:REQUESTS_CA_BUNDLE = $savedRequests } else { Remove-Item Env:\REQUESTS_CA_BUNDLE -ErrorAction SilentlyContinue }
    throw
}
