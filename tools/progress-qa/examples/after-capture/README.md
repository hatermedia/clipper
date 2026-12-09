# After-capture example

The acceptance job uploads `clipper-progress-acceptance` from
`%RUNNER_TEMP%\clipper-progress-qa`. A green run looks like this:

```
evidence.json
summary.txt
probe.png
screenshots/
  attended-blocked/w131342.png
  attended-success/w263910.png
  helper-blocked/w394118.png
helper-semantics.json
helper-launch.json
helper-launch.out.txt
helper-launch.err.txt
```

`summary.txt` (excerpt; exact hashes and window handles vary):

```
harness: clipper-0911-progress-qa
runner: GitHub Actions 42 env=github-hosted user=runneradmin session=1 image=win22
candidate: ClipperSetup-0.9.11.exe sha256=<64 hex> version=0.9.11 authenticode=NotSigned (informational)
signed sums: candidate=True old=True
desktop: private ClipperQA-1a2b3c4d (probe window_seen=True non_blank=True)
behavior: pass
visual: verified (progress_visible_capture=True dialog_visible_capture=True)
[PASS] gate_github_actions :: GITHUB_ACTIONS=true
[PASS] gate_runner_hosted :: RUNNER_ENVIRONMENT=github-hosted
[PASS] gate_ref :: GITHUB_REF=refs/heads/qa/0.9.11-progress-acceptance, expected=refs/heads/qa/0.9.11-progress-acceptance
[PASS] gate_candidate_ancestry :: candidate_is_ancestor=True
[PASS] gate_draft_identity :: release_id=<id>, draft=True
[PASS] gate_no_checkout :: workspace=D:\a\...\.git=False
[PASS] gate_out_containment :: out=D:\a\_temp\clipper-progress-qa, RUNNER_TEMP=D:\a\_temp
[PASS] sums_candidate_signature_valid :: key=<pinned>
[PASS] S1_exit_code_4 :: exit=4
[PASS] S1_attended_window_observed :: visible_windows=2; all_windows=2
[PASS] S1_dialog_observed :: visible_dialogs=1
[PASS] S1_dialog_names_exact_folder :: dialog text: ... ClipperLauncher ...
[PASS] S1_dialog_screenshot :: saved=True; non_blank=True; path=...\attended-blocked\w131342.png
[PASS] S2_no_setup_window :: visible_windows=0; all_windows=0; authoritative=True
[PASS] S3_progress_window_observed :: visible_progress_windows=1; progress_bar_child=True
[PASS] S3_progress_screenshot :: captured=True; path=...\attended-success\w263910.png
[PASS] S3_no_extra_click :: dismissed=0; timed_out=False
[PASS] S3_launcher_recreated :: entries=ClipperLauncher.build.json,ClipperLauncher.exe,launcher.json
[PASS] visual_evidence_complete :: progress_visible_capture=True; dialog_visible_capture=True
```

`evidence.json` keeps, per observed window: `pid`, `class` (for example `#32770`),
`title`, `visible`, child control `texts`, `child_classes` (the progress page
includes `msctls_progress32`), a UI Automation tree, the screenshot path and
`non_blank`, and `observed_ms`. Dialog dismissal happened only after that capture.

A red visual run is explicit rather than silent, for example:

```
[FAIL] S1_dialog_observed :: visible_dialogs=0
[FAIL] visual_evidence_complete :: progress_visible_capture=True; dialog_visible_capture=False
visual: unverified
```

That run exits non-zero. The fetch job's provenance and gate assertions remain in
the same artifact so the failure is attributable (session/render constraint,
gate refusal, signature failure, or product behavior).
