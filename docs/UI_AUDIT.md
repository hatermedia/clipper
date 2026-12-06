# Clipper desktop UI audit

Status: **after evidence recorded. UI gates pass on measured evidence; the
performance gate is not passed.** This file records what the audited baseline
did, what the overhaul does, and exactly what the captured evidence proves. The
verdict in section 11 is limited to that evidence, and nothing in this file
awards a release.

Final source freeze: `src/clipper/desktop.py`
`e42b6603e6abee19c4fd1816527b6404517c9d7832afc310234f5efb4b36521a` (307,898
bytes) and `src/clipper/desktop_theme.py`
`992feefe49ff267d340366450c18e00c1441948b5067946e4bc677f76ea58515` (36,457
bytes). The harness is `scripts/clipper_ui_audit.py` `5f6cfc53…` with helper
`scripts/qt_ui_probe.py` `61176eda…`, unchanged across the matched pair.

Four evidence states are distinct and must not be conflated:

- **baseline (native)**: the original `before` run, captured on the primary
  display at DPR 1.25, before the display policy existed.
- **baseline (paired, offscreen)**: `before-calibrated`, rerun under the frozen
  harness from the archived commit `762a178`, so a like-for-like comparison
  exists.
- **after (matched pair)**: `after-corrected`, the same frozen harness and
  fixtures against source `0be7660b…`.
- **after (native, final source)**: `visible-corrected-1280` and
  `-1120`, run against the exact final `e42b6603…` freeze on Windows display 3.

The matched pair and the native route therefore differ by one localized source
delta: the final rail fix, which removes one redundant model-size line and moves
the size detail onto the existing Download control. It does not touch the table,
preview, splitter, export, dialog or focus paths.

Scope: the native Windows desktop app (`src/clipper/desktop.py`). CLI, web UI,
installer and updater implementation are out of scope and keep their current
contracts. `DESIGN.md` is the target, `PRODUCT.md` is the product authority, and
code plus recorded evidence win over both when they disagree.

## 1. Evidence roots

Artifacts are external to the repo. All paths below are relative to the stated
root.

| Run | Root under the base | Manifest |
| --- | --- | --- |
| before (native, primary DPR 1.25, history) | `before` | `manifest.json`, `README.md` |
| before-calibrated (paired baseline, 179 PNG) | `harness-final\before-calibrated` | `manifest.json`, `README.md` |
| after-corrected (paired after, 179 PNG) | `harness-final\after-corrected` | `manifest.json`, `README.md` |
| visible after, 1280x840 native | `harness-final\visible-corrected-1280` | `manifest.json`, `README.md` |
| visible after, 1120x720 native | `harness-final\visible-corrected-1120` | `manifest.json`, `README.md` |
| corrected layout metrics, 3 sizes | `workspace-final` | `manifest.json`, `FINAL_REPORT.md` |
| corrected focus/count/preview captures | `workspace-corrected` | `manifest.json`, `CORRECTION_REPORT.md` |
| rail/library regressions, final source | `workspace-guard-final` | `GUARD_REPORT.md`, 6 PNG |
| edge acceptance (before/after, 216 PNG) | `edge-acceptance` | `VERDICT.md`, `COMPARISON.md` |
| performance | `performance` | `baseline.json`, `after.json`, `after_rerun_quiet.json` |
| export A/B replay | `performance` | `export_investigation.json`, `ab_*.json` |
| paired comparator files | `harness-final` | `COMPARE-CORRECTED.md`, `PAIRS-CORRECTED.md`, `REPORT.md` |
| before (paired offscreen, superseded) | `before-offscreen` | `PAIRED-METHOD.md` |

Base root: `C:\Users\ADMIN\AppData\Local\Temp\opencode\clipper-ui-overhaul`. The
earlier `before-offscreen`, `workspace`, `dialogs-after` and `monitor3` runs are
superseded by the calibrated pair and the corrected runs; they are kept only as
history and none of them is acceptance evidence now.

