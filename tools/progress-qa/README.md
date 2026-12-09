# Clipper 0.9.11 progress acceptance (QA branch)

Isolated QA harness for the attended Setup progress window and the blocked
launcher-folder feedback. It is additive only: product code is byte-for-byte the
frozen candidate at `562ec69b71faf1b2470004a7b611169d122cef71`.

- Branch: `qa/0.9.11-progress-acceptance` (local, not pushed yet)
- Trigger: `on: push` to exactly that branch
- Workflow: `.github/workflows/progress-acceptance.yml`
- Harness: `tools/progress-qa/`
- No repository variables; every pin is an inline workflow constant
- No signing, no key access, no publish, no draft mutation, no product changes

## What must pass

Acceptance is only green when **both** behavior and observed visuals pass.

Runtime gate, before any local write, directory creation, or install:

1. `GITHUB_ACTIONS=true`, `RUNNER_ENVIRONMENT=github-hosted`.
2. Exact `hatermedia/clipper` repo and `refs/heads/qa/0.9.11-progress-acceptance`.
3. Fetch provenance from the Ubuntu job: same workflow run, pinned candidate
   commit `562ec69…` proven an ancestor of `GITHUB_SHA` (the QA head), snapshot
   of the private production draft (`draft=true`, unpublised, exact release id),
   asset names/IDs/SHA-256s, and no draft modification (same `updated_at`).
4. No credentials in the accept stage: no `GH_TOKEN` / `GITHUB_TOKEN`, no repo
   checkout (`.git`), no `.git-credentials`, no `gh hosts.yml`.
5. Output root strictly inside `RUNNER_TEMP`, no reparse points on the path,
   work/temp roots inside it. `TEMP`/`TMP` are then redirected there, so the
   product helper's `clipper-update-*` work copy stays contained too.
6. Pristine per-user profile: no install folder, no launcher folder, no
   `HKCU\Software\Clipper`.

Then, still read-only and before the install:

7. Exact pinned SHA-256 for the candidate **and** the 0.9.10 comparison installer.
8. Versioned `SHA256SUMS-<version>.txt` + `.sig` verified with the pinned
   production Ed25519 key (`6af383…`), which must also be present in the source
   `UPDATE_PUBLIC_KEYS` anchor; the sums must contain the exact installer digest.
9. Authenticode is recorded as informational only. Clipper releases are
   Ed25519-signed, not Authenticode-signed; a missing Authenticode signature is
   expected and never gates.

Scenarios:

- **S1** `/CLIPPERPROGRESS` with a blocked `ClipperLauncher` folder: exit 4, the
  dialog names the exact folder and the rename-as-backup retry, and the
  launcher/install/registry state is unchanged.
- **S2** `/S /CLIPPERPROGRESS` in the same blocked state: `/S` wins, exit 4, no
  visible Setup window.
- **S3** blocker renamed aside: progress window observed, exit 0 with no input
  sent (auto-close), launcher recreated with all three markers.
- **S4** silent upgrade: exit 0, no window.
- **S5** helper semantics from the QA source: candidate emits
  `/CLIPPERPROGRESS` + split exit; CLI stays `/S`; 0.9.10 stays `/S` with no split;
  exit-4/5 text and folder naming.
- **S6** helper end-to-end on an interactive desktop: real detached helper,
  trusted candidate, `update-result.json` = `installer-failed` /
  `installer failed: 4`, install untouched.

**Visual pass requires observed windows.** The progress window and the exit-4
dialog must be enumerated from the real Setup PID, visible, captured with a
non-blank `PrintWindow` PNG **before** dismissal, with text/accessibility
evidence. A missing visible window, missing dialog, or blank capture fails
`visual_evidence_complete` and the run exits non-zero. There is no “behavior
passed, visual skipped” green state.

## Pins

