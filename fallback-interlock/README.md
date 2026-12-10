# Automatic-Setup fallback interlock — external QA lane (prepared, not dispatched)

This subtree is a **prepared, self-contained QA lane** for the approved Clipper
automatic-fallback hand-off. It is not a release build, not a packaging change,
and not evidence yet: nothing here has been pushed, dispatched, or executed on
the user host.

Read `CONTRACT.md` first; it is the frozen wire contract this lane enforces.

## What the lane proves (once hosted)

| Area | Evidence produced |
| --- | --- |
| Byte-lock interop | Python owner blocks Setup (`exit 6`); Setup owner blocks Python (`TransactionBusy`), in both the normal and `allow_setup_marker` paths; zero-byte lock is grown by either side; OS releases the byte on process death. |
| Claim honoured | `exit 0`, exact synthetic payload bytes, registry version, marker+claim moved to `quarantine` with unchanged bytes; the default claim is UTF-16LE without a BOM, the legacy ASCII form is also honoured, and a Unicode install root round-trips. |
| Claim refused | wrong token, target version, install root, transaction root, missing marker/claim, UTF-8 BOM, UTF-16LE BOM, short id, truncated claim, directory at a record path, malformed switch, no prior install, missing state root, UNC root — all observed as `exit 7`/`exit 6` with the install tree, state root (including the lock file) and registry value byte-identical before/after, no payload, no quarantine. |
| Marker persistence | Helper killed after marker write, Setup killed while the marker exists: marker+claim remain, the byte lock is free, `transaction_lock` raises `SetupInterlockBlocked`, recovery returns `unresolved`. |
| Helper exit map | Spec helper clears only on 2/3/4/6/7, keeps on 5/8/timeout; observed via `helper-result.json` and file presence. |
| Generated helper | The actual `src/clipper/update.py` helper script (production generator + writer + `_validated_interlock`) writes UTF-16LE claim bytes, passes the claim id, clears on exit 7, keeps on exit 8, refuses an existing marker, and archives a terminal `rolled_back` journal. |
| Manual repair | Complete verified install → records quarantined (journal, claim, marker, marker last) under the lock; unverified install → `exit 8`, nothing cleared; repair cannot run while another owner holds the lock. |
| Journal terminal | `rolled_back` clears only when no marker is present; marker present forces `unresolved` and leaves the journal untouched; in-flight journal without signed authority stays unresolved; exact-root mismatch moves nothing. |
| Legacy 0.9.11 route | Manual install with no claim/marker/journal succeeds, keeps user files, writes no records, does not create the state root on a first install, and is still refused while another owner holds the lock. |

All behavioural assertions are exit codes, file existence, exact bytes,
SHA-256 digests and observed exceptions. Log text is never the verdict.

## What it does **not** prove

- not a signed packaged release, not the 0.9.12/0.9.13 two-hop proof;
- not `launch_installer`'s signed-release gate (`ReleaseInfo`,
  `_verified_digest`, Ed25519 envelope verification). The generated helper is
  exercised by calling the production generator directly, so no local signed
  metadata is fabricated; that gate is a separate evidence gap.
- not a real install/activation/UI run on a user machine.

## Files

```text
clipper-updater-qa/
  .github/workflows/fallback-interlock-qa.yml   hosted-only, read-only lane
  fallback-interlock/
    CONTRACT.md                                 frozen wire contract
    README.md                                   this file
    READINESS.md                                short readiness/gap report
    scripts/build_fixture.py                    extracts gated blocks, compiles fixture
    scripts/helper_spec.ps1                     QA spec implementation of the helper
    tests/conftest.py                           fixtures, opt-in gate, evidence
    tests/harness.py                            paths, claim bytes, sentinels, runner
    tests/test_lock_interop.py                  both lock directions
    tests/test_claim_matrix.py                  honour + encoding/refusal matrix
    tests/test_marker_lifecycle.py              persistence + spec helper exit map
    tests/test_product_helper.py                generated update.py helper lane
    tests/test_manual_repair.py                 repair under lock, foreign target
    tests/test_journal_terminal.py              rolled_back vs unresolved
    tests/test_legacy_manual.py                 legacy manual compatibility
    tests/test_harness_contract.py              harness/provenance self-checks
```

