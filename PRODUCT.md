# Clipper product brief

Authority for what Clipper is, who it is for, and what the Windows desktop app
must optimize. `DESIGN.md` is the visual and interaction authority; this file is
the product authority. Code and tests win over both when they disagree, and a
doc change never authorizes a behavior change on its own.

## Native Rust preview

The Windows x64 preview under `native/` is a separate edition. The 0.9
inventory and installer contracts below continue to govern the Python app.
The preview shares one Rust engine between the desktop and CLI. It can run
beside an installed copy. It saves new decisions in its own profile; importing
a 0.9 library is an explicit copy. It never manages the installed app's updates.

The first session should work with a video and FFmpeg alone. Quick scan
measures audio and motion. A creator can choose the director, read its model,
runtime, license and download size, then install only the requested components.
Speech and reaction checks are independent choices. Connections to a separate
vision server are limited to this computer. Show the address and tell users
which data is sent. A proxy running there may forward the data elsewhere.

Prioritize the selected recording, one large paused frame, and a searchable
list of ranges. A single click selects a range without playing it. Keep state,
notes, tags, transcript lines and the model's evidence belong to that range.
Reviewers can adjust a suggestion's start and end, preview the proposed cut
and restore the original range. Keep the scored event inside the clip. For a
different moment, create a separate manual cut. Earlier exports stay intact.
Distinguish the current clip from the kept set when exporting, including
during a search.
Report what was written, the encoder actually used and any fallback or partial
failure. Cancelling preserves finished files.

Keep preview volume separate from the audio saved to disk. Before export,
show whether a clip will include every audio track, a specific track or none.
Preview the chosen track, never substitute a different one for a missing
selection, and flag that subtitles can contain speech from an excluded track.

Test AMD AMF, NVIDIA NVENC and Intel Quick Sync independently for H.264 and
HEVC. Make Vulkan easy to find for Radeon owners. Driver and memory checks
decide what works on each PC. No performance or compatibility claims about
physical hardware without a recorded run on that hardware.

## Installed edition

Applies to Clipper 0.9.6 and later until superseded. Scope is the native
Windows desktop app (`src/clipper/desktop.py`) plus the updater card rendered by
the stable launcher (`src/clipper/updater_ui.py`). The CLI, the local web UI, the
installer, and `packaging/` are out of scope and keep their current contracts.
Updater user-interface copy and states are in scope because they render on these
surfaces; updater implementation in `update.py` is out of scope and unchanged.

## What Clipper is

A local-first, AI-assisted highlight cutter for gameplay recordings. One folder
of footage in, a flat list of scored clips out, cut with FFmpeg. No accounts, no
telemetry, no Clipper-operated cloud service, no browser dependency.

**Local is the default, not an absolute.** The bundled path runs entirely on the
PC: bundled llama.cpp runtime, bundled models, Whisper, OCR, and FFmpeg. There is
exactly one opt-in exception. The AI model picker offers **Connect local
server...**, which accepts an OpenAI-compatible base URL. If that URL is not on
this PC or the local network, Clipper states that video frames, HUD crops,
transcripts, and audio clips are sent to it, calls out a plain HTTP URL as
unencrypted, and requires an explicit confirmation before use
(`_connect_local_server`). Copy must never claim that footage stays on this PC
when a remote endpoint has been selected. Say local by default, and say where
the frames go when the user changes it.

The product promise is not "editing". It is **finding the good parts of a long
recording fast, checking them, and exporting them fast**. Clipper is not a
non-linear editor and must not drift toward one.

## Who it is for

A creator who already records gameplay (OBS, ShadowPlay, console capture) and
wants Shorts, TikToks, Reels, or a highlight reel. They are comfortable with
folders and file formats, not necessarily with editors. They often run Clipper
next to a running game, on one monitor, with limited VRAM.

Typical session: weeks of footage, an impatient user, a decision needed in
seconds per clip.

## Product priorities, in order

1. **Footage first.** The first thing the app answers is "what am I scanning".
   Selection, drop, and the folder currently in view lead the screen.
