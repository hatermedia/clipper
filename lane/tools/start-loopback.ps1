# start-loopback.ps1 - runner-only HTTPS fixture for prepublish discovery.
# Creates a disposable cert and trusts it ONLY per process via SSL_CERT_FILE /
# REQUESTS_CA_BUNDLE. It never adds the cert to the runner trust store; if the
# per-process probe fails the fixture refuses (BLOCKED) rather than changing the
# store. It maps api.github.com/github.com to 127.0.0.1 in the runner hosts file
# (required for URL interception) and starts the strict fixture on 127.0.0.1:443.
# Reverted by stop-loopback.ps1.
#
# This is a transport fixture only. It does not touch the product's Ed25519
# signature verification or the pinned production key.

param(
    [Parameter(Mandatory = $true)][string]$PinsPath,
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [Parameter(Mandatory = $true)][ValidateSet('a', 'b')][string]$Stage,
    [string]$StateDir = (Join-Path $env:RUNNER_TEMP ('clipper-0912-0913\loopback-' + $Stage)),
    [int]$Port = 443
)

$ErrorActionPreference = 'Stop'
$pinsData = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
$stageVersion = if ($Stage -eq 'a') { [string]$pinsData.stage_a.version } else { [string]$pinsData.stage_b.version }
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
$statePath = Join-Path $StateDir 'loopback-state.json'
$readyPath = Join-Path $StateDir 'ready.json'
$accessPath = Join-Path $StateDir 'loopback-access.jsonl'
$outPath = Join-Path $StateDir 'loopback.out.txt'
$errPath = Join-Path $StateDir 'loopback.err.txt'
$certPem = Join-Path $StateDir 'loopback-cert.pem'
$keyPem = Join-Path $StateDir 'loopback-key.pem'
$caPem = Join-Path $StateDir 'loopback-ca.pem'
$cerPath = Join-Path $StateDir 'loopback-cert.cer'
$stepLog = Join-Path $StateDir 'start-steps.log'
$hosts = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
$hostsBackup = Join-Path $StateDir 'hosts.backup'

function Step { param([string]$M)
    $line = "$([DateTime]::UtcNow.ToString('o')) $M"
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
function Invoke-ChildBounded {
    param([string]$File, [string]$ArgStr, [int]$TimeoutSec = 20)
    $tag = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $o = Join-Path $StateDir ('child-' + $tag + '.out.txt')
    $e = Join-Path $StateDir ('child-' + $tag + '.err.txt')
    $p = Start-Process -FilePath $File -ArgumentList $ArgStr -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e
    $exited = $p.WaitForExit($TimeoutSec * 1000)
    if (-not $exited) {
        try { & taskkill.exe /PID $p.Id /T /F | Out-Null } catch { try { $p.Kill() } catch { } }
        $exited = $p.WaitForExit(5000)
    }
    $stdout = ''
    if (Test-Path -LiteralPath $o) { $stdout = Get-Content -LiteralPath $o -Raw }
    $stderr = ''
    if (Test-Path -LiteralPath $e) { $stderr = Get-Content -LiteralPath $e -Raw }
    return [pscustomobject]@{ exit = $(if ($exited) { $p.ExitCode } else { $null }); timed_out = (-not $exited); stdout = $stdout; stderr = $stderr }
}

$python = Find-Python
if (-not $python) { throw 'python not found for the loopback fixture' }
if (-not (Test-Path -LiteralPath $hosts)) { throw ('hosts file not found: ' + $hosts) }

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
$certText = $cert.ExportCertificatePem() + "`n"
[IO.File]::WriteAllText($keyPem, $keyText, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllText($certPem, $certText, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllText($caPem, $certText, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllBytes($cerPath, $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert))

Step 'cert-ready'

$initial = [ordered]@{
    pid = 0
    port = $Port
    stage = $Stage
    ca_thumbprint = $cert.Thumbprint
    leaf_thumbprint = $cert.Thumbprint
    trust_mode = 'pending'
    hosts = $hosts
    hosts_backup = $hostsBackup
    cert_pem = $certPem
    ca_pem = $caPem
    key_pem = $keyPem
    cer_path = $cerPath
    access_log = $accessPath
    ready_file = $readyPath
    out_log = $outPath
    err_log = $errPath
    started = ([DateTime]::UtcNow.ToString('o'))
}
Step 'state-initial'
$initial | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8

Step 'hosts-copy'
Copy-Item -LiteralPath $hosts -Destination $hostsBackup -Force
Step 'hosts-append'
$hostsText = [IO.File]::ReadAllText($hosts)
$append = ''
foreach ($name in @('api.github.com', 'github.com')) {
    if ($hostsText -notmatch ('(?m)^\s*127\.0\.0\.1\s+' + [regex]::Escape($name) + '\s*$')) {
        $append += ("`r`n127.0.0.1 " + $name)
    }
}
if ($append) { [IO.File]::AppendAllText($hosts, $append + "`r`n") }
Step 'dns-flush'
& ipconfig /flushdns | Out-Null

$serverScript = Join-Path $PSScriptRoot 'loopback_fixture.py'
$arg = '"{0}" --pins "{1}" --stage "{2}" --assets-dir "{3}" --cert "{4}" --key "{5}" --access-log "{6}" --ready-file "{7}" --port {8}' -f $serverScript, $PinsPath, $Stage, $AssetsDir, $certPem, $keyPem, $accessPath, $readyPath, $Port
Step 'server-start'
$proc = Start-Process -FilePath $python -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $outPath -RedirectStandardError $errPath

$deadline = (Get-Date).AddSeconds(40)
$ready = $false
while ((Get-Date) -lt $deadline) {
    if (Test-Path -LiteralPath $readyPath) { $ready = $true; break }
    if ($proc.HasExited) { break }
    Start-Sleep -Milliseconds 250
}
if (-not $ready) {
    try { if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force } } catch { }
    $err = ''
    if (Test-Path -LiteralPath $errPath) { $err = Get-Content -LiteralPath $errPath -Raw }
    throw ('loopback fixture did not become ready: ' + $err)
}

Step 'ssl-env-probe'
$env:SSL_CERT_FILE = $caPem
$env:REQUESTS_CA_BUNDLE = $caPem
$probeUrl = 'https://api.github.com/repos/hatermedia/clipper/releases/tags/v' + $stageVersion
$sslProbe = Join-Path $PSScriptRoot 'ssl_probe.py'
$trustMode = 'none'
$probe = Invoke-ChildBounded -File $python -ArgStr ('"{0}" "{1}"' -f $sslProbe, $probeUrl) -TimeoutSec 20
if ($probe.exit -eq 0) {
    $trustMode = 'per_process'
    Step 'trust-per-process'
} else {
    try { Stop-Process -Id $proc.Id -Force } catch { }
    Step 'trust-refused'
    throw ('per-process SSL_CERT_FILE trust was not honored; refusing to change the runner trust store (no store fallback). probe=' + $probe.stdout + ' ' + $probe.stderr)
}

Step 'state-final'
$state = [ordered]@{
    pid = $proc.Id
    port = $Port
    stage = $Stage
    ca_thumbprint = $cert.Thumbprint
    leaf_thumbprint = $cert.Thumbprint
    trust_mode = $trustMode
    hosts = $hosts
    hosts_backup = $hostsBackup
    cert_pem = $certPem
    ca_pem = $caPem
    key_pem = $keyPem
    cer_path = $cerPath
    access_log = $accessPath
    ready_file = $readyPath
    out_log = $outPath
    err_log = $errPath
    started = ([DateTime]::UtcNow.ToString('o'))
}
$state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8
Step 'done'
return
