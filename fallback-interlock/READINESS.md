# Readiness â€” fallback interlock lane (prep wave, dual-encoding)

**Prepared, not run, not pushed.** No product file, packaging file, key, config,
installer, UI, activation or test was executed on the user host. Nothing was
committed or dispatched.

## Ready

- Hosted-only, read-only workflow: `.github/workflows/fallback-interlock-qa.yml`
  (`pin` â†’ `source-contract` / `fixture-interlock`), with two separately
  recorded exits in the fixture job: `fixture.exit` and `product-helper.exit`.
- Deterministic synthetic fixture built at test time from the candidate's gated
  `packaging/clipper.nsi` blocks (now including `DetectTransactionClaimEncoding`
  and the `ClaimLine` macro), with SHA-256 provenance per block and a
  byte-identical check of the generated script.
- Claim defaults aligned with the new reader: **UTF-16LE without a BOM**, CRLF,
  eight lines; legacy **ASCII** honoured as a compat case; UTF-8 BOM and
  UTF-16LE BOM refused; one Unicode install-root case (`Clipper-æ—¥æœ¬èªž`) proves
  the wide reader round-trips the path through `quarantine`.
- Generated product helper lane: the test calls the production
  `_helper_script` generator, `_write_helper_script` writer and
  `_validated_interlock` validator, then runs the resulting PowerShell script
  against the compiled fixture. It proves UTF-16LE claim bytes written by the
  helper, the claim-id handshake, exit-7 clear, exit-8 keep, existing-marker
  refusal and terminal `rolled_back` journal archiving.
- Safety interlocks: hosted-runner gate, `contents: read` / `actions: read`, no
  secrets, `persist-credentials: false`, one harness-only commit on `HEAD^`,
  exact branch `qa/fallback-interlock` only, no updater-UI workflow on the
  branch, and `CLIPPER_INTERLOCK_QA_ALLOW=1` required to launch any helper or
  fixture.

## Not ready / needs a decision

| Item | State |
| --- | --- |
| Candidate pin | **`6392a70e7a72833ceaaa5c0b0d6a09eeafdcea18`** â€” prior pin `34074c7` plus the helper post-handoff marker fix (only `src/clipper/update.py` + `tests/test_update.py`); the snapshot/ClaimLine trim is unchanged. The older `34074c7` evidence below remains historical. |
| Generated helper vs `launch_installer` | The lane exercises the generated script directly. `launch_installer`'s signed-release gate (`ReleaseInfo`, `_verified_digest`, Ed25519 envelope) is intentionally **not** simulated; that remains a separate signed-metadata evidence gap. |
| Signed release marker | The `.nsi` carries `ClipperSetupInterlockProtocol1` only under the define; the build's `-SetupInterlock` switch is off by default and `update_manifest.SETUP_INTERLOCK_PROTOCOL` is pinned to 1. The harness asserts the default-off switch and the marker; it does not build or sign a release. |
| Claim protocol | UTF-16LE no BOM is primary; ASCII is legacy/compat. Any field/order/encoding change must be routed through the manager and applied to `CONTRACT.md`, `helper_spec.ps1`, the product helper and `harness.claim_bytes` together. |
| NSIS on the runner | NSIS 3+ is required for `FileReadUTF16LE`; the workflow falls back to `choco install nsis -y` and fails with an explicit message if the version is not 3.x. First hosted run will confirm. |
| Exit-code reality | Setup uses `SetErrorLevel` + `Abort` in a `Section`; the 6/7/8 split has only been compile-checked so far. The first hosted run may reveal that NSIS reports 2 instead. That is a product finding the lane is designed to surface, not a harness assumption. |
| `install_root` text form | The helper does not pass `/D`; Setup resolves the installed folder itself. The helper writes `$installDir` from the installed exe. A registry path that differs by canonicalisation (case, 8.3, symlink) could still mismatch; the fixture adds production-like HKCU resolution so the real-helper lane exercises that path. |
| Unicode state root | The Unicode case uses a Unicode **install** root with an ASCII state root, keeping the fixture's compile-time `TRANSACTION_ROOT` deterministic. The same wide comparison covers a Unicode `%LOCALAPPDATA%`, but it is not separately compiled here. |

## Scope boundaries

- `source/` = candidate checkout, `qa/` = harness checkout; the workflow proves
  the candidate is exact and clean and the QA commit only touches
  `fallback-interlock/**` and its workflow file.
- No release build, PyInstaller, model, FFmpeg, signing, release download,
  default-branch change, or secret.
- The lane proves the Setup-side contract, the journal/lock semantics and the
  generated helper script. It does not prove a signed packaged two-hop release,
  the release-verification gate, or a real activation.
- Exact ref: only the unique pin-time branch
  `qa/fallback-interlock-6392a70-20261211T0636` is accepted; the pin step rejects
  any other ref. The workflow file is the only QA workflow in the QA commit, so
  the updater-UI workflow is not carried onto this branch.