Representative after PNG paths use `**base**\` plus the relative path below,
for example
`C:\Users\ADMIN\AppData\Local\Temp\opencode\clipper-ui-overhaul\harness-final\after-corrected\1280x840-offscreen\main_highlights\08_window.png`.

Representative after PNG paths, relative to the base root above:

| State | Relative path |
| --- | --- |
| Populated highlights, 1.0 | `after-corrected\1280x840-offscreen\main_highlights\08_window.png` |
| Populated highlights, compact | `after-corrected\1120x720-offscreen\main_highlights\08_window.png` |
| Populated highlights, simulated 1.25 | `after-corrected\1280x840-sim-dpr125\main_highlights\08_window.png` |
| Populated highlights, simulated 1.5 | `after-corrected\1280x840-sim-dpr150\main_highlights\02_window.png` |
| Native 1280 widget / HWND | `visible-corrected-1280\1280x840\main_highlights\03_window.png`, `04_window_native.png` |
| Native 1120 widget / HWND | `visible-corrected-1120\1120x720\main_highlights\03_window.png`, `04_window_native.png` |
| Compact disclosure expanded | `workspace-final\_compact_expanded_1120x720.png` |
| Ready-model Detect focus (1280 / 1120) | `workspace-corrected\_1280x840_footer_detect_focus.png`, `_1120x720_footer_detect_focus.png` |
| Focused unselected row (1280 / 1120) | `workspace-corrected\_1280x840_row_focused_unselected.png`, `_1120x720_row_focused_unselected.png` |
| Progress label, 50 percent | `workspace-corrected\_1280x840_progress_50.png` |
| Model suffix fitting | `workspace-corrected\_1280x840_model_size.png` |
| Preview error ink | `workspace-corrected\_1120x720_preview_error.png` |
| Library list focus | `workspace-corrected\_library_list_focus.png` |
| Rail, first run / populated (final source) | `workspace-guard-final\_firstrun_1280x840_inspector.png`, `_populated_1280x840_inspector.png` |
| Rail compact (final source) | `workspace-guard-final\_firstrun_1120x720_inspector.png`, `_populated_1120x720_inspector.png` |
| Library focus vs selected | `workspace-guard-final\_library_focused_selected.png`, `_library_selected_focus_elsewhere.png` |
| 200-row list top | `edge-acceptance\after\1280x840-dpr1\rows_200\07_top.png` |
| 200-row list compact | `edge-acceptance\after\1120x720-dpr1\rows_200\07_top.png` |
| Focused unselected row (edge) | `edge-acceptance\after\1280x840-dpr1\focus_list\27_row_focused_unselected.png` |
| Cancelled part way | `edge-acceptance\after\1120x720-dpr1\cancel_partial\15_after_cancel.png` |

## 2. Baseline conditions

- Repo at `762a178bdecddf5e8539bc15c066e44cba942574`; `src/clipper/desktop.py`
  sha256 `251bd2ad…` (262,510 bytes) and untouched at HEAD (`manifest.json`
  `git.desktop_clean_at_head: true`).
- Platform: native Windows Qt windows QPA, PySide6 6.12.0, Python 3.13.7,
  Windows 11 26200. Host: RTX 3080, 32 GB, Ryzen 5 3600.
- Display: the baseline measured the **primary** display, reported as
  `Odyssey G61SD`, logical `2048x1152`, available `2048x1104`, with **OS DPI
  120, device pixel ratio 1.25**. Every real capture in the baseline is
  therefore at **DPR 1.25**, and it is a primary-display capture. The user's
  setup has three monitors; the baseline is not evidence about the other two
  (see section 6).
- `1280x840-sim-dpr100` and `1280x840-sim-dpr150` are **process-local
  `QT_SCALE_FACTOR` runs** (0.8 and 1.2 on that 1.25 host). `QT_SCALE_FACTOR`
  multiplies the platform DPR rather than replacing it, so on the primary
  display they resolved to 1.0 and 1.5. They simulate scale for layout
  comparison only. The OS setting was never changed and they are not evidence
  of a real 150 percent monitor.
- A DPR label in this file always describes achievement, not intent. The
  native baseline is genuine DPR 1.25 primary. The permitted visible target,
  Windows display 3, runs at DPR 1.0, so a real display-3 capture is 100 percent
  by definition and is **not** a second 1.25 sample. An offscreen run that asks
  for 1.25 or 1.5 through `QT_SCALE_FACTOR` is process-only and synthetic (see
  sections 6 and 9); it never becomes host-scale evidence. A 125 percent host
  render is a recorded accepted limit here, because it exists only on the
  non-permitted primary.
- Window sizes exercised: `1280x840` (design target) and `1120x720` (stated
  minimum). Four runs, 82 case entries, 144 screenshots, 0 missing files,
  4 recorded gaps, 0 case errors.
- The matched pair (`before-calibrated`, `after-corrected`) adds a calibrated
  matrix: both sizes at actual DPR 1.0 and simulated DPR 1.25, plus a
  representative 1.5 at 1280x840. Five runs, 137 case entries, 179 PNG per
  side, 0 errors, 0 missing files, 0 size mismatches, 23 recorded gaps per side
  (15 declared-order focus, 4 offscreen native picker, 4 native video surface).
  The simulated runs are process-only (section 6); only the 1.0 runs are the
  real gate, and the native display-3 route is real 1.0 only.

## 3. Baseline measurements (logical DIP)

These are the audited baseline values (commit `762a178`), not the working tree.
They define the defects the overhaul had to fix and give the after pair a
reference; they are not a claim about the overhaul.

### 1280x840, populated highlights

| Element | x, y, w, h | Note |
| --- | --- | --- |
| window | 0, 0, 1280, 840 | frame 24,24,1280,840 |
| left panel | 18, 68, 510, 756 | rail pinned at 510 |
| right panel | 532, 68, 730, 756 | splitter `[510, 730]` |
| table | 549, 127, 696, 114 | header 37 |
| table viewport | 550, 165, 684, **75** | row height **30** |
| preview panel | 550, 281, 694, 249 | 9 DIP above the 240 minimum |
| detail tabs | 549, 251, 696, 280 | at max height |
| export group | 549, 541, 696, 220 | fixed block |
| footer | 19, 696, 508, 127 | |
| window minimum | 1040, 720 | inside the 1040 to 1120 compact band |

Evidence: `1280x840/main_highlights/09_window.png`,
`1280x840/main_highlights/10_window_native.png`.

### 1120x720, populated highlights

| Element | x, y, w, h | Note |
| --- | --- | --- |
| left panel | 18, 68, 510, 636 | rail still 510 of 1120 |
| right panel | 532, 68, 570, 636 | splitter `[510, 570]` |
| table | 549, 127, 536, 66 | |
| table viewport | 550, 165, 524, **19** | row height **30**, h-scroll on |
| preview panel | 550, 233, 534, 180 | 60 DIP under the 240 minimum |
| detail tabs | 549, 203, 536, 210 | at min height |
| export group | 549, 423, 536, 218 | |
| evidence widget | 550, 233, **570**, 480 | 18 DIP wider than its 570 wide panel |

Evidence: `1120x720/main_highlights/09_window.png`,
`1120x720/main_evidence/11_window.png`, `1120x720/main_first_run/01_window.png`.

### Row arithmetic, from the exact values

Both results are computed from the recorded viewport height and the recorded
30 DIP row height, not from a visual guess. The manifest's
`table_rows_visible` counter counts any row that is even partly painted, so it
reports one more than the number of full rows.

- 1120x720: viewport **19** DIP with **30** DIP rows is `19 / 30 = 0.63`, so
  there are **zero full rows and one partial row**. The manifest counter reports
  `1`, which is that partial row.
- 1280x840: viewport **75** DIP with **30** DIP rows is `75 / 30 = 2.5`, so
  there are **two full rows plus a partial third**. The manifest counter reports
  `3`, which includes the partial row.

### Empty state, 1280x840

The preview panel is 186 DIP tall and the transport row (Play, -5s, seek, +5s,
time, Open) is clipped at its lower edge inside that panel, so Play and -5s are
only partially drawn. At 1120x720 the same panel is 180 DIP with the tab strip
at its 210 DIP minimum, while the export group begins at y=423. Evidence:
`1280x840/main_first_run/01_window.png`,
`1120x720/main_first_run/01_window.png`.

### Splitters in the baseline

The baseline has exactly **one horizontal splitter** (`QSplitter(Qt.Horizontal)`,
`desktop.py:2746` at the audited commit) between the rail and the results column,
and the preview and evidence live in a `QTabWidget` (`desktop.py:3303` at that
commit), not in a second splitter.
The target in `DESIGN.md` section 3 is one horizontal plus one internal vertical
splitter, so the preview becomes a resizable share rather than a fixed tab
height. That difference is a target, not a baseline defect by itself; the
baseline defect is that neither pane was allowed to give the list space.

## 4. Fixture coverage

32 cases per full run, grouped:

- Main window (17): `main_first_run`, `main_ai_setup`, `main_scanned_no_media`,
  `main_detection_advanced`, `main_highlights`, `main_evidence`,
  `main_preview_poster`, `main_preview_playing`, `main_preview_paused`,
  `main_preview_failure`, `main_export_ready`, `main_export_running`,
  `main_export_done`, `main_export_failed`, `main_update_progress`,
  `main_update_available`, `main_update_failure`.
- Dialogs (6): `dialog_message`, `dialog_confirm`, `dialog_long_error`,
  `dialog_input`, `dialog_native_file`, `ai_model_combo` (popup).
- Library (3): `library_empty`, `library_populated`, `library_confirm_delete`.
- Queue (5): `workflow_empty`, `workflow_populated`, `workflow_running`,
  `workflow_failed`, `workflow_paused`.
- Extra: `ai_install_progress`.

Scale runs: the original `before` produced `sim-dpr100` / `sim-dpr150`, while
the frozen calibrated pair produces `1280x840-sim-dpr125`,
`1120x720-sim-dpr125` and `1280x840-sim-dpr150`, each repeating a key subset.
On the 1.25 primary host the original factors were 0.8 and 1.2, so those runs
achieved real 1.0 and 1.5. Offscreen, `QT_SCALE_FACTOR` applies raw, so the
calibrated labels achieve the factor itself. That is why the offscreen pair is
compared only against itself and never against the original native scale labels.

Recorded gaps in the original baseline (4, both sizes): the native Windows
`QFileDialog` returns flat pixels from both `QWidget.grab` and `PrintWindow`, so
only its entry point, title, initial directory and HWND rectangle are evidenced
(166x85 HWND at 1120x720); and the `QVideoWidget` surface is absent from widget
grabs, so playback is proven by `main_preview_playing/17_decoded_frame.png`
instead. The calibrated pair records 23 gaps per side: 15 declared-order focus
mismatches, 4 native-picker fallbacks and 4 missing native video surfaces.

Representative baseline images, relative to the `before` root:

| State | Relative path | Kind |
| --- | --- | --- |
| Empty / first run | `1280x840/main_first_run/01_window.png` | qt_widget_grab + print_window |
| Populated highlights | `1280x840/main_highlights/09_window.png` | qt_widget_grab |
| Evidence tab | `1280x840/main_evidence/11_window.png` | qt_widget_grab |
| Preview playing | `1280x840/main_preview_playing/16_window_native.png` | print_window |
| Export in progress | `1280x840/main_export_running/22_window.png` | qt_widget_grab |
| Long error dialog | `1280x840/dialog_long_error/41_long_error_modal.png` | qt_widget_grab |
| Queue populated | `1280x840/workflow_populated/53_workflow.png` | qt_widget_grab |
| Compact 1120x720 | `1120x720/main_highlights/09_window.png` | qt_widget_grab |

## 5. Commands

Commands actually used for the recorded evidence. Every one ran from
`C:\Users\ADMIN\clipper` with the repo venv.

Matched offscreen pair (baseline from the archived commit, after from the live
tree). This is the like-for-like comparison:

```powershell
# baseline, archived 762a178 source
.\.venv\Scripts\python.exe scripts\clipper_ui_audit.py --offscreen `
  --sizes 1280x840,1120x720 --extra-scales `
  --output ...\harness-final\before-calibrated --label before-calibrated `
  --source-root ...\harness-final\frozen-source\src --source-commit 762a178
# after, live source
.\.venv\Scripts\python.exe scripts\clipper_ui_audit.py --offscreen `
  --sizes 1280x840,1120x720 --extra-scales `
  --output ...\harness-final\after-corrected --label after-corrected
```

