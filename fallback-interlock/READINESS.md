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
| Candidate pin | **not final** â€” the lane is written against the current working-tree `.nsi`/`update.py`/`update_manifest.py`; the manager must pin the SHA before the first push. |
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
  `qa/fallback-interlock-c035f64-20261210T1840` is accepted; the pin step rejects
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
and executes but exposed two further QA-harness defects, not product findings:

- most claim-mode cases invoked Setup without `/CLIPPERCLAIM`, so they took the
  manual route and installed instead of refusing; the claim matrix now passes
  the switch explicitly. Manual-route tests are unchanged;
- the fixture job runs under `pwsh`, whose `PSModulePath` leaked into the
  `powershell.exe` children, so `Get-FileHash` was not discoverable. Both the
  spec helper and the generated product helper depend on it. The two test steps
  now pin the Windows PowerShell module path, and a diagnostic step records the
  child version/cmdlet/path.

The final push therefore uses the unique branch
`qa/fallback-interlock-c035f64-20261210T1840`.

No product path, release build, signing, key, config or live UI is involved.
