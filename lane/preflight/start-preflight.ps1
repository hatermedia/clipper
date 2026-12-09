# start-preflight.ps1 - disposable CA + leaf, runner hosts mapping, same-version
# loopback probe on 127.0.0.1:443. Reverted by stop-preflight.ps1.

param(
    [string]$StateDir = (Join-Path $env:RUNNER_TEMP 'clipper-preflight\loopback'),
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
if (-not $python) { throw 'python not found' }
if (-not (Test-Path -LiteralPath $hosts)) { throw ('hosts file missing: ' + $hosts) }

$ca = New-SelfSignedCertificate -DnsName 'Clipper Preflight CA' -CertStoreLocation 'Cert:\CurrentUser\My' `
    -KeyExportPolicy Exportable -KeyAlgorithm RSA -KeyLength 2048 -NotAfter (Get-Date).AddDays(1) `
    -Subject 'CN=Clipper Preflight CA' -KeyUsage CertSign, CRLSign -TextExtension @('2.5.29.19={text}CA=true')
$cert = New-SelfSignedCertificate -DnsName @('api.github.com', 'github.com') -Signer $ca `
    -CertStoreLocation 'Cert:\CurrentUser\My' -KeyExportPolicy Exportable -KeyAlgorithm RSA -KeyLength 2048 `
    -NotAfter (Get-Date).AddDays(1) -Subject 'CN=github.com' -KeyUsage DigitalSignature, KeyEncipherment
$rootStore = New-Object System.Security.Cryptography.X509Certificates.X509Store('Root', 'CurrentUser')
$rootStore.Open('ReadWrite')
try { $rootStore.Add($ca) } finally { $rootStore.Close() }

$rsa = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
if (-not $rsa) { throw 'leaf has no private key' }
$pkcs8 = $rsa.ExportPkcs8PrivateKey()
$keyText = "-----BEGIN PRIVATE KEY-----`n" + [Convert]::ToBase64String($pkcs8, [Base64FormattingOptions]::InsertLineBreaks) + "`n-----END PRIVATE KEY-----`n"
$certText = "-----BEGIN CERTIFICATE-----`n" + [Convert]::ToBase64String($cert.RawData, [Base64FormattingOptions]::InsertLineBreaks) + "`n-----END CERTIFICATE-----`n"
$caText = "-----BEGIN CERTIFICATE-----`n" + [Convert]::ToBase64String($ca.RawData, [Base64FormattingOptions]::InsertLineBreaks) + "`n-----END CERTIFICATE-----`n"
[IO.File]::WriteAllText($keyPem, $keyText, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllText($certPem, $certText, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllText($caPem, $caText, (New-Object System.Text.UTF8Encoding($false)))

$initial = [ordered]@{
    pid = 0; port = $Port; ca_thumbprint = $ca.Thumbprint; leaf_thumbprint = $cert.Thumbprint
    hosts = $hosts; hosts_backup = $hostsBackup; cert_pem = $certPem; key_pem = $keyPem; ca_pem = $caPem
    access_log = $accessPath; ready_file = $readyPath; out_log = $outPath; err_log = $errPath
}
$initial | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8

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

$serverScript = Join-Path $PSScriptRoot 'loopback_probe.py'
$arg = '"{0}" --cert "{1}" --key "{2}" --access-log "{3}" --ready-file "{4}" --port {5}' -f $serverScript, $certPem, $keyPem, $accessPath, $readyPath, $Port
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
    throw ('loopback probe did not start: ' + $err)
}
$resolved = @()
try {
    $resolved = @(Resolve-DnsName 'api.github.com' -Type A -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress } | ForEach-Object { [string]$_.IPAddress })
} catch { }
if ($resolved -notcontains '127.0.0.1') {
    try { Stop-Process -Id $proc.Id -Force } catch { }
    throw ('api.github.com did not resolve to 127.0.0.1 (got: ' + ($resolved -join ',') + ')')
}

$state = [ordered]@{
    pid = $proc.Id; port = $Port; ca_thumbprint = $ca.Thumbprint; leaf_thumbprint = $cert.Thumbprint
    hosts = $hosts; hosts_backup = $hostsBackup; cert_pem = $certPem; key_pem = $keyPem; ca_pem = $caPem
    access_log = $accessPath; ready_file = $readyPath; out_log = $outPath; err_log = $errPath
}
$state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8
$state | ConvertTo-Json -Depth 5
exit 0