Native after route on display 3, two non-modal cases per size, guarded and with
no focus steal (the manifest records 10/10 foreground samples not ours):

```powershell
.\.venv\Scripts\python.exe scripts\clipper_ui_audit.py --monitor 3 `
  --output ...\harness-final\visible-corrected-1280 --label visible-corrected-1280 `
  --sizes 1280x840 --cases main_first_run,main_highlights
.\.venv\Scripts\python.exe scripts\clipper_ui_audit.py --monitor 3 `
  --output ...\harness-final\visible-corrected-1120 --label visible-corrected-1120 `
  --sizes 1120x720 --cases main_first_run,main_highlights
```

Layout metrics across all three sizes, and the corrected functional captures:

```powershell
.\.venv\Scripts\python.exe scripts\clipper_ui_audit.py `
  --output ...\workspace-final --label final `
  --sizes 1280x840,1120x720,1040x720 --no-native `
  --cases main_first_run,main_scanned_no_media,main_highlights,main_evidence,main_preview_poster,main_preview_paused,main_export_ready,main_export_running,main_export_done,main_export_failed
.\.venv\Scripts\python.exe scripts\clipper_ui_audit.py `
  --output ...\workspace-corrected --label corrected --sizes 1280x840,1120x720 --no-native
```

Performance, offscreen-only (the native phases are skipped, never passed):