Pinned for the verified private draft release `475931718` (`v0.9.11`, target
`562ec69…`): candidate `857631400`, versioned sums `857631495`, signature
`857631547`, plus the published 0.9.10 comparison files. Values are inline in
the workflow; no repository variables are used. The accept job mirrors the
installer pins in its `EXPECTED_*` env block.

| Workflow constant | Meaning |
| --- | --- |
| `DRAFT_RELEASE_ID` | Private production draft release id (same draft the compact worker uses) |
| `DRAFT_TAG` | That draft's tag (`v0.9.11` expected) |
| `CANDIDATE_ASSET_ID` | Draft asset id for `ClipperSetup-0.9.11.exe` |
| `CANDIDATE_SHA256` | Exact candidate installer SHA-256 |
| `SUMS_ASSET_ID`, `SUMS_SHA256` | Draft `SHA256SUMS-0.9.11.txt` asset id and hash |
| `SUMS_SIG_ASSET_ID`, `SUMS_SIG_SHA256` | Draft `SHA256SUMS-0.9.11.txt.sig` asset id and hash |
| `OLD_SHA256` | Published 0.9.10 installer SHA-256 |
| `OLD_SUMS_SHA256` | Published `SHA256SUMS-0.9.10.txt` hash |
| `OLD_SUMS_SIG_SHA256` | Published `SHA256SUMS-0.9.10.txt.sig` hash |

The workflow fails immediately if any `REPLACE_*` value is left. No repository
variables are used; the same values must be mirrored in the accept job's
`EXPECTED_*` env block (`EXPECTED_CANDIDATE_SHA256`, `EXPECTED_OLD_SHA256`,
`EXPECTED_DRAFT_RELEASE_ID`).

## Rollout

1. Pins above are filled for the verified draft release.
2. Commit on `qa/0.9.11-progress-acceptance` (push only when the lead authorizes
   the exact QA route).
3. Push the exact branch. The workflow runs automatically; there is no manual
   dispatch path and no other trigger.
4. Inspect the `clipper-progress-acceptance` artifact. Green means behavior
   passed **and** `visual_status=verified`.

If an existing QA build wrapper already stages the candidate, replace only the
fetch job's download steps with that wrapper's outputs and emit the same
`provenance.json` shape (`examples/provenance.json`). The accept job and its gate
are unchanged.

## After-capture

Uploaded artifact (default 90-day retention):

```
clipper-progress-acceptance/
  evidence.json
  summary.txt
  screenshots/
    attended-blocked/w<hwnd>.png        <- exit-4 dialog before dismissal
    attended-success/w<hwnd>.png        <- Setup progress page during extraction
    silent-blocked/ (empty expected)
    helper-blocked/w<hwnd>.png          <- helper-driven dialog, interactive only
  helper-semantics.json
  helper-launch.json / .out.txt / .err.txt
```

`evidence.json` includes the gate checks and provenance, both signed-sums
reports, every window (class, title, child texts, child classes, UIA tree,
screenshot saved/non-blank, observed_ms), exit codes, dismissed methods, and the
per-assertion verdicts. See `examples/after-capture/README.md`.

## Anything that can prevent rendered evidence

- GitHub-hosted Windows sessions may not expose an interactive desktop. The
  harness probes it and falls back to a private desktop (`CreateDesktop` +
  `STARTUPINFO.lpDesktop`) so windows still exist and can be enumerated/captured
  headlessly. If GDI/PrintWindow still yields blank pixels, `visual_status` is
  `unverified` and the run fails the visual gate with that exact detail — it is
  not reported as a pass.
- S6 requires the interactive desktop because the detached helper hands off
  through ShellExecute; it is skipped with an advisory otherwise (S1–S4 still
  gate).
- The exit-5 late-launcher race (folder swapped to a junction during extraction)
  is not scripted; distinct exit code and text are covered by S5.
- Pre-0.9.11 clients always pass `/S`; that transition cannot show attended
  feedback without faking capability, so it is measured as `/S` in S5 instead.
