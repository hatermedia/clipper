# start-loopback.ps1 - runner-only HTTPS fixture for prepublish discovery.
#
# Creates a disposable self-signed certificate, trusts it only in the current
# user's Root store, maps api.github.com and github.com to 127.0.0.1 in this
# runner's hosts file, and starts the strict fixture server on 127.0.0.1:443.
# Everything is reverted by stop-loopback.ps1. No host, no public routing.
#
# This is a transport fixture only. It does not touch the product's Ed25519
# signature verification or the pinned production key.

param(
    [Parameter(Mandatory = $true)][string]$PinsPath,
    [Parameter(Mandatory = $true)][string]$AssetsDir,
    [string]$StateDir = (Join-Path $env:RUNNER_TEMP 'clipper-0911\loopback'),
    [int]$Port = 443
)

$ErrorActionPreference = 'Stop'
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

function Find-Python {
    foreach ($name in @('python', 'python3', 'py')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

$python = Find-Python
if (-not $python) { throw 'python not found for the loopback fixture' }
if (-not (Test-Path -LiteralPath $hosts)) { throw ('hosts file not found: ' + $hosts) }

# ---------------------------------------------------------------- certificate
# A disposable CA signs a leaf for the two expected names. Only the CA is added
# to the current-user Root store; the server serves the leaf. The runner is
# destroyed after the job, and stop-loopback.ps1 removes both certificates.
$ca = New-SelfSignedCertificate `
    -DnsName 'Clipper QA Loopback CA' `
    -CertStoreLocation 'Cert:\CurrentUser\My' `
    -KeyExportPolicy Exportable `
    -KeyAlgorithm RSA `
    -KeyLength 2048 `
    -NotAfter (Get-Date).AddDays(2) `
    -Subject 'CN=Clipper QA Loopback CA' `
    -KeyUsage CertSign, CRLSign `
    -TextExtension @('2.5.29.19={text}CA=true')
if (-not $ca) { throw 'CA certificate creation failed' }

$cert = New-SelfSignedCertificate `
    -DnsName @('api.github.com', 'github.com') `
    -Signer $ca `
    -CertStoreLocation 'Cert:\CurrentUser\My' `
    -KeyExportPolicy Exportable `
    -KeyAlgorithm RSA `
    -KeyLength 2048 `
    -NotAfter (Get-Date).AddDays(2) `
    -Subject 'CN=github.com' `
    -KeyUsage DigitalSignature, KeyEncipherment
if (-not $cert) { throw 'leaf certificate creation failed' }

$rootStore = New-Object System.Security.Cryptography.X509Certificates.X509Store('Root', 'CurrentUser')
$rootStore.Open('ReadWrite')
try { $rootStore.Add($ca) } finally { $rootStore.Close() }

$rsa = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
if (-not $rsa) { throw 'certificate has no RSA private key' }
$pkcs8 = $rsa.ExportPkcs8PrivateKey()
$keyText = "-----BEGIN PRIVATE KEY-----`n" +
    [Convert]::ToBase64String($pkcs8, [Base64FormattingOptions]::InsertLineBreaks) +
    "`n-----END PRIVATE KEY-----`n"
$certText = "-----BEGIN CERTIFICATE-----`n" +
    [Convert]::ToBase64String($cert.RawData, [Base64FormattingOptions]::InsertLineBreaks) +
    "`n-----END CERTIFICATE-----`n"
[IO.File]::WriteAllText($keyPem, $keyText, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllText($certPem, $certText, (New-Object System.Text.UTF8Encoding($false)))
$caText = "-----BEGIN CERTIFICATE-----`n" +
    [Convert]::ToBase64String($ca.RawData, [Base64FormattingOptions]::InsertLineBreaks) +
    "`n-----END CERTIFICATE-----`n"
[IO.File]::WriteAllText($caPem, $caText, (New-Object System.Text.UTF8Encoding($false)))

# Write cleanup state before touching the hosts file so a later failure can
# always be reverted by stop-loopback.ps1.
$initial = [ordered]@{
    pid = 0
    port = $Port
    ca_thumbprint = $ca.Thumbprint
    leaf_thumbprint = $cert.Thumbprint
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

# ---------------------------------------------------------------- hosts
Copy-Item -LiteralPath $hosts -Destination $hostsBackup -Force
$hostsText = [IO.File]::ReadAllText($hosts)
$append = ''
foreach ($name in @('api.github.com', 'github.com')) {
    if ($hostsText -notmatch ('(?m)^\s*127\.0\.0\.1\s+' + [regex]::Escape($name) + '\s*$')) {
        $append += ("`r`n127.0.0.1 " + $name)
    }
}
if ($append) { [IO.File]::AppendAllText($hosts, $append + "`r`n") }
& ipconfig /flushdns | Out-Null

$serverScript = Join-Path $PSScriptRoot 'loopback_fixture.py'
$arg = '"{0}" --pins "{1}" --assets-dir "{2}" --cert "{3}" --key "{4}" --access-log "{5}" --ready-file "{6}" --port {7}' -f $serverScript, $PinsPath, $AssetsDir, $certPem, $keyPem, $accessPath, $readyPath, $Port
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

$resolved = @()
try {
    $resolved = @(Resolve-DnsName 'api.github.com' -Type A -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress } | ForEach-Object { [string]$_.IPAddress })
} catch { }
if ($resolved -notcontains '127.0.0.1') {
    try { Stop-Process -Id $proc.Id -Force } catch { }
    throw ('api.github.com did not resolve to 127.0.0.1 (got: ' + ($resolved -join ',') + ')')
}

$state = [ordered]@{
    pid = $proc.Id
    port = $Port
    ca_thumbprint = $ca.Thumbprint
    leaf_thumbprint = $cert.Thumbprint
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
$state | ConvertTo-Json -Depth 5
exit 0