```powershell
cd C:\Users\ADMIN\AppData\Local\Temp\opencode\clipper-ui-overhaul\performance
$env:PYTHONDONTWRITEBYTECODE = "1"
C:\Users\ADMIN\clipper\.venv\Scripts\python.exe bench_runner.py --offscreen-only --samples 5 --out after.json
C:\Users\ADMIN\clipper\.venv\Scripts\python.exe compare.py after.json
```

`compare.py` exit codes: `0` only when every gate is measured and passing,
`3` when nothing regressed but a phase was skipped, `1` on a measured
regression, output drift, lost decode or failed test. A skipped phase is never a
pass.

Historical `before` native run on the primary display is kept here only as
provenance. It must not be re-run, because the primary is now a refused capture
surface:

```powershell
.\.venv\Scripts\python.exe scripts\clipper_ui_audit.py --output ...\before --label before --sizes 1280x840,1120x720 --extra-scales
```

The paired `before-offscreen` run (older runner `cff22d46…`) is superseded by
`before-calibrated`; it is not re-run, and it is not the basis of the verdict.

## 6. Display policy and isolation

**Recorded baseline, earlier.** The `before` evidence was captured in plain
visible mode on the primary display, with no monitor guard. Its manifest has no
`run_mode` or `monitor_mapping` block and names the primary `Odyssey G61SD`.
That is what the baseline is, and it is not the policy for future captures.

**Current policy.** Any visible capture targets **Windows display 3 only**, and
must not take focus from a running app or game. Display 3 as resolved in the
recorded runs (`visible-corrected-*`, `monitor3\mapping-final.json`):
`\\.\DISPLAY3`, Win32 handle `65645` (an earlier mapping recorded `65661`; the
handle is read live, so cite the device name, not the number), rect
`-1920,81,1920,1080`, Win32 `win_dpi` 96, `win_scale` 1.0, Qt screen index 2,
Qt name `HP E23 G4 (2)`, Qt DPR 1.0, non-primary. The native window frame was
`-1880,121,1280,840` at 1280x840 and `-1880,121,1120,720` at 1120x720, HWND DPI
96. It runs at **DPR 1.0**, so every real capture there is 100 percent.

What each surface proves, and what the runs actually achieved:

| Surface | Achieved | Evidence |
| --- | --- | --- |
| Primary `Odyssey G61SD` (original `before`) | real 1.25 | native, historical only, now a refused surface |
| Display 3 `HP E23 G4 (2)` | real 1.0 | `visible-corrected-1280/1120`, `scale_matrix` measured 1.0, `synthetic_scale: false` |
| Offscreen base runs | 1.0 | `before-calibrated`, `after-corrected`, real Qt layout only |
| Offscreen `sim-dpr125`, `sim-dpr150` | 1.25, 1.5 requested | process-only `QT_SCALE_FACTOR`, `synthetic_scale: true` |

There is **no real 125 or 150 percent capture**, and this file does not claim
one. `DESIGN.md` section 11 asks for a 125 percent host-scale render; the only
real 125 percent surface is the refused primary. The correct record is an
accepted limit, satisfied instead by the matched offscreen 1.25 simulation for
layout comparison. The native route stays 100 percent.

- `--monitor 3` resolves `\\.\DISPLAY3` through Win32, requires exactly one
  matching monitor, and **refuses the primary** (`resolve_monitor_mapping`).
  On failure it fails closed rather than showing a window elsewhere.
- Every shown window is asserted onto the mapped monitor handle, and the run
  hides and fails closed on a mismatch (`_assert_on_target`).
