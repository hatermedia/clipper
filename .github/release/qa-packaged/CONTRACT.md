# Packaged QA harness contract (not yet implemented)

This directory intentionally contains **no `run.ps1`**. The future release
pipeline fails closed until a full packaged-install harness is committed here
and reviewed. Static signed-artifact QA is not a substitute for installing,
smoke-testing, and uninstalling the exact signed installer.

## Required entry point

`.github/release/qa-packaged/run.ps1` must be a PowerShell script with:

```powershell
param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$ReleaseTag,
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$OutDir
)
```

`SignedRoot` contains the exact `release/` and `evidence/` trees that the
signed QA job downloaded. The harness must not download, build, sign, upload, or
publish anything. It must run on a disposable GitHub-hosted Windows runner.

On success it writes `<OutDir>/qa-packaged-report.json`:

```json
{
  "schema": 1,
  "kind": "clipper-packaged-qa",
  "passed": true,
  "version": "0.9.14",
  "mode": "compact",
  "source_commit": "<40 hex>",
  "release_tag": "v0.9.14",
  "installer_sha256": "<sha256 of ClipperSetup-<version>.exe>",
  "portable_sha256": "<sha256 of clipper-<version>-windows-x64-native.zip>",
  "checks": {
    "install": true,
    "smoke_test": true,
    "uninstall": true,
    "payload_parity": true
  },
  "completed_at_utc": "2026-01-01T00:00:00Z"
}
```

It must exit non-zero on any failed or inconclusive check and must not write a
passing report in that case.

## Minimum checks the harness must prove

1. The installer bytes match the signed versioned checksums and are the exact
   artifact verified by the static QA job.
2. A silent install completes and the installed tree reports the exact version
   and source commit.
3. `Clipper.exe --smoke-test` succeeds offscreen from the installed payload.
4. Payload parity against `ClipperManifest-<version>.json` passes for the
   installed tree.
5. The provisioned stable launcher exists, its build metadata pins the exact
   release key, and its file hashes match.
6. Silent uninstall removes the install and launcher trees and their known
   registry entries while leaving unrelated user data intact.
7. For compact mode, the published compact assets are staged and verified
   against the exact base manifest, without activating them.

Until this contract is implemented and independently reviewed, the signed QA
job fails at the packaged-QA step and the publication workflow cannot proceed.

When the harness is added, update
`tests/test_release_automation_workflow.py`, which currently asserts that
`run.ps1` is absent so the fail-closed state is not mistaken for a working
harness.