The fixture is **generated at test time** from
`source/packaging/clipper.nsi`: the defines, vars, `TestPathExists`,
`TestReparsePoint`, `TestIsDirectory`, `ClaimLine`, `ValidateTransactionRoot`,
`AcquireTransactionLock`, `ReleaseTransactionLock`,
`PrepareTransactionInterlock`, `DetectTransactionClaimEncoding`,
`AssertTransactionClaim`, `VerifyInstallComplete`, `QuarantineStateFile`,
`QuarantineTransactionResidue` and `CompleteTransactionInterlock` blocks are
copied verbatim, hashed into `provenance.json`, and asserted byte-identical in
the compiled script. Drift fails the lane instead of silently testing a stale
copy. Only the installer shell around them is replaced by the small fixture
shell (synthetic payload, no launcher/signing/runtime). The shell resolves the
installed folder from the same HKCU key production uses, because the automatic
helper does not pass `/D`.

## How it is meant to run

Hosted only, as exactly one harness-only commit on the candidate:

1. manager creates the QA branch from the final candidate;
2. the harness commit adds only this workflow file and `fallback-interlock/**`;
   the updater-UI workflow is not part of the candidate and does not ride this
   branch;
3. push the **exact unique** pin-time branch recorded in `READINESS.md` (or
   dispatch with the exact parent SHA on that branch); the pin step refuses any
   other ref;
4. inspect `clipper-fallback-interlock-<sha>`:
   `interlock-summary.json` (both `fixture_exit` and `product_helper_exit`),
   `evidence/powershell-launcher.json` (absolute 5.1 exe, module path/source,
   version/edition, Utility manifest and known-file digest),
   `evidence/session.json` (`by_lane`), per-test JSON,
   `fixtures/*/provenance.json`, generated `product-helper-*.ps1` scripts and
   `SHA256SUMS.txt`.

Local invariants enforced by the harness:

- every job fails closed unless `RUNNER_ENVIRONMENT=github-hosted`;
- `contents: read` / `actions: read`, `persist-credentials: false`, no secrets;
- the QA commit may only change the allow-listed harness paths;
- installer execution additionally requires
  `CLIPPER_INTERLOCK_QA_ALLOW=1`, which the workflow sets and which a normal
  developer host does not have. Static/journal tests alone run without it.
- the fixture reads and writes `HKCU\Software\Clipper` exactly as production
  does (the automatic helper does not pass `/D`, so Setup resolves the install
  from that key). Opt in only on a disposable runner; a host with a real Clipper
  install is not isolated by the fixture.

## Runtime dependencies

| Dependency | Why | Gap |
| --- | --- | --- |
| `windows-latest` runner | Setup fixture, `msvcrt`, registry, HKCU | none; the lane refuses non-Windows. |
| NSIS 3+ `makensis` | compile the fixture; `FileReadUTF16LE` is NSIS 3 | usually present on the image; the workflow falls back to `choco install nsis -y`, then fails if the version is not 3.x. |
| `pytest` | test runner | installed with one `pip install pytest`; the candidate's runtime extras are not installed (the lane imports only `clipper.update`, `update_activate` and `update_manifest`, all stdlib-only). |
| PowerShell 5.1 | spec helper and the generated product helper | present on the image. The harness launches the absolute `System32\WindowsPowerShell\v1.0\powershell.exe`, gives every child an explicit built-in `PSModulePath` (or a clean environment) and preflights 5.1/Desktop, `Microsoft.PowerShell.Utility` and a known SHA-256 before tests. This prevents the pwsh -> python -> powershell.exe grandchild from inheriting PowerShell 7 module paths. |

## Wire contract changes now landed in the candidate (working tree)

1. helper releases `transaction.lock` **before** `Start-Process`;
2. helper writes the durable marker (UTF-8 no BOM) and the 8-line claim
   (UTF-16LE no BOM) under that lock;
3. helper passes `/CLIPPERCLAIM=<32 hex>`;
4. helper clears only on proven pre-write exits, re-holds the lock first, and
   verifies the records belong to this attempt;
5. timeout/uncertain keep the marker;
6. the build switch `-SetupInterlock` is off by default and requires the claim
   helper; the installer carries the signed-release marker
   `ClipperSetupInterlockProtocol1`;
7. Setup detects UTF-16LE from `63 00`, accepts legacy ASCII, and refuses BOM or
   unknown encodings without guessing.

Remaining before a release claim: the signed release metadata path
(`launch_installer` gate + protocol in the Ed25519 envelope), the actual
`-SetupInterlock` release build, and the two-hop packaged proof. The harness
asserts the build switch is off by default, so a partial enable fails loudly.
Changing the claim field list/order/encoding requires updating `CONTRACT.md`,
the spec helper, `harness.claim_bytes`, the product helper and the matrix
together.

## Deliberate non-goals

- No `build_installer.ps1`, PyInstaller, model staging, FFmpeg or signing.
- No product, packaging, config or key edits.
- No remote, push or dispatch in this preparation wave.
- No execution of an installer, UI or activation on the user host.