- Windows use `WA_ShowWithoutActivating` and `WindowDoesNotAcceptFocus`
  (`_prepare_no_activate`), the foreground window is sampled before and after
  every stage, and the run aborts if the audit becomes foreground
  (`_guard_foreground`). Both native runs recorded 10/10 samples `is_ours:
  false`, `monitor_failed: false`, empty `foreground_violation`.
- Cases that open a modal loop, a native shell picker or an active combo popup
  are **skipped in monitor mode** and covered offscreen (`UNSAFE_MONITOR_CASES`).
- `--monitor` and `--offscreen` are mutually exclusive.
- Hidden preflight ran before any show (`hidden-preflight-final.json`,
  `hidden-preflight-e2b.json`): `ok: true`, `visible: false`, target resolved,
  foreground unchanged, empty console.

**Focus policy, preserved.** A visible run must not take focus. The guard
enforces it and a foreground change fails the run closed. Do not weaken it.

These names are stable across edits to the harness; line numbers are not.

**Capture status.** The guarded display-3 captures were performed: two cases
(`main_first_run`, `main_highlights`) at each size, on the exact final source
`e42b6603…`. They are a route check and a native render of those cases, not a
full 137-case native sweep; the exhaustive state matrix stays offscreen.

**Isolation.** The audit never touches real user state. Every child gets
`APPDATA`, `LOCALAPPDATA`, `TEMP` and `TMP` redirected under the run directory
plus `CLIPPER_DATA_DIR`, `CLIPPER_LIBRARY_DIR` and `CLIPPER_WORKFLOW_PATH`
sentinels, and `MainWindow(diagnostic=True)` supplies a throwaway INI settings
file, in-memory library and `auto_save=False` queue, with no update check,
pending-install resume, game poller or queue poller.

Mocked, never triggered: network and update check/download/verify/installer
launch, `ollama_status` (offline fixture, no socket), `ollama_executable`,
`nvidia_memory_mb`, `runtime_ready` and `model_ready` (AI reported absent),
`launch_ollama_server`, `stop_ollama_server`, `stop_runtime`. Model install and
Ollama pull are not exercised. Audio output is muted in every fixture player.

Real: Qt widgets, layout, QSS theme, bundled fonts and PNG assets, real
`QFileDialog.getExistingDirectory` entry point (pixels not capturable), real
FFmpeg generated `testsrc2` plus sine media in `before/_fixtures/media`, real
`ExportWorker` stream copy for the export cases, real `QMediaPlayer` playback
for the preview cases, and real `PrintWindow` HWND captures on this host.

Declared fixture artifact, not a product defect: `main_highlights` pairs
`Local AI director: not ready` with a populated clip list because rows are
injected through `_on_analyzed`. A real session cannot reach that state.

## 7. Concrete issues in the baseline

Severity is about the shipped app, independent of aesthetics. Values are
measured from the manifest above, with the row arithmetic in section 3.

| # | Sev | Issue | Value / evidence |
| --- | --- | --- | --- |
| 1 | S1 | Compact table shows **zero full rows**: a scanned result cannot be read or kept at the stated minimum size. | viewport 19 DIP, row 30, `19 / 30 = 0.63`, one partial row, h-scroll on (`1120x720/main_highlights/09_window.png`) |
| 2 | S1 | The rail never responds to width: 510 DIP fixed at both 1280 and 1120, so the results side absorbs the whole loss (730 to 570). The revised target is a flexible 340 to 460 inspector, preferred 370 to 400, with results priority. | `splitter_sizes [510,730]` vs `[510,570]`; rail min 510 at `desktop.py:2753` |
| 3 | S1 | Preview misses the target at both sizes, and the compact case fails `DESIGN.md` section 3, which requires a 240 DIP preview **and** at least four visible rows at 720 DIP of height. | 249 / 186 / 180 against 240; 66 DIP table at 1120; `1280x840/main_first_run/01_window.png`; min height 180 at `desktop.py:960` |
| 4 | S2 | The 1040 to 1120 compact band is unvalidated and already broken at 1120: the results column is 570 DIP wide against the about 600 DIP floor, with zero full table rows. | `1120x720/main_highlights/09_window.png`; `DESIGN.md` section 3 results table and section 8 |
| 5 | S2 | Evidence pane overflows its panel at the compact size, so right-edge content is cut. | evidence 570 wide vs 570 panel starting at 532 (18 DIP past the edge), `1120x720/main_evidence/11_window.png` |
| 6 | S2 | Seven columns cannot fit: Video and Why elide on the first row and headers are squeezed, so the reason, the product's core review value, is truncated at 1120. | first row `audit_testsrc_12 s.mp4`, `Fast colour…`; column widths `desktop.py:3266-3273` |
| 7 | S2 | Even at the design target the table shows two full rows plus a partial third of six, while the fixed 220 DIP Export block and 280 DIP tab strip take the space the target gives to the list and preview. | viewport 75, row 30, `75 / 30 = 2.5`; `1280x840/main_highlights/09_window.png` |
| 8 | S2 | State is contradictory: AI is `not ready`, `Detect highlights` is disabled, yet 6 clips and `5 of 6 selected` are shown and both export buttons are live. Reads as a product bug even though the cause is the fixture path. | `1280x840/main_highlights/09_window.png`, `desktop.py:4864-4865` |
| 9 | S2 | A cancelled scan keeps the rows it appended (correct, preserved behavior) but the only status is `Cancelled.`: nothing says which files finished, and the selection label still shows `N of M selected` while both export buttons are disabled. The finding is the unclear partial status, not the retention. | `desktop.py:5367-5377`, `desktop.py:5529-5546` |
| 10 | S3 | Model name is elided in the closed combo (`Lite: LFM3-Omni-2B · d`), so the selected model is unreadable without opening the popup. | `1280x840/ai_model_combo/33_popup.png`, `34_window.png` |
| 11 | S3 | Failed rows still use pure red, 4.22:1 on `#1d1d1d`, under AA and under the doc's `#f07a7a`. | `desktop.py:5414`; `DESIGN.md` section 4 |
| 12 | S3 | Disabled primary ink is 3.01:1 (`#77838c` on `#2a3a48`), reading as broken rather than unavailable, which is exactly the visual state of `Detect highlights` in every capture. | `1280x840/main_first_run/01_window.png` |
| 13 | S3 | Timecode and score columns are proportional, not mono, while the mono font ships. Digits do not align between rows. | `desktop.py:1295-1307`, no QSS rule |
| 14 | S3 | Long error dialog is legible but its detail block is a flat wall of 12 identical FFmpeg lines with no grouping or per-line emphasis. | `1280x840/dialog_long_error/41_long_error_modal.png` |
| 15 | S3 | Queue rows use space padding for status alignment in a proportional font, so status columns wander. | `desktop.py:2292`; `1280x840/workflow_populated/53_workflow.png` |

