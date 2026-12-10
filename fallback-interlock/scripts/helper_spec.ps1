<#
.SYNOPSIS
  QA spec implementation of the automatic full-installer helper hand-off.

.DESCRIPTION
  This is NOT the shipped helper. It implements the frozen wire contract in
  fallback-interlock/CONTRACT.md so the compiled Setup fixture can be exercised
  end to end today: acquire the shared byte lock, prove identity, write the
  durable marker and the 8-line claim (UTF-16LE without a BOM by default; ASCII
  only as an explicit legacy-compat override), release the lock, then start
  Setup with /CLIPPERCLAIM. It then applies the target exit map (clear only the
  pre-write refusals, keep on 5/8/timeout/uncertain).

  Overrides exist only to drive the negative matrix (wrong id / roots in the
  claim file). They do not exist in the production helper and must not be added
  there.

.PARAMETER HoldAfterMarkerMs
  Write marker+claim, advertise readiness, sleep, then exit. Tests kill the
  process here to prove the OS releases the lock and the marker persists.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$TransactionRoot,
  [Parameter(Mandatory = $true)][string]$InstallDir,
  [Parameter(Mandatory = $true)][string]$Installer,
  [Parameter(Mandatory = $true)][string]$ClaimId,
  [Parameter(Mandatory = $true)][string]$BaseVersion,
  [Parameter(Mandatory = $true)][string]$TargetVersion,
  [Parameter(Mandatory = $true)][string]$EnvelopePath,
  [Parameter(Mandatory = $true)][string]$EnvelopeSha256,
  [string]$ClaimIdOverride = '',
  [string]$InstallRootOverride = '',
  [string]$TransactionRootOverride = '',
  [ValidateSet('utf16', 'ascii')][string]$ClaimEncoding = 'utf16',
  [int]$TimeoutSeconds = 60,
  [int]$HoldAfterMarkerMs = 0,
  [string]$ResultPath = ''
)

$ErrorActionPreference = 'Stop'
$started = (Get-Date).ToUniversalTime().ToString('o')

function Write-Result {
  param([hashtable]$Value)
  if (-not $ResultPath) { return }
  $parent = Split-Path -Parent $ResultPath
  if ($parent -and -not (Test-Path -LiteralPath $parent)) {
    $null = New-Item -ItemType Directory -Force -Path $parent
  }
  $Value.schema = 1
  $Value.kind = 'clipper-qa-helper-spec'
  $Value.started_at = $started
  $Value.finished_at = (Get-Date).ToUniversalTime().ToString('o')
  $json = ($Value | ConvertTo-Json -Compress -Depth 5)
  [System.IO.File]::WriteAllText(
    $ResultPath, $json, (New-Object System.Text.UTF8Encoding($false))
  )
}