2. **Scan to list.** One primary action produces rows. Rows are the product.
3. **Review fast.** Select a row, see the frame, understand why it was kept,
   decide keep or reject, without leaving the list.
4. **Export the decision.** Format, reframe, name, output, export. Friction here
   is the most expensive failure because it comes after all the user's work.
5. **Setup, detection tuning, and AI configuration support the above.** They
   are inspector-level detail, not co-equal panels. They stay complete and
   discoverable, but they do not compete with footage, list, preview, and
   export for primary space.

Anything that inverts that order is a product defect, even if it looks tidy.

## Workflow acceptance criteria

A first-run user with one installed AI model should complete the path below
without reading the README:

- Pick a folder or drop a file: one obvious target, one obvious browse action.
- Detect highlights: exactly one primary action for the scan, always reachable
  without scrolling the settings column.
- During a scan: current file, percent, and cancel are visible without opening
  another window; the list does not jump or reorder under the cursor.
- Review: one click selects a row and shows its poster frame paused. Playback
  never starts from a single click. Keep/reject is one click per row and is
  visually unmistakable.
- Evidence: transcript, HUD proof, audio signals, and the director summary are
  reachable from the selected row in one click.
- Export: format, reframe, name template, and output folder are editable
  without revealing advanced panels; Export selected and Export all are
  distinct and never ambiguous; progress and completion are reported in place.
- Failure: every error names the thing that failed and the next action. No
  modal dead ends inside the main workflow.

Time-to-first-clip is a product metric. Treat scan to reviewed clip to exported
file as the path to shorten, and measure it at every redesign.

## Current surfaces (inventory that must be preserved)

Main window, custom title bar: brand mark and version, Library, Queue, Updates,
GitHub, minimize, maximize/restore, close, optional update bar.

Left column: Footage section (path field, Browse, drop zone, Include subfolders,
Scan, file list), Detection section (Sensitivity slider with value and help,
Strict/Balanced/Loose presets, Advanced disclosure), Local AI director group
(model picker, Download, help, Audio ears picker, help, state, Install,
low-power toggle, Game Guard toggle), AI setup callout with install progress,
Advanced detection grid (max clips, sample FPS, proxy width, CPU threads,
pre/post-roll, GPU toggle), Quick start copy, a local-by-default privacy note,
and a footer with Detect highlights, progress, status, Cancel.

Right column: Highlights header (counts summary, Select all, None), the flat
seven-column clip table (Keep, Video, Start, End, Length, Score, Why), empty
state, the Preview and Why this clip? tabs (inline player with Play, -5s, seek,
+5s, time, Open; evidence browser; note and tags fields), Export group (folder,
Browse, Format, Reframe, Name template, Reset, format note, Export all, Export
selected), and a footer with selection count, export status, Open folder.

Dialogs: Clip library, Watch folders and scan queue, app confirmations, the
large clip preview dialog.

Updater card (stable launcher, `src/clipper/updater_ui.py`): one small card with
the product mark, the target version, the current phase, one bar, and (only when
something stopped) a plain reason and the actions that are safe for the proven
install state. It is not a wizard, has no settings, and never asks a question
after the explicit **Restart and install** click.

Every control above keeps its function. Redesign may re-group, re-order,
re-style, and collapse, but may not remove a capability, a tooltip contract, a
keyboard path, or a persisted setting.

## Non-goals

- No timeline, tracks, playhead, in/out points, trim, roll, slip, slide,
  keyframes, transitions, effects, titles, or multicam. Those belong to an NLE.
  See `DESIGN.md` for the explicit no-drift rule.
- No manual start/end retiming in the table (documented 0.9 limitation).
- No burned-in captions, word highlighting, or target file size mode in this
  release line (documented 0.9 limitation).
- No Clipper-operated cloud service, account, upload, or telemetry. The single
  opt-in remote endpoint is a user-configured OpenAI-compatible AI server, used
  only after the explicit confirmation in `_connect_local_server`.
- No browser dependency and no web view.
- No third AI backend path invented for the desktop app. The bundled runtime
  and one user-configured OpenAI-compatible server remain the only options.