These are additions to, not replacements for, the source-level findings
(dead Ollama install path, live counter never showing a total, keyboard and
accessible names missing, queue list scroll reset). Those remain open.

Every `desktop.py:NNNN` reference in this section is a **baseline-commit** line
number (commit `762a178`), which is what the audited render came from. The live
working tree has moved those lines, so resolve the reference against the
archived commit or by symbol name, never by the number in the live file.

## 8. Reference direction

Borrow patterns, not looks. No layout, icon, palette or artwork is copied.

- **DaVinci Resolve Cut page**: viewer-first, a flat row list where each row
  carries the metadata and the decision, one selected item driving one viewer.
  Not transferable: timeline, trim, multicam, source tape.
- **Shutter Encoder**: one dominant primary action per mode, per-job state in a
  queue beside that action, lossless as a first-class mode, file detail on
  demand.
- **Microsoft Windows guidance**: the 8 / 12 / 16 spacing scale, native caption
  buttons and close-red behaviour, theme roles, right-aligned controls inside a
  disclosure. Not transferable: Mica, acrylic, light theme.

Direction for the overhaul, in priority order:

1. **Results first.** Results get their minimum before the inspector takes the
   remainder, and the table gets the space that the baseline gave to a fixed
   export block and a tab strip. At 1120x720, with the export settings
   disclosure in its default compact state, the table must keep at least four
   visible rows while the preview keeps 240 DIP.
2. **One horizontal and one vertical splitter, no stacked mode.** The inspector
   is a flexible 340 to 460 DIP with a 370 to 400 preferred share, enforced as
   splitter minimum and maximum. Preview becomes a resizable share of a second,
   vertical splitter rather than a fixed tab height. There is no narrow or
   stacked layout at any supported size.
3. **Keep the about 600 DIP results floor and validate it**, at 1040 and at
   1120, with real labels and size hints. Treat 600 as a floor to prove, not as
   a pixel-exact assertion, and record the inspector width actually achieved.
4. **One accent per region**: `Detect highlights`, `Export selected`, and the
   dialog confirm. Everything else neutral.
5. **Truthful states.** Disabled controls carry the reason in the tooltip, busy
   states show progress in place with Cancel adjacent, and a cancelled scan
   states plainly that it stopped part way, which files completed, and that the
   rows stay. Do not delete partial rows; the current retention is correct.
6. **Ship the accessibility baseline.** Accessible names on icon-only controls,
   a tab chain in visual order, and a focus ring that is distinct from row
   selection. The compact export disclosure keeps this: its toggle is in the tab
   chain, has an accessible name, and toggles with Space or Enter.

## 9. After gate results

Measured against `after-corrected` (matched pair, real 1.0 and simulated scales)
plus `workspace-final`, `workspace-corrected`, `workspace-guard-final` and
`edge-acceptance`. Screenshots and manifests are in section 1. Every number is
taken from the artifact, not from the working tree.

Layout, real 1.0:

| Gate | Result | Evidence |
| --- | --- | --- |
| One horizontal and one vertical splitter, no stacked mode, results wider | PASS | inner splitter `418,125 827x452` at 1280 and `379,125 706x454` at 1120; rail 379 / 340 vs results 861 / 740 |
| Results floor about 600 DIP at 1120 and 1040; inspector 340 to 460 recorded | PASS | results 740 at 1120 and 660 at 1040 with rail pinned at 340; rail 379 at 1280 |
| Four full rows at 1120x720, disclosure collapsed, no h-scroll hiding Why | PASS | viewport `692x139`, `table_rows_fully_visible: 4`, `table_h_scroll: false` |
| Preview 240 DIP and four rows at the same time | PASS | preview `704x240` at 1120 and `825x240` at 1280, with four full rows in both |
| Compact-expanded tradeoff recorded, no four-row claim | PASS | `workspace-final\_compact_expanded_1120x720.png`; expanded 3 full rows and preview 158, `export_group` 178; FINAL_REPORT records it as the one tradeoff |
| No widget exceeds its parent; evidence pane fits | PASS | native 1120 and 1280 `findings: []`; `extends_past_parent` falls from 5 to 1 at 1120 and stays 1 at 1280, and the remaining one is the info-level `QScrollArea#InspectorScroll` in `main_detection_advanced`, not the evidence pane |
| Window after `_clamp_to_screen` at least 1040 logical | PASS | actual `1280x840`, `1120x720`, `1040x720`; `actual_matches_requested: true` |
| Density not gamed | PASS | row height 33 (baseline 30), header 32 (baseline 37), Keep column 48; both within the real density band |

