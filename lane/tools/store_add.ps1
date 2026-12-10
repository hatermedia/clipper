# store_add.ps1 - bounded child that adds a runner-local test certificate to
# the current user's Root store. Used only when per-process SSL_CERT_FILE is not
# honored by stock _ssl.
param(
    [Parameter(Mandatory = $true)][string]$CerPath
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $CerPath)) { throw 'certificate file missing' }
$cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($CerPath)
$store = New-Object System.Security.Cryptography.X509Certificates.X509Store('Root', 'CurrentUser')
$store.Open('ReadWrite')
try { $store.Add($cert) } finally { $store.Close() }
Write-Host ('added ' + $cert.Thumbprint)
exit 0
