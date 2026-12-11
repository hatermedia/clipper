# Packaged QA harness contract

Status: **full-only and compact runtime proofs implemented; awaiting an
independently reviewed hosted run.** `.github/release/qa-packaged/run.ps1` is the
entry point. A `compact` run authenticates the exact public base, then performs
two real packaged runs on the disposable runner:

1. exact base install -> app-side stage and consent -> real launcher
   `apply --relaunch`;
2. base reinstall -> app-side stage and consent -> a runner-held install root
   forces the first rename to fail -> the real launcher records the correlated
   refusal and relaunches the prior app itself -> that app consumes its own
   consent and starts the one signed full installer -> the final target app is
   observed.

The harness never writes an apply outcome, a fallback decision, a Setup claim or
a "success" state. Static checks never stand in for the runtime proof. Any path
that is not implemented or not measurable fails closed.

## Entry point

`.github/release/qa-packaged/run.ps1` is a PowerShell script with:

```powershell
param(
    [Parameter(Mandatory = $true)][string]$SignedRoot,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Mode,
    [string]$BaseVersion = '',
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$ReleaseTag,
    [Parameter(Mandatory = $true)][string]$ExpectedPublicKey,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string]$BaseAssetsRoot = '',
    [string]$StaticQaReport = ''
)
```

`SignedRoot` contains the exact `release/` and `evidence/` trees the signed QA
job downloaded. `BaseAssetsRoot`, for compact mode only, contains the exact
public base installer, manifest, checksums, signature and portable zip that the
workflow downloaded read-only; `run.ps1` authenticates those bytes itself.
`StaticQaReport` is the already-passed signed static QA report, so packaged QA
cannot run before or without static QA. The harness must not download, build,
sign, upload, or publish anything.

`compact.ps1` and `qa_tools/` implement the compact runtime proof. `contract.json`
holds only behavioral expectations (first-rename bound, transient WinErrors,
per-run quotas, timeouts), never a release version or site pin.

## First gate

Before reading, extracting, or executing any signed artifact, the harness
refuses unless:

- it runs on a GitHub-hosted Windows X64 runner from `refs/heads/main` via
  `workflow_dispatch` in `hatermedia/clipper`, with `GITHUB_ACTIONS=true`;
- `GH_TOKEN`, `GITHUB_TOKEN`, `CLIPPER_SIGNING_KEY`, `CLIPPER_SIGN_KEY_PATH`,
  `CLIPPER_SIGN_SOURCE` and the documented QA bypass variables are absent from
  its environment;
- the disposable profile is clean: no Clipper install tree, launcher tree, user
  state root, process, or Clipper registry key exists.

The compact fixture additionally refuses unless `RUNNER_TEMP` is a non-reparse
directory containing `OutDir`. Any guard failure exits non-zero without touching
`SignedRoot`.

## Windows PowerShell 5.1 preflight and scoped product environment

The hosted harness runs under `pwsh`. The installed product generates its
automatic-Setup helper with the absolute in-box
`C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`, and that helper
inherits the app/lane environment. A GitHub `pwsh` module path therefore makes
the 5.1 child resolve `Get-FileHash` from the wrong Utility layer, so the
product helper logs `signed envelope unreadable` before Setup even though the
signed envelope and pinned key are unchanged. This was proved on the external
QA lane (runs `48618598071`, `48625812582`, `48627379683` and the later signed
two-hop lane) and is an environment defect, not a signature defect.

The signed two-hop acceptance for that external QA ref passed on run
`48722396935` at QA commit `6a28975`. This module ports only the proven host
preflight and the scoped product environment from that ref; it makes no new
hosted-run or release-acceptance claim of its own.

`qa_tools/ps51_preflight.py` reproduces that inheritance before any packaged
process starts: it runs the exact absolute system 5.1 host (never a `PATH` hit,
never a wrapper, shim or copied binary) with the inherited environment and
records `PSVersion`, `PSEdition`, `$PSHOME`, the actual child executable,
`Get-Command Get-FileHash` type/module/version or the exact error, and
`Get-FileHash -LiteralPath <path> -Algorithm SHA256` for the frozen release
envelope and the expected app-default state-root envelope path. When the
inherited `PSModulePath` contains a PowerShell 7 root, the same probe runs again
with only the verified in-box Desktop module root (`$PSHOME\Modules`).

The report `powershell-preflight.json` retains both the original and clean
(control) probes, `pwsh_module_path_detected`, `corrected`, the exact envelope
digests and the hygiene flags. Only when the clean run proves the real
`Get-FileHash` is the harness allowed to set `PSModulePath` to that verified
module root, and only around product process creation: the silent installer,
the packaged launcher, the Python driver that calls the installed product
module, and the uninstaller. The harness restores its own `pwsh` module path in
`finally` after each `Start-Process`. No product file, wrapper directory, PATH
entry, alternate host, TLS bypass or signature bypass is introduced.

