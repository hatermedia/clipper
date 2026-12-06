# Clipper v0.9.7

Windows x64 release.

A redesign of the Clipper workspace. The flat clip list and its preview are now
the main surface, scanning and AI setup move into a flexible inspector, and the
export form collapses into a labelled disclosure. Detection, export, updater,
web UI, and stored data behave as they did in 0.9.6.

## A results-first workspace

- The window is now one horizontal splitter plus one vertical splitter between
  the table and the preview. There is no stacked or narrow mode, and the app
  never switches layout at a supported size.
- The inspector is flexible, 340 to 460 DIP with a preferred 370 to 400 share.
  The results column keeps priority and holds its floor of about 600 DIP, so the
  clip list stays the widest part of the window.
- At 1120x720 with the export settings collapsed, the table shows four full
  rows and the preview keeps 240 DIP at the same time. The viewport rects and
  row counts are recorded per size in `docs/UI_AUDIT.md`.
- Long paths, long reasons, and a 200-row list were captured at both supported
  sizes. A 200-row list still populates in about 0.09 s.
- The preview is a resizable share rather than a fixed tab height, so it grows
  with the window and the splitter instead of fighting a hard cap.

## Compact export

- The export block always shows its title, active format, `Export all`,
  `Export selected`, the selection count, the export status, and Open folder.
- Folder, format, reframe, filename template, and Reset sit behind an
  `Export settings` toggle. Nothing was removed and every persisted key and
  value is unchanged.
- The disclosure is collapsed by default at compact height and open at normal
  height. A user's own open or collapsed choice survives ordinary resizes, and
  an automatic collapse never hides live focus, an edit in progress, or an open
  Format popup.
- Expanding the disclosure at compact height is an accepted tradeoff: the table
  drops to three full rows and the preview takes the remaining space. No capture
  claims four rows while the disclosure is open at 1120x720.

## Keyboard focus and states

- Keyboard focus is drawn separately from row selection. The frame follows the
  focus, and the selected row stays selected when focus leaves.
- Icon-only controls carry accessible names, and the `Export settings` toggle
  announces itself and works with Space or Enter. Tab reaches Detect highlights
  and skips the collapsed export settings.
- A cancelled scan now says how far it got and that partial rows are kept, in
  place of a bare "Cancelled". Partial results are still preserved and export
  stays off until a scan finishes.
- Disabled primary actions carry their reason, and busy states report progress
  in place with Cancel next to them.

## Docs and evidence

- `DESIGN.md` records the layout, color, type, density, and interaction targets.
  `PRODUCT.md` is the product authority. `docs/UI_AUDIT.md` records the baseline
  defects, the after measurements, and the exact evidence behind each claim.
- The workspace was exercised offscreen at 1280x840 and 1120x720, with a
  matched before and after pair, native 1.0 display captures, a compact
  expanded state, a 200-row list, long paths and reasons, focus traversal, and
  a cancelled scan kept as partial results.
- The full test suite passes (599 passed, 6 skipped) and the offscreen smoke
  test passes. The historical performance gate is still not passed: one export
  timing metric sits outside its threshold. The audit keeps that failure on
  record. A same-host replay did not reproduce a redesign-related slowdown.

## Notes

- No data migration. No persisted setting, schema, library or queue field,
  model ID, or data format changed. The export disclosure is session-only
  presentation state and is never written to disk.
- The CLI, the local web UI, the installer, and the updater implementation keep
  their existing contracts. No new AI models.
- The installer remains unsigned.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime
  remains NVIDIA/CUDA-focused.