Visual and interaction:

| Gate | Result | Evidence |
| --- | --- | --- |
| Empty, scanning, results, failed file, exporting, cancelled part way, dialog | PASS | 137 entries per side in the pair; `main_preview_failure`, `main_export_failed`, `dialog_long_error` present; cancel partial in `edge-acceptance` |
| Same states at 1.0 and simulated 1.25 / 1.5 | PASS as simulation | `scale_matrix` shows `synthetic_scale: true` for 1.25 and 1.5; real 1.0 gate plus native 1.0 route |
| Focus on `Detect highlights` and a table row, separately from selection | PASS | `workspace-corrected` ready-model Detect focus at both sizes, focused-unselected row at both sizes; edge `focus_list` |
| Long path, long reason, 200-row list, elision and scroll | PASS | `edge-acceptance` `long_paths`, `long_reason`, `rows_200`; 0.089 to 0.091 s populate |
| Contrast for changed pairs, WCAG 2.x | PASS | progress 1.12 to 6.49; preview error 6.63; model suffix 4.97 and 6.03; see section 10 |

Behaviour and regression:

| Gate | Result | Evidence |
| --- | --- | --- |
| `pytest -q` green | PASS | 599 passed, 6 skipped, returncode 0 (`performance\artifacts\after-pytest.log`) |
| `--smoke-test` green | PASS | returncode 0 |
| No determinism set gains a second value | PASS | lossless and H.264 each show one distinct byte total and one hash set across 5 samples; proxy and thumbnail bytes single-valued |
| No timed median regresses over 15 percent | FAIL on one metric | `export_lossless` 106.9 to 137.8 ms (+28.8 %). A/B replay in section 10 attributes it to date/environment drift, not the UI change; the gate is not waived |
| Persisted settings and library/queue schema unchanged | PASS | no settings key, schema, model ID or data format moved; disclosure is session-only presentation state |
| Reopening scan keeps notes, tags, keep/reject | PASS | edge before/after selection and keep behavior unchanged |
| Cancelled scan keeps rows with clear partial status | PASS | `Cancelled after 1 file and 6 clips. Partial results are kept in the list; export stays off until a scan finishes.` |

Capture policy gate:

| Gate | Result | Evidence |
| --- | --- | --- |
| Manifest records run mode | PASS | pair labelled `offscreen`; native runs labelled `monitor` |
| Visible run records `--monitor 3`, non-primary, no foreground steal | PASS | `\\.\DISPLAY3`, non-primary, 10/10 samples `is_ours: false`, empty violation, `monitor_failed: false` |
| Visible run is never described as 1.25 | PASS | `measured_device_pixel_ratio: 1.0`, `synthetic_scale: false`; no real 125 or 150 capture claimed |

Honest coverage limits that remain, kept as defects rather than passed gates:

- 15 of the harness cases record a declared-order focus mismatch: QTest routing
  succeeded, but the observed order differs from the exhaustive declared chain.
  The declared list was not hidden or edited.
- 4 cases record the native `QFileDialog` picker as unavailable offscreen (Qt
  fallback captured), and 4 record the native `QVideoWidget` surface absent from a
  Qt grab (the decoded `QVideoSink` frame is the playback proof).
- The native route covers two non-modal cases per size, not all 137. Keyboard
  focus order and OS-level key delivery stay Qt-internal only.

## 10. Measured after results

Layout, real 1.0, from `after-corrected` and confirmed on the final source by
`visible-corrected-*`:

| Metric | Baseline 1280 | After 1280 | Baseline 1120 | After 1120 |
| --- | --- | --- | --- | --- |
| Inspector / results | 510 / 730 | 379 / 861 | 510 / 570 | 340 / 740 |
| Table | 696x114 | 827x173 | 536x66 | 706x175 |
| Table viewport | 684x75 | 813x137 | 524x19 | 692x139 |
| Full rows of 6 | 2 | 4 | 0 | 4 |
| Preview | 694x249 | 825x240 | 534x180 | 704x240 |
| Export group | 220 | 178 open | 218 | 56 collapsed |
| Inner splitter | none | 827x452 | none | 706x454 |

At 1040x720 (`workspace-final`): rail 340, results 660, four full rows, preview
240, export 56 collapsed. Compact-expanded at 1120 and 1040: three full rows,
preview 158, export 178, every control unclipped.

Contrast moved by this work (WCAG 2.x, computed in `workspace-corrected`):
footer progress label 1.12 to 6.49:1 at 0, 50 and 100 percent; preview error
`#f07a7a` on `#171717` 6.63:1; drop zone resting edge 1.81 to 3.66:1; the other
changed pairs measure 7.09, 4.97 and 6.03:1. No changed pair sits under 4.5:1
text or 3:1 non-text, except the documented dense-row focus exception in
section 12.

Focus, proved with real QTest traversal (`workspace-corrected`):

