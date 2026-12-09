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

Write-Host 'start: create cert'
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
Write-Host 'start: trust cert'
$rootStore = New-Object System.Security.Cryptography.X509Certificates.X509Store('Root', 'CurrentUser')
$rootStore.Open('ReadWrite')
try { $rootStore.Add($cert) } finally { $rootStore.Close() }

$pkcs8 = $rsa.ExportPkcs8PrivateKey()
$keyText = "-----BEGIN PRIVATE KEY-----`n" + [Convert]::ToBase64String($pkcs8, [Base64FormattingOptions]::InsertLineBreaks) + "`n-----END PRIVATE KEY-----`n"
$certText = $cert.ExportCertificatePem() + "`n"
$caText = $certText
[IO.File]::WriteAllText($keyPem, $keyText, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllText($certPem, $certText, (New-Object System.Text.UTF8Encoding($false)))
Write-Host 'start: write ca pem'
[IO.File]::WriteAllText($caPem, $caText, (New-Object System.Text.UTF8Encoding($false)))

$initial = [ordered]@{
    pid = 0; port = $Port; ca_thumbprint = $cert.Thumbprint; leaf_thumbprint = $cert.Thumbprint
    hosts = $hosts; hosts_backup = $hostsBackup; cert_pem = $certPem; key_pem = $keyPem; ca_pem = $caPem
    access_log = $accessPath; ready_file = $readyPath; out_log = $outPath; err_log = $errPath
}
Write-Host 'start: write initial state'
$initial | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8

Write-Host 'start: map hosts'
Copy-Item -LiteralPath $hosts -Destination $hostsBackup -Force
$hostsText = [IO.File]::ReadAllText($hosts)
$append = ''
foreach ($name in @('api.github.com', 'github.com')) {
    if ($hostsText -notmatch ('(?m)^\s*127\.0\.0\.1\s+' + [regex]::Escape($name) + '\s*$')) {
        $append += ("
127.0.0.1 " + $name)
    }
}
if ($append) { [IO.File]::AppendAllText($hosts, $append + "
") }
& ipconfig /flushdns | Out-Null

$serverScript = Join-Path $PSScriptRoot 'loopback_probe.py'
$arg = '"{0}" --cert "{1}" --key "{2}" --access-log "{3}" --ready-file "{4}" --port {5}' -f $serverScript, $certPem, $keyPem, $accessPath, $readyPath, $Port
Write-Host 'start: launch probe'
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
Write-Host 'start: resolve check'
$resolved = @()
try {
    $resolved = @(Resolve-DnsName 'api.github.com' -Type A -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress } | ForEach-Object { [string]$_.IPAddress })
} catch { }
if ($resolved -notcontains '127.0.0.1') {
    try { Stop-Process -Id $proc.Id -Force } catch { }
    throw ('api.github.com did not resolve to 127.0.0.1 (got: ' + ($resolved -join ',') + ')')
}

$state = [ordered]@{
    pid = $proc.Id; port = $Port; ca_thumbprint = $cert.Thumbprint; leaf_thumbprint = $cert.Thumbprint
    hosts = $hosts; hosts_backup = $hostsBackup; cert_pem = $certPem; key_pem = $keyPem; ca_pem = $caPem
    access_log = $accessPath; ready_file = $readyPath; out_log = $outPath; err_log = $errPath
}
$state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $statePath -Encoding utf8
return