function Resolve-Root([string]$Path) {
  $full = [System.IO.Path]::GetFullPath($Path)
  if ($full.Length -gt 3 -and $full.EndsWith('\')) {
    $full = $full.Substring(0, $full.Length - 1)
  }
  return $full
}

function Remove-Record([string]$Path) {
  if (-not (Test-Path -LiteralPath $Path)) { return $true }
  try {
    if ((Get-Item -LiteralPath $Path -Force).PSIsContainer) { return $false }
    [System.IO.File]::Delete($Path)
    return -not (Test-Path -LiteralPath $Path)
  } catch {
    return $false
  }
}

$root = Resolve-Root $TransactionRoot
$install = Resolve-Root $InstallDir
$markerPath = Join-Path $root 'setup-interlock.json'
$claimPath = Join-Path $root 'setup-claim.txt'
$journalPath = Join-Path $root 'activation.json'
$lockPath = Join-Path $root 'transaction.lock'

$fileClaimId = if ($ClaimIdOverride) { $ClaimIdOverride } else { $ClaimId }
$fileInstallRoot = if ($InstallRootOverride) { Resolve-Root $InstallRootOverride } else { $install }
$fileTransactionRoot = if ($TransactionRootOverride) { Resolve-Root $TransactionRootOverride } else { $root }
$envelopeHash = $EnvelopeSha256.ToLowerInvariant()

$base = @{
  setup_exit = $null
  decision = 'none'
  marker_written = $false
  claim_written = $false
  marker_exists_after = $false
  claim_exists_after = $false
  lock_acquired = $false
  lock_released_before_start = $false
  transaction_root = $root
  install_root = $install
  claim_id = $ClaimId
  file_claim_id = $fileClaimId
}

if (-not (Test-Path -LiteralPath $root)) {
  $null = New-Item -ItemType Directory -Force -Path $root
}

# ---------------------------------------------------------------------------
# 1. Take the shared byte lock.
# ---------------------------------------------------------------------------
$stream = $null
try {
  $stream = [System.IO.File]::Open(
    $lockPath,
    [System.IO.FileMode]::OpenOrCreate,
    [System.IO.FileAccess]::ReadWrite,
    [System.IO.FileShare]::ReadWrite
  )
  if ($stream.Length -lt 1) {
    $stream.WriteByte(0)
    $stream.Flush()
  }
  $stream.Lock(0, 1)
  $base.lock_acquired = $true
} catch {
  if ($null -ne $stream) { try { $stream.Dispose() } catch { } }
  $base.outcome = 'interlock-unavailable'
  $base.message = "$_"
  Write-Result $base
  exit 20
}

try {
  # -------------------------------------------------------------------------
  # 2. Prove identity under the lock, before writing anything.
  # -------------------------------------------------------------------------
  if (Test-Path -LiteralPath $markerPath) {
    $base.outcome = 'marker-present'
    Write-Result $base
    exit 21
  }
  if (Test-Path -LiteralPath $journalPath) {
    $base.outcome = 'journal-present'
    Write-Result $base
    exit 21
  }
  $buildInfo = Join-Path $install 'BUILD_INFO.txt'
  $firstLine = $null
  try {
    $firstLine = ([System.IO.File]::ReadAllLines($buildInfo))[0]
  } catch {
    $base.outcome = 'base-unreadable'
    Write-Result $base
    exit 21
  }
  if ($firstLine -ne ('Clipper ' + $BaseVersion)) {
    $base.outcome = 'base-mismatch'
    $base.message = "BUILD_INFO first line '$firstLine'"
    Write-Result $base
    exit 21
  }
  if (-not (Test-Path -LiteralPath $EnvelopePath)) {
    $base.outcome = 'envelope-missing'
    Write-Result $base
    exit 21
  }
  $actualEnvelope = (Get-FileHash -LiteralPath $EnvelopePath -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($actualEnvelope -ne $envelopeHash) {
    $base.outcome = 'envelope-mismatch'
    Write-Result $base
    exit 21
  }
  $installerHash = (Get-FileHash -LiteralPath $Installer -Algorithm SHA256).Hash.ToLowerInvariant()

  # -------------------------------------------------------------------------
  # 3. Durable marker, then the 8-line claim, both under the lock.
  # -------------------------------------------------------------------------
  $record = [pscustomobject]@{
    schema = 1
    kind = 'clipper-automatic-setup-interlock'
    phase = 'starting'
    installer = $Installer
    installer_sha256 = $installerHash
    target_version = $TargetVersion
    base_version = $BaseVersion
    envelope_sha256 = $envelopeHash
    install_root = $install
    transaction_root = $root
    started_at = $started
    setup_pid = 0
    qa_source = 'helper_spec.ps1'
  }
  $utf8 = New-Object System.Text.UTF8Encoding($false)
  $bytes = $utf8.GetBytes(($record | ConvertTo-Json -Compress))
  $markerStream = [System.IO.File]::Open(
    $markerPath,
    [System.IO.FileMode]::CreateNew,
    [System.IO.FileAccess]::Write,
    [System.IO.FileShare]::Read
  )
  try {
    $markerStream.Write($bytes, 0, $bytes.Length)
    $markerStream.Flush($true)
  } finally {
    $markerStream.Dispose()
  }
  $base.marker_written = $true

  $lines = @(
    'clipper-setup-claim/1',
    $fileClaimId,
    $BaseVersion,
    $TargetVersion,
    $installerHash,
    $envelopeHash,
    $fileInstallRoot,
    $fileTransactionRoot
  )
  $claimText = ($lines -join "`r`n") + "`r`n"
  if ($ClaimEncoding -eq 'ascii') {
    # Legacy/compat form: printable-ASCII paths only. The production helper
    # never chooses this for a non-ASCII path.
    [System.IO.File]::WriteAllText($claimPath, $claimText, [System.Text.Encoding]::ASCII)
  } else {
    # Primary contract: UTF-16LE without a BOM.
    $claimEncodingObject = New-Object System.Text.UnicodeEncoding($false, $false)
    [System.IO.File]::WriteAllText($claimPath, $claimText, $claimEncodingObject)
  }
  $base.claim_written = $true

  # QA-only hook: advertise readiness and sleep while the FileStream.Lock is
  # still held. The lock-interop test waits for this flag and then proves that
  # msvcrt.locking is excluded. The normal path below still releases the lock
  # before Start-Process, as the wire contract requires.
  if ($HoldAfterMarkerMs -gt 0) {
    [System.IO.File]::WriteAllText(
      (Join-Path $root 'helper-hold.flag'), "held`r`n", (New-Object System.Text.UTF8Encoding($false))
    )
    Start-Sleep -Milliseconds $HoldAfterMarkerMs
    $base.outcome = 'helper-held'
    $base.decision = 'kept'
    $base.marker_exists_after = Test-Path -LiteralPath $markerPath
    $base.claim_exists_after = Test-Path -LiteralPath $claimPath
  }
} finally {
  if ($null -ne $stream) {
    try { $stream.Unlock(0, 1) } catch { }
    try { $stream.Dispose() } catch { }
    $stream = $null
  }
}

if ($HoldAfterMarkerMs -gt 0) {
  Write-Result $base
  exit 0
}

# ---------------------------------------------------------------------------
# 4. Release the lock BEFORE starting Setup. This is the whole point.
# ---------------------------------------------------------------------------
$base.lock_released_before_start = $true

try {
  $proc = Start-Process -FilePath $Installer `
    -ArgumentList "/S /CLIPPERCLAIM=$ClaimId /D=$install" `
    -PassThru -ErrorAction Stop
} catch {
  $base.outcome = 'launch-failed'
  $base.decision = 'kept'
  $base.message = "$_"
  $base.marker_exists_after = Test-Path -LiteralPath $markerPath
  $base.claim_exists_after = Test-Path -LiteralPath $claimPath
  Write-Result $base
  exit 22
}

$exited = $false
try {
  $exited = $proc.WaitForExit([int]($TimeoutSeconds * 1000))
} catch {
  $exited = $false
}

if (-not $exited) {
  & "$env:SystemRoot\System32\taskkill.exe" /F /PID $proc.Id /T | Out-Null
  try { $null = $proc.WaitForExit(10000) } catch { }
  $base.outcome = 'timeout'
  $base.decision = 'kept'
  $base.setup_exit = 124
  $base.marker_exists_after = Test-Path -LiteralPath $markerPath
  $base.claim_exists_after = Test-Path -LiteralPath $claimPath
  Write-Result $base
  exit 23
}

try {
  $proc.Refresh()
  $exitCode = [int]$proc.ExitCode
} catch {
  $base.outcome = 'uncertain'
  $base.decision = 'kept'
  $base.message = 'exit code unreadable'
  $base.marker_exists_after = Test-Path -LiteralPath $markerPath
  $base.claim_exists_after = Test-Path -LiteralPath $claimPath
  Write-Result $base
  exit 24
}

$base.setup_exit = $exitCode
$preWrite = @(2, 3, 4, 6, 7) -contains $exitCode

if ($exitCode -eq 0) {
  # Setup quarantined the marker/claim itself after a verified install.
  $base.outcome = 'installed'
  $base.decision = 'quarantined-by-setup'
} elseif ($preWrite) {
  $base.outcome = "setup-exit-$exitCode"
  $markerGone = Remove-Record $markerPath
  $claimGone = Remove-Record $claimPath
  if ($markerGone -and $claimGone) {
    $base.decision = 'cleared'
  } else {
    # A record that could not be removed must stay visible, never be reported
    # as safely cleared.
    $base.decision = 'kept'
    $base.message = 'pre-write refusal but a record could not be removed'
  }
} else {
  $base.outcome = "setup-exit-$exitCode"
  $base.decision = 'kept'
}

$base.marker_exists_after = Test-Path -LiteralPath $markerPath
$base.claim_exists_after = Test-Path -LiteralPath $claimPath
Write-Result $base
exit 0