- No heuristic-only highlighting mode.

## Constraints that survive any redesign

- **Local data contract.** Library JSON, watchfolder state, settings, preview
  JPGs, and export naming keep their paths and formats under
  `%LOCALAPPDATA%\Clipper`. A redesign is a view change, not a schema change.
- **Single instance.** Only one window edits the library and queue. Do not add
  a second process or a background window that writes the same state.
- **Game Guard and VRAM behavior.** Pausing AI while a game runs, releasing the
  model, and resuming are product behavior, not decoration. Their status must
  stay visible and truthful.
- **Performance.** The window must stay responsive during scans and exports.
  No per-row widgets for the clip list, no synchronous filesystem or model work
  on the GUI thread, no polling loop that changes focus. Startup stays the
  current order of magnitude.
- **Packaging.** PySide6, bundled fonts and PNG assets, PyInstaller, and NSIS
  are fixed. A redesign may not add a runtime dependency, a new font download,
  a web view, or an asset that the installer does not stage. `packaging/`
  remains untouched by design work.
- **Tests.** `tests/test_desktop_contract.py` encodes real contracts: logical
  screen clamping, laid-out title bar hit testing, tooltip delay, flat table
  with inline player, no legacy AI picker, native file pickers, no em dashes.
  A design change must keep these green, not rewrite them to fit.
- **Accessibility baseline.** Keyboard reachability, visible focus, valid
  contrast, and screen-reader names are requirements, not polish.
- **Update honesty.** Nothing installs without an explicit click; after that
  click the user sees one window until it is done. A phase name is what is
  actually happening, a percentage only where bytes are measured, and a failure
  says what is true for the proven install state plus the next safe action.
  Automatic fallback to the full installer is one attempt, and only from a
  verified safe state. What the card says is also what Windows accessibility
  exposes: the phase and status lines are native controls with real names.

## Evidence requirements

A design claim in `DESIGN.md` is only actionable when it carries one of:

- a measured contrast ratio (foreground on background, WCAG 2.x formula),
- a named reference with the pattern actually transferred,
- a code location in `src/clipper/desktop.py` plus the current value,
- or a captured state at a stated window size and DPI scale.

Required captures before merging a desktop redesign: default window at 1280x840
and compact at 1120x720, at 100 percent scale and at the real host display
scale (125 percent if that is what the machine reports). Add 150 percent through
Qt and Windows scaling where it can be achieved without changing the display
configuration. 200 percent is exploratory and is not a gate. Cover the
compact band at 1040 to 1120 DIP with the splitter moved to its computed limits
in both directions, and confirm the geometry keeps the inspector at 340 DIP or
more rather than clipping it; then the empty, scanning, results, error,
and exporting states; focus visible on the primary action and on a table row; a
long path and a long reason string.

Do not require exact fixed pixel targets where they would contradict accessible
layout. Validate labels by real layout, not by assumed widths. Never change the
host display configuration to produce a capture.

No design review is accepted on mockups alone. Render the real Qt app.

## Copy and content rules

- Plain, concrete, lowercase-leaning UI labels. "Detect highlights", not
  "Unleash AI magic".
- No marketing superlatives in the app; the website may differ.
- Numbers carry units ("about 4 GB VRAM", "0:31", "8 fps").
- Never promise determinism the pipeline cannot keep. Reframe is best-effort
  and review-before-posting guidance stays.
- Describe AI as local by default, never as unconditionally on-device. Any copy
  about privacy names the remote-server exception.
- Em dashes are banned repo-wide by `tests/test_typography.py`. Use commas,
  colons, or parentheses.

## Open questions for the redesign wave

1. Does the inspector land nearer 370 or nearer 400 at 1280x840, given the
   longest installed model name and the Advanced grid? Decide from a layout
   pass, not from a preference.
2. Does Export remain a bottom block in the right column, or become a compact
   action bar that expands into the current group?
3. Should the row checkbox stay bound to keep/reject and export selection at
   once, or split into an explicit keep state plus export selection? This is a
   product decision, not a styling one, and the library schema favors keeping
   the current binding.