After staging, the same probe runs against the actual staged envelope
`<transaction_root>\ClipperPayload-<version>.json` in the product-inherited
environment and requires its SHA-256 to equal both the signed envelope digest
and the staged summary digest. A bounded wait covers a slow file publish; if the
path is still absent or does not match, `staged-envelope-evidence.json` records
the transaction-root candidates, the `staged/` flag, the expected digest and the
full preflight, and the run fails closed.

## Report

On every reachable outcome the harness writes `<OutDir>/qa-packaged-report.json`
(plus `qa-packaged.log`, `transcript.txt` and, for compact,
`compact-runtime-evidence.json`) and exits non-zero unless every required check
passed:

```json
{
  "schema": 1,
  "kind": "clipper-packaged-qa",
  "repository": "hatermedia/clipper",
  "passed": true,
  "version": "<target version>",
  "mode": "compact",
  "base_version": "<base version>",
  "source_commit": "<40 hex>",
  "release_tag": "v<target version>",
  "public_key": "<64 hex>",
  "plan_sha256": "<sha256 of evidence/release-plan.json>",
  "build_report_sha256": "<sha256 of evidence/build-report.json>",
  "signing_report_sha256": "<sha256 of evidence/signing-report.json>",
  "installer_sha256": "<sha256 of ClipperSetup-<version>.exe>",
  "portable_sha256": "<sha256 of clipper-<version>-windows-x64-native.zip>",
  "manifest_sha256": "<sha256 of ClipperManifest-<version>.json>",
  "payload_sha256": "<sha256 of ClipperPayload-<version>.zip>",
  "envelope_sha256": "<sha256 of ClipperPayload-<version>.json>",
  "base_manifest_sha256": "<sha256 of public base manifest>",
  "base_installer_sha256": "<sha256 of public base installer>",
  "base_checksums_sha256": "<sha256 of public base SHA256SUMS>",
  "base_signature_sha256": "<sha256 of public base .sig>",
  "base_portable_sha256": "<sha256 of public base portable zip>",
  "checks": {
    "install": true,
    "smoke_test": true,
    "uninstall": true,
    "payload_parity": true,
    "launcher_parity": true,
    "portable_parity": true,
    "sentinels_preserved": true,
    "base_authenticated": true,
    "compact_runtime": true,
    "compact_apply_relaunch": true,
    "automatic_full_fallback": true,
    "fallback_once": true,
    "fallback_no_manual_restart": true
  },
  "compact_evidence": {},
  "reason": "",
  "failures": [],
  "guard": {},
  "cleanup": {},
  "completed_at_utc": "2026-01-01T00:00:00Z"
}
```

`passed: true` is reachable only when every full-only check and, in compact mode,
every compact check is a strict `true`. A failed or inconclusive check never
writes a passing report. The three signed-envelope digests are recomputed from
the exact evidence bytes; the base pins are recomputed from the authenticated
public bytes.

## Checks the harness proves (both modes)

1. The exact target bytes: `ClipperSetup-<version>.exe`, portable zip and
   manifest match the signed versioned checksums, the signed-release gate passes,
   and the asset digests equal the signed static QA report. The signed plan,
   static report and pinned key all describe the same commit/version/mode/tag.
   `plan_sha256`, `build_report_sha256` and `signing_report_sha256` are recomputed
   from the exact signed evidence files.
2. A silent install completes and the installed tree reports the exact version
   and source commit (`FileVersion`, `ProductVersion`, `BUILD_INFO.txt`,
   `DisplayVersion`, `InstallLocation`, `Software\Clipper`).
3. `Clipper.exe --smoke-test` succeeds offscreen from the installed payload with
   `CLIPPER_FFMPEG` cleared.
4. Installed payload parity against `ClipperManifest-<version>.json` passes, and
   the portable zip tree passes the same manifest.
5. The provisioned stable launcher exists with all three markers, its build
   metadata pins exactly the release key, every listed file matches size and
   SHA-256, no unlisted file is present, and `launcher.json` points at the
   expected roots.
6. Silent uninstall removes the payload files, launcher tree and known registry
   entries while preserving unrelated user sentinels planted at the install root,
   in `bin/`, in `licenses/`, and in the shared user state root.
7. Cleanup leaves the disposable runner clean enough for a re-run.

## Checks the harness proves (compact additional)