- Detect enabled with a ready model at both sizes; Tab reaches `Detect
  highlights` in 16 tabs; the current row is retained with an empty selection;
  arrows move the row 1 to 3; Space toggles keep.
- Library list focus versus selection is proved on the same real widget
  (`workspace-guard-final\_library_focused_selected.png` and
  `_library_selected_focus_elsewhere.png`): the frame follows keyboard focus,
  not the selected row, and the selected row stays selected when focus leaves.

Edge acceptance (`edge-acceptance`, source `0be766…`; the later rail fix does
not touch these paths): 128 invariant checks pass on each side, 108 PNG per
side, and the DESIGN target set goes from 4 of 28 to 28 of 28 with no
regression. The 200-row populate moves 0.089 to 0.091 s at 1280x840, the
cancelled-scan status names the partial result (quoted in section 9), and scroll
interaction budgets stay in milliseconds: the budgets and interaction outcomes
are the stable claim, not the per-run seconds.

Performance, offscreen-only (`performance\after.json`, sha256
`e4cc75f9…b3e47`):

- `compare.py after.json` exits **1**. One measured gate regresses:
  `export_lossless` 106.9 to 137.8 ms (+28.8 %). Every other measured metric is
  inside threshold (startup -0.4 %, show-first-paint -14.1 %, proxy +3.7 %,
  thumbnail -3.3 %, H.264 -8.2 %), and the six native metrics are
  `UNVERIFIED`, never passed.
- Determinism holds: one hash set and one byte total for lossless
  (`5,497,334`, hashes `6f3bd8a2…` / `3ca80543…`) and for H.264 (`7,186,078`),
  and single-valued proxy and thumbnail bytes. Output did not drift.
- A same-host interleaved A/B (`export_investigation.json`,
  `ab_export_replay.json`, `ab_ab_run2.json`, `ab_ab_run3.json`) rebuilt both
  the archived `762a178` source and the final source on this machine: 10 of 10
  export-path modules are byte-identical after EOL normalization, both use the
  same FFmpeg binary and settings, and all 12 alternating pairs plus 2 warmups
  produce the same output hashes. Across three runs the final median is +0.30 %,
  +6.37 % (high noise) and +0.30 % versus archived; the cleanest run is 130.75 ms
  archived against 131.14 ms final, a 1.24 % median paired delta.
- Reading: archived and final both measure about 130 to 148 ms today against the
  frozen 106.9 ms baseline, so the historical +28.8 % tracks time and
  environment, not this redesign. No particular OS cause is asserted. This is
  **not** a replacement for the gate: the historical compare stays exit 1, is
  not waived or regraded, the 15 percent threshold is unchanged, and the native
  timing gate stays unmeasured.

## 11. Review and verdict

Independent visual review, confirmed by the manager through the OpenCode V2
session `ses_db4fe1abcffeEUcwHZVeKQax4i`, worker `command-code` /
`deepseek/deepseek-v4.1-flash` (default), 38 + 19 + 6 completed `image/png` read
items verified:

- Hierarchy, identity, composition, main focus, contrast and density, error and
  layout states: **pass**.
- No material aesthetic regression after the final rail fix.

Verdict, at the level the evidence supports:

- **UI overhaul: pass on measured UI evidence.** Layout, compact band, disclosure
  states, preview, table, focus, contrast, cancellation copy, deterministic
  output and the full test suite all hold as recorded above.
- **Performance gate: not passed.** One metric, `export_lossless`, is outside the
  historical threshold at exit 1. A/B evidence attributes it to machine drift and
  the redesign is not causal, but the gate is not cleared and is not waived.
- **No release claimed.** This file records verification only.

## 12. Pending limits and accepted limits

- Real 125 and 150 percent Windows captures do not exist. Display 3 is 100
  percent (DPR 1.0) by hardware; the 1.25 and 1.5 runs are process-only
  simulations. This is recorded as an accepted limit for `DESIGN.md` section 11
  item 2, satisfied for layout comparison by the matched simulation.
- Native `QFileDialog` pixels remain uncapturable; only entry point, title,
  initial directory and HWND rect are evidenced. The native `QVideoWidget`
  surface is absent from Qt grabs; playback is proven by a decoded frame.
- Hover, drag and drop, scrollbar dragging, OS-level key delivery, Windows high
  contrast, light theme and mixed-DPI spans are not covered.
- Exhaustive keyboard sequence: 15 declared-order focus mismatches stand as
  recorded gaps, distinct from the 4 native-picker and 4 video-compositor limits.
- Focus-ring spec exception, named on purpose: the dense table row uses a
  **1 px dotted** ring on the current item only. The primary-action and control
  ring stays the section 7 **2 px** accent ring. This is a local deviation, not a
  change to the rule.
- Library list focus versus selection is proved at container level; per-row
  Library focus is unverified and non-material, so it is not claimed.
- The disclosed export form is session-only. No persisted setting, schema,
  library/queue field, model ID or data format changed; a user's open or
  collapsed choice is not written to disk.

## 13. Overhaul scope note

The change set is `src/clipper/desktop.py` plus `src/clipper/desktop_theme.py`:
the results-first layout (inspector 340 to 460, a vertical table/preview
splitter), the compact export disclosure, theme tokens, dialogs and the
accessibility baseline. This audit records only what a captured run proves; it
does not restate code internals, and the code plus recorded evidence win over
`DESIGN.md` when they disagree.