## Suggested first run

1. Manager confirms the candidate SHA and that the helper/encoding changes are
   committed or deliberately expected-red.
2. Create the QA branch from that SHA, add this subtree plus the workflow as one
   commit.
3. Push the unique pin-time branch; inspect
   `clipper-fallback-interlock-<sha>/interlock-summary.json`
   (`fixture_exit`, `product_helper_exit`), `evidence/session.json`
   (`by_lane`), `fixtures/*/provenance.json`, the generated
   `product-helper-*.ps1` scripts and the per-test JSON before reading the check
   colour.

## Pin-time corrections (harness only, QA branch)

The prepared workflow was corrected once at pin time because the approved run
needed a unique branch and real source-suite evidence:

- trigger and pin check now use the exact unique branch
  `qa/fallback-interlock-c035f64-20261210T1840` instead of the shared
  `qa/fallback-interlock` name;
- a separate `source-suite` job installs the candidate with `.[dev,desktop]`
  (and FFmpeg for the full suite) and records `targeted` and `full` lanes with
  their own exit files and JUnit XML, independent of the fixture job;
- `QT_QPA_PLATFORM=offscreen` is set globally, matching the previously green
  hosted full-suite configuration;
- the prepared fixture job used `${{ runner.temp }}` in **job-level** `env`,
  which GitHub rejects at workflow-parse time (`context "runner" is not allowed
  here`). The first push attempt (run 48615105969) failed before any job
  started. The two values are now written to `$GITHUB_ENV` from a step, so the
  runner temp paths are preserved;
- the static `test_harness_contract.py` branch literals were rebound to the same
  unique branch, because that self-check reads the workflow text. Without it the
  renamed workflow would make the harness contract lane fail on its own text;
- the NSIS locator assigned a `Where-Object` pipeline result directly, so a
  single surviving path became a scalar string and `$candidates[0]` was the
  character `C`. Hosted run 48615810157 failed the fixture job before compiling
  anything (`The term 'C' is not recognized`). Both assignments are now wrapped
  in an outer array and use an explicit `Count`.

The first hosted run on `...T1830` (48615810157) passed the pin, source-contract
and source-suite jobs and exposed only that NSIS locator defect.

The next hosted run (`...T1835`, 48617048025) then proved the fixture compiles
and executes but exposed further QA-harness defects, not product findings:

- most claim-mode cases invoked Setup without `/CLIPPERCLAIM`, so they took the
  manual route and installed instead of refusing; the claim matrix now passes
  the switch explicitly. Manual-route tests are unchanged;
- the fixture job runs under `pwsh`, whose raw `PSModulePath` leaked into the
  `powershell.exe` *grandchildren* (`pwsh -> python -> powershell.exe`). The
  PowerShell 7 module directory shadowed Windows PowerShell's own
  `Microsoft.PowerShell.Utility`, so `Get-FileHash` disappeared while preloaded
  cmdlets still worked; the spec helper and the generated product helper both
  depend on it. The final run's step-level `PSModulePath` pin did not take effect
  in the grandchild (the same CommandNotFound persisted), and the diagnostic that
  would have shown it was itself mangled by pwsh `$PSVersionTable` expansion, so
  the child value was never recorded. The stale pin is removed. The correction is
  now at the Python subprocess boundary: every helper child gets an explicit
  `$PSHOME\Modules` built-in path (with a clean-environment fallback) and a
  bounded preflight proves the absolute `powershell.exe`, 5.1/Desktop,
  `Microsoft.PowerShell.Utility` and a SHA-256 of known bytes before any test.
  The preflight and the session hook are hard failures, never skips, and the
  workflow keeps a separate non-gating diagnostic that records the raw
  grandchild environment for the next run.
- the QA-only `-HoldAfterMarkerMs` path wrote its `helper-hold.flag` *after* the
  helper had released the byte lock, so the FileStream.Lock interop test would
  have inverted once `Get-FileHash` worked. The flag and sleep now happen while
  the lock is held; the normal path still releases the lock before
  `Start-Process`.

Re-run evidence is pending a manager pin. No new push or dispatch was made from
this correction. The five valid-claim refusals (exit 7) remain the other
worker's claim-reader diagnosis and are untouched here; the malformed-claim
matrix, lock, marker and generated-helper lanes are the scope of this harness
correction.

The final push therefore used the unique branch
`qa/fallback-interlock-c035f64-20261210T1840` for run 48618598071.

## Pin revision 2026-12-11 (candidate `34074c7`, QA ref `...8b978b8...T0605`)

Run 48618598071 proved the snapshot and its source suite but failed every valid
claim with exit 7 and could not resolve `Get-FileHash` in the PowerShell 5.1
grandchildren. Two product-side fixes were supplied for the next pin and are the
only deviation from snapshot `8b978b8`:

- `packaging/clipper.nsi`: `ClaimLine` strips one trailing LF and then one CR
  (CRLF or lone LF) before any field comparison, so the eight field values are
  compared bare. Only the terminator is removed; field whitespace is preserved
  and `$3` (the normalised install root) is untouched.