1. **Base authentication.** The exact published base installer, manifest,
   checksum file, signature and portable zip match the dispatch pins, the signed
   target's base manifest is byte-identical, the base checksum file is signed by
   the pinned key, and `verify_base_assets.py` proves each required digest. The
   authenticated base pins are carried into the report.
2. **`compact_apply_relaunch`.** The exact public base is installed. The
   installed product (not the harness) discovers the runner-only target release,
   proves the compact offer, downloads and verifies the signed payload, stages the
   exact signed chain, and records its own consent. The real packaged
   `ClipperLauncher.exe apply --relaunch --progress --attempt-id` then applies the
   update, writes the durable outcome, and starts the target app. The harness
   proves: launcher exit 0; outcome `applied`+`relaunched` with the matching
   attempt and envelope digest; target version/commit; payload parity; no backup
   or journal; lock released; exactly one payload GET and zero full-installer
   GETs; and a target-version Clipper child of the launcher.
3. **Forced first-rename refusal with the signed base intact.** The base is
   reinstalled and sentinels planted. A second app-side stage/consent is made.
   The runner opens the install root with no delete sharing, proves the mechanism
   on a throwaway directory first (WinError 32), and holds the real root. The real
   launcher `apply --relaunch` must retry the first rename its contract count,
   then write a durable refusal with `status=refused`, `applied=false`,
   `install_state` `unchanged` or `rolled_back`,
   `install_state_evidence=signed-base-verified`, a transient WinError, and the
   matching attempt id. The harness records its verdict **before** releasing the
   hold, releases it, and proves the rename path is open again. A hold release
   before Setup is mandatory; `claim_before_release` and `setup_before_release`
   must both be false.
4. **Prior app AUTO relaunched by the launcher.** After the refusal, exactly one
   `Clipper.exe` child of the launcher PID starts in the base install. The
   harness never starts it.
5. **`automatic_full_fallback`.** The relaunched prior app consumes its own
   consent record (the original consent file is gone and its `.used` sibling
   exists), writes the one signed Setup marker/claim through the product helper,
   and starts Setup with `/CLIPPERCLAIM=<32 hex>` (UTF-16LE, no BOM). The update
   log records a handoff with `wait_pid` equal to that prior app PID and
   `interlock=True`. The helper result is `outcome=installed` for the exact
   version/tag key.
6. **`fallback_once`.** Exactly one `ClipperSetup` process starts, exactly one
   full-installer GET is served, its body length equals the signed installer
   bytes, the cached installer is the exact signed installer, and the compact
   payload is not fetched again.
7. **`fallback_no_manual_restart`.** The process ledger for the fallback window
   contains exactly two distinct `Clipper.exe` processes: the prior app whose
   parent is the launcher, and the final app started after Setup. No third or
   unexplained launch is tolerated, so no manual app restart or harness-started
   Clipper can participate.
8. **Final state.** The installed target reports the exact version/commit, the
   complete target payload matches the signed manifest, the planted user
   sentinels survive, the final app is the target version, and no activation
   journal, backup, Setup marker or Setup claim remains.
9. **Transport guard.** A disposable self-signed test certificate is trusted
   only per process via `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE`; a stock-ssl probe
   must succeed and the certificate must be absent from both runner trust
   stores. The runner-only hosts mapping is restored in `finally`. TLS
   verification is never disabled and the product's Ed25519 check and pinned key
   are unchanged.
10. **Windows PowerShell 5.1 environment.** Before any packaged process starts,
    the absolute in-box 5.1 host proves the inherited `Get-FileHash` outcome and
    a clean Desktop-module control run; after staging, the actual
    `<transaction_root>\ClipperPayload-<version>.json` must hash to the signed
    envelope digest in that product-inherited environment. Both reports
    (`powershell-preflight.json`, `staged-powershell-preflight.json`) and the
    staged evidence are retained. Only the verified module root is scoped, only
    around product process creation; the harness keeps its own `pwsh` path.

## Explicit non-claims

- No GUI consent click is simulated. The harness invokes the installed app's own
  `record_fallback_attempt` at the same consent boundary the desktop uses, and
  the installed app's own update/stage functions. It never writes an apply
  outcome, decision, claim or success state.
- The runner-only loopback serves the exact signed bytes but is not a claim that
  the public release endpoint was exercised.
- The signing custodian signs offline. QA holds no private key and claims only
  checksum-bound provenance and signature validity.
- The PowerShell 5.1 preflight is QA-only environment evidence. It never
  patches, wraps or emulates the product helper, and it exposes no alternate
  host, TLS bypass or signature bypass.
- No release is published, tagged, drafted or promoted by this harness.