- `tests/test_installer_interlock_contract.py`: adds the reader/producer CRLF
  contract tests that pin the macro above.

No other snapshot blob changed, no file was added or removed, and the QA commit
is exactly one harness-only child of the candidate. The PowerShell 5.1 child
environment and the `helper-hold.flag`-under-lock correction are the harness
revision already recorded above; they are unchanged here except for the branch
literal and this provenance note.

### Preflight correction after run 48624310199

Run 48624310199 (same candidate, QA head `9e2466e`) was green on `pin`,
`source contract and harness self-checks` (16 source-interlock, 10 harness
contract) and `source-suite` (targeted **632 passed / 1 skipped**, full **1190
passed / 8 skipped**). The fixture job failed before compiling anything, at the
hard PowerShell 5.1 preflight:

```text
builtin-only: preflight exit 1; stderr="Get-Command : The term 'Get-FileHash'
is not recognized as the name of a cmdlet, function, script file, or operable
program. ..." (identical for windows-powershell and clean)
```

The non-gating diagnostic proved the environment itself was correct after the
earlier correction: 5.1.26100.33822 / Desktop, `$PSHOME` beside
`System32\WindowsPowerShell\v1.0\powershell.exe`, and the inherited path
resolving to that directory. The remaining harness defect was the probe's
`Get-Command Get-FileHash -CommandType Cmdlet`: Windows PowerShell 5.1 exposes
`Get-FileHash` from `Microsoft.PowerShell.Utility` as a **function**
(`CommandType=Function`; PowerShell 7 exposes it as a cmdlet). The filter
therefore hid it in every variant, including the clean environment.

The harness-only correction is: resolve the command untyped, validate that the
reported type is exactly `Function` or `Cmdlet`, keep the Utility module name,
manifest, version and SHA-256 identity checks, and record `command_type` in
`powershell-launcher.json`. No product file changed. This revision keeps the
same candidate `34074c7` and remains one harness-only child.

### Results after run 48625812582 (QA head `d9fc854`)

The preflight correction worked and the matrix executed for the first time:

| Lane | Result |
| --- | --- |
| `pin` | success |
| `source contract and harness self-checks` | success |
| `source-suite` | targeted **632 passed / 1 skipped**, full **1190 passed / 8 skipped** |
| `fixture` | **57 passed / 0 failed** — all valid claims honoured (UTF-16LE, ASCII, Unicode install root, trailing-separator normalisation), lock interop both ways, interruptions, exit 8 keep, repair and legacy |
| `product-helper` | **4 passed / 1 failed** |

The single generated-helper failure is `test_generated_helper_writes_utf16_claim_and_installs`:
the helper returned 96 with `{"outcome": "installer-uncertain", "detail": "Setup
finished but its update record remains; Clipper stays paused"}`, while the same
happy path in `test_generated_helper_archives_terminal_rolled_back_journal`
returned 0. Both use the same candidate Setup; only the latter has a quarantine
directory from the helper's pre-launch journal archive. That difference is
suspicious but not yet attributed, so this revision adds a **read-only**
`product-helper-<digest>-state.json` recording `marker_exists`, `claim_exists`,
`quarantine[]`, payload and registry after every run. It changes no helper
behaviour and no product code; the next run must state whether the original
marker was recreated after Setup quarantined it (helper PID-update race) or
Setup never moved it.

No product path, release build, signing, key, config or live UI is involved.

## Revision 2026-12-11 (candidate `6392a70`, QA ref `...6392a70...T0636`)

Product fix accepted from the run 48628373834 finding: the generated helper
called `Set-SetupMarkerPid` **after** `Start-Process`, after the transaction lock
had been released. A very fast successful Setup could quarantine the marker
between that read and write, and the helper then recreated it, so the helper
reported `exit 96` with both original records already quarantined (reproduced
2/3 executed runs).

- `src/clipper/update.py` no longer emits `Set-SetupMarkerPid`, its unused
  `setup_pid` field, or any post-handoff marker write. The marker is written
  once, `CreateNew`, under the lock; Setup is the sole writer from the handoff.
  Conservative pre-write cleanup (exits 2/3/4/6/7 under the lock, ownership
  checked), encodings and the exit map are unchanged.
- `tests/test_update.py` pins the invariant: no marker write after
  `Start-Process`, no PID rewrite, exactly one pre-handoff `CreateNew` marker
  write.
- Harness fixes: `helper_spec.ps1` and `harness.write_marker` drop `setup_pid`
  to match; `CONTRACT.md` states Setup is sole writer after handoff; the exact
  QA ref is re-pinned; a parametrised product-helper test repeats the fast
  successful Setup/records-disappeared path three times and records per-run
  evidence.
- Scope is still static/hosted only: no release build, signing, key, config,
  app/UI, live installer or activation. The signed packaged two-hop proof
  remains the open gap.
