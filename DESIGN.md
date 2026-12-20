# Clipper desktop design authority

Visual, layout, and interaction authority for the native Clipper desktop app
(`src/clipper/desktop.py`, PySide6). Read `PRODUCT.md` first for priorities and
non-goals. Where this file and the code disagree, the code is the current state
and this file is the target; every target below names its evidence.

## Native Rust preview

The Rust workbench in `native/src/desktop/` uses the identity, spacing and
contrast roles below. The detailed Qt geometry, updater and automation contracts
still apply to the installed 0.9 line. The preview uses the system window frame.

- Keep a quiet, single-row app header with the scissors mark, wordmark,
  preview version, review, library and queue navigation. Hardware diagnostics
  and help are secondary destinations.
- Give the viewer the upper part of the work surface, with transport directly
  below it. The previous small poster made the HUD hard to read. The review
  table stays visible beneath the viewer, with numeric columns aligned in
  IBM Plex Mono. Adapt the split to the available height and allow resizing.
  The target at 1040 x 720 is four complete rows and a 240-point viewer.
- Use a single resizable left inspector for footage and scan controls, selected
  clip details, or export settings. Default to 318 points and keep at least
  600 points for review where possible. Scroll the settings, keeping the action
  and job status accessible. Opening export settings should cost no table rows.
- Open Trim clip (T) and New cut in that inspector. Show seconds alongside
  timecodes and provide explicit start (I), end (O) and range preview actions.
  Keep the table in place while editing. Label the full recording and the
  proposed cut separately. Show the saved range only after confirmation.
- On first launch show one file target with explicit file and folder buttons.
  Keep shortcuts visible where they help. Report empty results, missing
  downloads, lost media, stopped work and successful output in context. Never
  encode keep state, progress or failures in color alone.
- Use real keyboard-focusable controls with descriptive labels. Transport
  shortcuts yield to text editing. Respect the system scale, and test compact,
  default and scaled renders. QA recordings use public or generated fixtures.

Direction: retain the existing dark surfaces and blue action color. The single
viewer and timecoded list follow the review priorities in section 9. Separate
setup from the normal review path, give each long operation a visible stop
control, and keep format and export scope visible together.

## Public download page

The static site in `docs/` uses the same scissors mark, dark surfaces, Inter,
IBM Plex Mono timecodes and blue action color as the workbench. `site.css`
owns the website tokens, action links, release rows, walkthrough and disclosure
states. Keep a 2 px visible focus outline, a 44 px minimum height for standalone
actions and a 16 px reading size. Wide release rows collapse to a single column
on small screens. The walkthrough must work by keyboard, with reduced motion,
and with scripting disabled. Video plays only on request.

Show the Windows version, setup cost and release channel near the download.
Keep the signed stable checksums distinct from an unsigned preview. OBS and
HandBrake give the platform and release a prominent download; VS Code Insiders
explains the separate install; Shutter Encoder demonstrates the actual tool.
Use those patterns with a single generated recording that people can follow
through the preview. Show real app renders and the actual output. No personal
captures, local paths, analytics, external fonts or third-party embeds.

## Installed edition

Scope is the native Windows desktop app: `src/clipper/desktop.py`, its
`assets/` fonts and PNGs, this file plus `PRODUCT.md`, and the updater card the
stable launcher renders (`src/clipper/updater_ui.py`). The CLI, the local web UI,
the installer, and `packaging/` are out of scope and keep their current
contracts. Updater **user-interface** copy and states are in scope because they
render on these surfaces. Updater **implementation** (verification, download,
launch, state machine in `update.py`) is out of scope.

## 1. Identity

**Dark, footage-first, compact, native Windows.** The window is a workbench for
judging clips, not a landing page and not an editor.

- The identity is carried by the existing assets, unchanged: the scissors icon
  with its blue blade gradient on near-black, the `CLIPPER` wordmark in Inter
  Bold with wide tracking, the version in 10px muted text, and the blue accent
  `#2f9bff` already used for primary actions.
- Type identity: Inter for everything, IBM Plex Mono for timecode and numeric
  columns. Both fonts are already bundled in `src/clipper/assets/fonts`; IBM
  Plex Mono is currently loaded but unused in the stylesheet.
- No new logo, no new palette, no illustration, no gradient wash, no glass, no
  oversized hero. The app is a tool at 1280x840, not a marketing surface.
- **Privacy in UI copy.** The managed AI path runs locally after setup.
  If a user selects a remote OpenAI-compatible server, `_connect_local_server`
  already warns that frames, HUD crops, transcripts, and audio leave the PC.
  Any badge, footer note, or empty-state text this design adds must say local by
  default, never "everything stays on this PC".
- **Model setup.** Show the selected model, per-file progress and Cancel in
  the inspector during a download, including optional audio review. Keep Off
  across refreshes and restarts. Avoid switching providers when a model is
  missing. The source changes since 0.9.13 reuse the existing controls,
  progress colors, spacing and settings key.

**No drift to an NLE.** No timeline, track headers, playhead, ruler, in/out
markers, trim or slip handles, keyframe lanes, scopes, waveforms, node graph,
or multicam grid. Clipper shows a flat list of already-cut ranges and one
player. Reviewing a range is not editing it.

## 2. Hierarchy

Three bands, in this order of visual weight:

1. **Title bar (56 px).** Brand and version left; Library, Queue, Updates,
   GitHub as ghost buttons; caption buttons right. Quiet, 1 px bottom border.
2. **Work surface.** Footage and the clip list. This owns the most space and the
   strongest heading treatment.
3. **Decision strip.** Preview, evidence, and export. Directly under the list,
   because the user's eye goes list then frame then export.

Within the left rail, "Footage" outranks "Detection", which outranks the AI
director group, which outranks Advanced detection. That is the required
reading order, and it is the current order. Keep it.

Section headings (`QLabel#Section`, 14 px / 600) are the only large labels in
the body. Panel titles (`#Subhead`, 13 px / 600) sit one level down. Field
labels (`#FieldLabel`, 12 px) sit one level below that. Three levels, no more.

## 3. Layout targets

Measured from the audited baseline (`UI_AUDIT.md` section 3): window 1280x840,
minimum 1120x720, left rail 510 to 550 fixed, splitter `[510, 770]`, content
margins 18/12/18/16, results area about 734 DIP at default size. Where the
working tree already differs, the code is the current state and this table is
the target.

Layout is one horizontal splitter plus one internal vertical splitter at every
supported size. There is no separate stacked or narrow mode. The inspector
flexes, the results column keeps priority, and both the table and the preview
stay present.

| Element | Baseline | Target |
| --- | --- | --- |
| Inspector (left rail) | 510 to 550 fixed | preferred 370 to 400, flexible 340 to 460 |
| Results column | about 734 at default | keeps priority, floor of about 600 DIP inside the window |
| Rail to results weight | 510 : 770 | about inspector 1 : results 2 where width allows |
| Section gap inside inspector | 8 to 10 | 12 between sections, 8 within a section |
| Panel padding | 14 to 16 | 16, matching the 16 px surface-to-edge rule |
| Table to preview gap | 10 | 12 |
| Preview block | hard cap 280 | grows through the splitter and layout, no fixed cap |
| Export block | always expanded | compact header row plus a collapse-on-compact settings disclosure (section below): title, active format note, `Export all`, `Export selected`, selection count, export status and Open folder always visible; folder / format / reframe / filename behind the disclosure |

**Inspector width.** Preferred 370 to 400 DIP. Flexible range 340 to 460 DIP,
enforced as a splitter minimum and maximum, not a fixed width. At 1280x840 the
initial share is about 380 inspector and about 856 results inside the content
margins, so the results column is clearly wider. Width is validated by layout,
not by pixel arithmetic: every field label, the longest combo entry (the
installed model names), the Sensitivity row with its value and help dot, and the
Advanced grid must lay out without clipped text, truncated combo text, or a
wrapped field label at the chosen width. If a label clips, the inspector minimum
rises for that locale; it is never solved by shrinking type.

**Results priority and the compact rule.** Results get their minimum first, the
inspector takes what remains, and the inspector floor is 340 DIP. With 18 px
content margins, an 8 px splitter handle, and about 600 DIP as the results floor
inside the window, the resulting ceiling for the inspector is computed, not
chosen:

| Window width | Results at rail 340 | Results at rail 400 | Rail ceiling for a 600 results floor |
| --- | --- | --- | --- |
| 1040 | 656 | 596 | about 396 |
| 1120 | 736 | 676 | about 476 |
| 1280 | 896 | 836 | unrestricted in band |

At 1040 to 1120 DIP the splitter is allowed to move freely, but it may not push
results under the floor, so the inspector tops out near 396 DIP at the compact
end even though its nominal flexible maximum is 460. State it as a computed
ceiling, not as a second layout. At no supported size does the app switch to a
stacked layout.

**Splitter behavior instead of a breakpoint.** The single horizontal splitter
handles resizing through geometry. Collapse and re-expand are not separate
modes: `setChildrenCollapsible(False)` stays, both panes keep a usable minimum,
and `_clamp_to_screen` continues to bound the window to
`availableGeometry() - 20`. The 1040 to 1120 band is a validation case for that
geometry, not a new layout.

**Preview share.** The table and preview are joined by a vertical splitter.
Initial share is about 62 percent table and 38 percent preview, with preview
minimum 240 DIP and no maximum. Preview grows when the user drags, when the
window grows, and when the list shrinks. It never grows by stealing the export
controls, which keep their own block. The 62/38 split is an initial share, not a
rule: at 720 DIP of window height, with the export settings disclosure in its
default compact state, the preview still holds its 240 DIP minimum while the
table keeps at least four visible rows.

**Compact-height export settings.** At the compact band the export form cannot
show every row and still leave the table four rows and the preview 240 DIP. The
approved resolution is a disclosure, not a removal and not a second layout.

- The block keeps one always-visible row: the `Export` title, the active format
  note, `Export all`, and `Export selected`. The selection count, the export
  status line, and `Open folder` stay visible directly below it at every height.
- The folder, format, reframe, filename controls and Reset sit behind a labelled,
  keyboard-focusable `Export settings` toggle. Nothing is deleted, and every
  value and persisted key is unchanged.
- Collapsed by default at compact height and open at normal height. A user's own
  open or collapsed choice survives ordinary resizes, and an automatic collapse
  never hides live focus, an in-progress edit, or an open Format popup. The
  disclosure is presentation state only: it is session-only and is never
  persisted, and no persisted setting, schema or data format changes.
- Collapsed is the only state allowed to claim the compact target: four full
  table rows and a 240 DIP preview at 720 DIP of height. That is the target to
  measure at 1120x720 and 1040x720, not an assertion; the after run records the
  actual rects and row counts.

**Expanded compact tradeoff, stated explicitly.** If the user expands the
disclosure at compact height, the shell cannot keep both the four-row table
floor and the 240 DIP preview. The approved order is: rows are the product, so
expanded-compact drops the table floor to three full rows and gives the preview
every remaining DIP, which must stay at or above the compact player floor (about
140 DIP as the acceptance threshold, not a measured value). Expanded-compact is
accepted as a deliberate tradeoff, not a pass on the four-row gate: no capture
or report may claim four rows while the disclosure is open at compact height. At
normal height the block stays open and the full four-row plus 240 DIP layout
holds.

The toggle is reached by Tab in visual order, announces "Export settings", and
toggles with Space or Enter; hidden body controls are skipped by Qt while
collapsed.

Windows spacing rationale (Microsoft, content layout and spacing): 8 px between
buttons, 8 between a control and its header, 12 between a control and its label,
12 between content areas, 16 from a surface edge to text, and 48 px indent for
controls inside an expander. Adopt those five numbers as the spacing scale and
stop introducing one-off gaps.

## 4. Color roles

One dark theme. No light theme, no theme switching: the identity is dark and
the windows are dark. This is a deliberate divergence from the WinUI
`ThemeResource` guidance, and it is only acceptable because every color below
is a named role, used from one place, with a measured contrast.

Surfaces (keep the current ramp, it already reads well):

| Role | Hex | Use |
| --- | --- | --- |
| `surface.app` | `#1a1a1a` | window, title bar |
| `surface.panel` | `#202020` | left and right panels |
| `surface.group` | `#1d1d1d` | group frames, table body |
| `surface.inset` | `#171717` | preview, tab pane, evidence |
| `surface.field` | `#292929` | inputs, combo boxes |
| `surface.raised` | `#242424` | table header, tabs, update bar |
| `line` | `#303030` | panel borders |
| `line.soft` | `#2c2c2c` | group borders, dividers |

Semantic text and state, with measured contrast (WCAG 2.x, foreground on the
surface named):

| Role | Hex | Ratio | Verdict |
| --- | --- | --- | --- |
| `text.primary` | `#f2f2f2` on `#202020` | 14.55:1 | AAA |
| `text.secondary` | `#c6c6cb` on `#202020` | 9.58:1 | AAA |
| `text.muted` | `#9a9aa2` on `#202020` | 5.83:1 | AA |
| `text.status` | `#a0a0a8` on `#202020` | 6.28:1 | AA |
| `text.on-accent` | `#0b0b0b` on `#2f9bff` | 6.80:1 | AA, use this, never white |
| `accent` | `#2f9bff` on `#1a1a1a` | 6.01:1 | AA |
| `accent.hover` | `#55adff` with `#0b0b0b` ink | 8.26:1 | AA |
| `state.ok` | `#7ac77a` on `#202020` | 7.97:1 | AA |
| `state.caution` | `#d6a84f` on `#202020` | 7.43:1 | AA |
| `state.danger` | `#d66a6a` on `#202020` | 4.76:1 | AA, minimum |
| `state.danger.strong` | `#f07a7a` on `#1d1d1d` | 6.24:1 | AA, use for row errors |
| `state.warning` | `#d8a23f` on `#1d1d1d` | 7.35:1 | AA |
| `row.selected` | `#26394d` with `#ffffff` | 11.83:1 | AAA |
| `row.selected.text` | `#dceaff` on `#26394d` | 9.72:1 | AAA |

Corrections this audit required (the audit finding, kept as the rationale, not a
claim that the live tree matches it):

- `#ff0000` was used for failed-file rows (`item.setForeground(6, Qt.red)`). Red
  on `#1d1d1d` measures 4.22:1, under AA. The target role is
  `state.danger.strong` `#f07a7a` (6.24:1); do not reintroduce pure red.
- White on accent is 2.90:1 and must never appear. Accent buttons use
  `#0b0b0b` ink, as they do today.
- Disabled text `#666666` on `#232323` was 2.74:1 and
  `#77838c` on `#2a3a48` was 3.01:1. Disabled text is exempt from AA, but both
  read as broken rather than unavailable. The target is `#8a8a92` (4.59:1 on
  `#232323`) with the flattened background, so the state is legible and still
  obviously inert.
- Red is not an error-only color in this app: it is also the close-button hover
  (`#c42b1c`). That is the correct Windows close color and stays. Reserve
  `state.danger` for text and icons, never for large fills.

Accent is for exactly one thing per region: the primary action. Detect
highlights, Export selected, and the confirm button in a dialog may be accent;
nothing else is. Selection uses `row.selected`, not accent.

## 5. Typography and density

Bundled and loaded at startup (`load_app_fonts`): Inter Regular/Bold, IBM Plex
Mono Regular/Bold.

| Role | Size | Weight | Family |
| --- | --- | --- | --- |
| Wordmark | 18 | 700, tracking 0.14em | Inter |
| Version | 10 | 400 | Inter |
| Section heading | 14 | 600 | Inter |
| Panel title | 13 | 600 | Inter |
| Body and controls | 13 | 400 | Inter |
| Table body | 13 | 400 | Inter |
| Field label | 12 | 400 | Inter |
| Caption and status | 11 | 400 | Inter |
| Table header | 10 | 600, uppercase | Inter |
| Timecode, score | 13 | 400 | IBM Plex Mono |

Deliberate divergence: the local UI dataset recommends 14 px body for desktop
utilities. Clipper keeps 13 px for the work surface because the seven-column
table plus the inspector still has to fit inside the 1040 to 1120 DIP compact
band, and 13 px Inter at 1.4 line height is the measured comfortable floor in
the current build. Dialog messages and empty-state lead-ins stay at 14 px. If a
single 14 px body size is ever adopted, it must come with a wider supported
minimum and a layout pass, not with truncated reasons.

Rules:

- Timecode and score columns use IBM Plex Mono, right-aligned or centered per
  column, so digits do not jitter between rows and rows align vertically. This
  is the one pattern worth taking from an editing tool: numeric columns must
  line up. Timecode format stays `m:ss` under an hour and `h:mm:ss` above
  (`_clock`), no frames, because Clipper cuts at stream boundaries.
- Never below 10 px. 10 px only for the table header and progress text.
- No letter-spacing except the wordmark. No italic. No all-caps body text.
- Two weights only: 400 and 600/700.

## 6. Controls and measurements

Current sizes that are correct and should be kept: caption buttons 46x56,
caption icon 16, header ghost buttons 30 high, toggle 46x24, help dot 18x18,
table header 32, Keep column 48, checkbox-as-toggle 30x16, slider groove 4 with
a 16 px handle, progress bar 16, scrollbar 10 vertical and 8 horizontal.

Targets to fix:

- **Minimum interactive height 28 px** at 100% for buttons, inputs, and combos.
  Today `QPushButton` is `min-height: 20` plus 7 px padding (about 34 px) which
  is fine, but `#Mono` at 5 px padding lands near 28; do not go below it, and do
  not shrink the 30 px header buttons.
- **Focus**: target 2 px accent ring with a 1 px offset, and the focus ring is a
  separate role from selection. The theme exposes `SIZE.border_focus` and
  `SIZE.focus_offset` for this; keep the ring at 2 px there and never collapse
  it back to a 1 px border-color swap. A focused row that is not selected must
  still be visible.
- **Named exception, dense table row only**: the current table item draws a
  **1 px dotted** accent ring on the current item (`QTreeWidget::item:focus`)
  because a 2 px ring over a 33 DIP row crowds the text. This is the one local
  deviation from the 2 px rule and it applies only to the dense `QTreeWidget`
  row. Primary actions and every other focusable control keep the 2 px ring.
- **Row height**: `QTreeWidget::item` padding plus 13 px text lands at about
  32 to 33 px (the current tokens compute 33). Keep it in that band; it is the
  density that makes a long list scannable, and the four-row compact floor is
  derived from the real font metrics plus `SIZE.row_pad_y` and
  `SIZE.table_header`, never from a hardcoded pixel guess. Do not add per-row
  widgets, cards, or thumbnails inside rows.
- **Keep column**: the 30x16 toggle image is compact and unambiguous at a
  glance. Keep it. Add a text alternative through the item tooltip (already
  present) and an accessible name.
- **Buttons**: solid neutral `#2b2b2b` on `#3b3b3b` for secondary, accent with
  dark ink for primary, transparent for icon and caption buttons. No outline
  pills, no gradient, no shadow.

## 7. Interaction and states

- **Selected** (row): `row.selected` background plus `#ffffff` text, no border.
  It means "this is what the preview is showing".
- **Focused**: 2 px accent ring, inset, always visible, never removed. Keyboard
  users must be able to see which control will accept input.
- **Hover**: one step lighter surface only (`#333333` on buttons, `#252525` on
  rows). No scale, no translate, no glow.
- **Pressed**: one step darker than base, 0 ms to 80 ms, no bounce.
- **Disabled**: flattened background, `#8a8a92` ink, no hover response. The
  reason a control is disabled must be in its tooltip, as the Scan and Export
  buttons already do.
- **Error**: `state.danger` text, inline in the row or the status line, never a
  new modal in the middle of the workflow. Long errors show in full, as
  `test_failed_files_show_the_full_reason` requires.
- **Busy**: progress in place, cancel always adjacent, no spinner-only state,
  no focus stealing when a background update arrives.
- **Empty**: one sentence of what will appear and one sentence of what to do.
  The current Highlights empty state is the model.
- **Motion**: only the toggle knob (150 ms, OutCubic) and disclosure. Nothing
  else animates. Respect a reduced-motion preference if one is ever surfaced.

Keyboard and accessibility, all currently missing and required:

- Give every icon-only and image-only control an accessible name
  (`setAccessibleName`): caption buttons, help dots, the keep indicator, the
  player transport.
- Tab order follows the visual order: title actions, footage, detection, AI,
  advanced, primary scan action, list, preview, evidence, export settings toggle,
  the export actions, then the disclosure body while it is open.
- Single click on a row selects and shows the paused frame. Double click plays.
  Tab into the list, arrows move selection, Space activates keep. Do not change
  the "a single click never starts playback" contract.
- The preview player keeps Space for play and pause and Escape for closing a
  dialog. Transport buttons carry text labels, not glyph-only.
- Contrast floor: 4.5:1 text, 3:1 for the focus ring and control boundaries.

## 8. Qt, DPI, and windowing

- Qt 6 logical pixels are DIPs. A 13 px QSS font is 13 logical pixels at every
  scale factor. Never multiply a QSS length by `devicePixelRatioF`, and never
  divide `QScreen.availableGeometry()` by it. The current `_clamp_to_screen`
  comment and `test_screen_clamp_uses_logical_available_geometry` encode this
  and must stay.
- Custom-drawn artifacts must be DPR-aware: the caption glyphs are painted at 16
  and 32 and added to one `QIcon` (correct). The chevron and toggle PNGs are
  single resolution (10x6 and 30x16) and soften at 150 percent and above.
  Either ship 2x variants loaded through `@2x`, or paint chevrons with
  `QPainter` and keep the toggle as a painted control.
- Window frame: the app owns a custom caption, adds `WS_THICKFRAME` at show
  time, and handles `WM_NCHITTEST` for resize borders and `HTCAPTION`. This
  must keep returning `False` over `QAbstractButton` descendants so caption
  controls stay clickable at every DPI, as the hit-test test asserts. Do not
  block Win+Arrow snapping, the system menu, or double-click maximize.
- Minimum size is 1120x720 logical, clamped to `availableGeometry() - 20`. The
  supported compact band is 1040 to 1120 logical width, and the clamp may
  legitimately produce a 1040 wide window on a small or heavily scaled display.
  At that width the horizontal splitter, not a layout change, absorbs the
  pressure: results keep a floor of about 600 DIP, so the inspector tops out near
  396 DIP at 1040 and near 476 at 1120, and its 340 DIP floor is the hard limit.
  Validate the clamp and the splitter minimums at the compact band with real
  widget size hints and labels, not with assumed content widths.
- Dialogs stay 760x480 (library), 820x620 (queue), 1000x680 (clip preview), with
  the current minimums. Set initial focus to the safe action, not the close
  button. Escape closes, Enter confirms.
- Tooltips: 1000 ms show, 500 ms hide, wrapped at 62 characters. Preserve
  `test_tooltips_have_delay_and_click_guards`.

## 9. Reference research

Three sources, used for transferable patterns only. No layout, icon, color, or
artwork is copied from any of them.

**Blackmagic DaVinci Resolve, Cut page** (blackmagicdesign.com, Cut page
overview). Transferable: a large single viewer instead of many small panes; a
flat visual list where each row carries a thumbnail, the key metadata, and a
timecode; one-click actions on the selected item; an inspector that holds
settings instead of competing panels; quick export presets reachable from the
main surface; deliberate support for small and large displays. Not transferable:
source tape scrubbing across a bin, dual timeline, trim, roll, slip, slide,
smart insert, append, transitions, titles, multicam, or the Resolve look. If a
review asks for "the Cut page feel", it means viewer-first and row-first, and
nothing else.

**Shutter Encoder** (shutterencoder.com). Transferable: one dominant primary
action per mode; a queue with per-job state and progress next to that action;
settings grouped beside the action rather than above the results; lossless
"cut without re-encoding" presented as a first-class mode; file details on
demand from the row. Not transferable: the function matrix, the encoding
parameter panel, FTP or email delivery, the subtitle editor, burn-in tools, or
its visual style.

**Microsoft Windows design guidance** (Windows content layout and spacing, and
WinUI spacing and type ramp guidance). Transferable: the 8/12/16 spacing scale,
caption for confined control text, Body Strong instead of Title in tight
spaces, right-aligned controls inside a disclosure with 16 px separation,
48 px indent inside an expander, native caption buttons and their hover and
close-red behavior, and theme-role discipline. Not transferable: Fluent
acrylic, Mica, rounded-everything, or a light theme.

## 10. Guard against generic AI patterns

Reject on sight, in review:

- Hero blocks, marketing copy, or a headline inside the app.
- Purple-to-blue gradients, glow, neon, glassmorphism, blobs, or a gradient
  behind the logo.
- Cards for everything, especially cards inside cards, or per-clip cards.
- Emoji as icons, mixed icon families, or stroke weights that vary by button.
- Em dashes anywhere (banned by `tests/test_typography.py`).
- Centered body text, justified paragraphs, or centered form labels.
- Three equal feature columns, 12 px uppercase eyebrow labels, or a
  "0.9.6 BETA" badge invented for decoration.
- Skeleton shimmer, animated counters, or a spinner replacing real progress.
- Accent color on secondary actions, so nothing reads as primary.
- Twenty font sizes, six radii, or four grays that are nearly the same.
- Invented numbers, fake stats, or fabricated evidence in the UI.

Positive test: a screenshot should be identifiable as Clipper by the scissors
mark, the blue accent, the flat dense list, and the mono timecode, and it should
look like software a gamer actually uses, not a template.

## 11. Evidence requirements

No design proposal is accepted without:

1. A real Qt render at 1280x840 and at 1120x720, at 100 percent scale. These
   are the representative and the gate.
2. The same two sizes at the real host display scale where the permitted capture
   surface actually runs it. On this host the permitted surface is Windows
   display 3, which runs at 100 percent (DPR 1.0), not 125 percent; the only
   real 125 percent surface is the primary display, which the capture policy
   refuses. The recorded set therefore satisfies this item as an accepted limit:
   no real 125 percent render exists, and the matched offscreen 1.25 simulation
   stands in for layout comparison. It is never presented as host scale.
3. 150 percent through Qt scale simulation only, where it can be achieved without
   changing the host display configuration. A `QT_SCALE_FACTOR` run is a
   process-local simulation (and multiplies the base DPR rather than replacing
   it), so it is labelled simulated and is used for layout comparison only, never
   called a real 150 percent monitor.
4. 200 percent is exploratory only. It is never a gate unless 200 percent is an
   actual supported, validated configuration on the test host. Never change the
   display configuration to produce a capture.
5. In every scale case, observe and report the actual window size after the
   clamp runs. If the effective logical width would fall under the 1040 DIP
   compact band, the correct outcome is a wider window or a scrollable
   inspector, never clipped controls.
6. States captured: empty, scanning, results, failed file, exporting, dialog,
   and the export settings disclosure both collapsed (default compact) and
   expanded at compact height, with the expanded state's accepted three-row
   tradeoff stated rather than treated as a four-row pass.
7. Focus visible on the primary action and on a list row, captured separately
   from selection. The `Export settings` toggle is also shown keyboard-focused
   when the disclosure state is evidenced.
8. The compact band at 1040 to 1120 DIP, proving that the horizontal splitter
   and the layout keep table, preview, and labels intact, with inspector width
   recorded, in the default collapsed disclosure state.
9. A long path, a long reason, and a 200-row list, to prove elision and scroll
   performance.
10. Contrast values for every new or changed foreground/background pair, using
    the WCAG 2.x formula, recorded in the change note.
11. A statement of which controls changed size, and confirmation that no control
    was removed and no persisted setting moved. The compact disclosure changes
    visibility only: no control, value, or setting key is removed or moved.
12. `python -m pytest -q` green, plus `python -m clipper.desktop --smoke-test`,
    plus `python -m clipper.desktop` launch check. No release build. A launch
    check is a local verification step, not a visible evidence capture and not a
    release. The recorded run reached 599 passed, 6 skipped and smoke exit 0; the
    separate launch check is not part of the captured render set.

Measure at the scale the host actually runs. Report the observed scale rather
than an assumed one, and do not require exact fixed pixels where an accessible
layout would be broken by them. On this host the only permitted visible surface
(display 3) is 100 percent; the 125 and 150 percent cases exist as matched
offscreen simulations and must be labelled simulated.

If a claim cannot be measured, captured, or pointed at a line of
`src/clipper/desktop.py`, it is an opinion and does not belong in this file.

## 12. Maintenance

Update this file in the same change that alters a color role, a size token, the
type scale, or a named interaction. Keep it short: a role table, a scale, and
rules that can be checked. Long prose here is a bug, because a stale design doc
is worse than none.

## 13. Updater card (stable launcher)

The card in `src/clipper/updater_ui.py` is the one visible surface while an
update is applied. It lives in the stable launcher because that process outlives
the install-directory swap, so it may not import Qt or anything from the payload
it is repairing: it is Win32 + GDI through `ctypes`, and this section is its
authority.

**Identity.** Same rules as the main window: near-black card, the product icon,
`CLIPPER` in Inter Bold with wide tracking, the target version in 10 to 11 px
muted text, the blue accent `#2f9bff` for the only measured progress and for the
primary action. No new palette, no illustration, no gradient, no glass, no hero.
Inter is bundled into the launcher for this card and falls back to Segoe UI.

**Filled-button colours.** The accent is light, so the label on it is dark
`#1a1a1a` (the card token), not the app's light text: `#f2f2f2` on `#2f9bff` is
only 2.59:1. Measured pairs: base 6.01:1, hover `#2e8fe6` 5.13:1, pressed
`#4fa9ff` 7.00:1. Pressing lightens rather than darkens for exactly this reason.
The secondary button keeps `#f2f2f2` on `#202020` (14.55:1) and uses the shipped
`control_border` token `#757575` as its boundary, 3.54:1 against its fill and
3.78:1 against the card; the old `#3a3a3a` divider was 1.43:1, i.e. invisible.
Focus rings are `#1a1a1a` inside a filled button (6.01:1 against the accent,
5.13 to 7.00 across its states) and `#2f9bff` inside a secondary button (5.63:1
against the fill). Every state of these pairs is asserted in
`tests/test_updater_ui.py`, and no other surface changes.

**Metrics (DIP; all multiplied by the window DPI scale).**

| Element | Value |
| --- | --- |
| Card | 384 x 192, corner radius 14, 1 px `#3a3a3a` border |
| Padding | 20 |
| Mark | 26 square, at 20, 22 |
| Wordmark | 12 / 700, tracking +2, at mark right + 10 |
| Version | 11 / 400 `#9aa0a8`, right-aligned |
| Phase | 15 / 600 `#f2f2f2`, top 56, full width |
| Percentage | 12 / 400 `#c6c6cb`, on the status line, only when measured |
| Bar | full width minus padding, 6 tall, radius 3, track `#171717` |
| Status / reason | 12 / 400 `#c6c6cb`, up to three wrapped lines |
| Buttons | 30 tall; primary 118, secondary 84; radius 6 |

**States.**

1. Working, measured: phase label, determinate bar, and a status line that
   starts with the measured percentage followed by the same "you don't need to
   do anything" hint.
2. Working, unmeasured: phase label, indeterminate travelling block, and the
   hint alone. No number is invented.
3. Success: `Clipper is up to date` / `Starting Clipper...`, closes itself.
4. Safe failure, proven `unchanged`: `Couldn't install the update`, the reason in
   plain words, `Nothing was changed.`, and the next action. The actions are
   `Open Clipper` and `Close`. If the launcher already reopened Clipper, the
   status says so and the card closes itself.
5. Safe failure, verified `rolled_back`: the headline is `Your previous version
   was restored`, a completed restore is never described as "nothing changed",
   followed by the reason and `Open Clipper to keep working.`.
6. Unresolved: `The update needs repair` in the danger colour, why the install
   cannot be verified in plain words, and `Open Clipper from the Windows Start
   menu to try repair.` This state offers no reopen button and no automatic
   retry, because the tree is not known to be sound, so the copy names the real
   route (the installed shortcut runs the authenticated repair) instead of
   implying an in-card action.

**Honesty and interaction rules.**

- A percentage and a determinate bar appear only when the pipeline reported a
  byte total for that phase. Never estimate, never animate a fake percentage.
- A failure never shows a progress bar, and the phase text is not rewritten to
  look like work that is still happening.
- Every busy and every failure state names the next action: do nothing and leave
  the card alone while it works, open Clipper when it is safe, or open Clipper to
  repair. The card never ends on a bare status.
- The phase line owns the full text width so long copy fits at 100 and 150
  percent; the status line may wrap to two lines and is sized for that.
- Closing is ignored while the swap is in progress: the transaction is not
  cancellable, and killing the process mid-swap is worse than no cancel button.
  `Esc` and the window close button work once a terminal state is shown.
- Keyboard: `Tab` moves between the owner-draw buttons, `Enter` activates the
  primary action, focus is drawn as a 2 px inner ring. Buttons are real `BUTTON`
  children so the platform provides focus, pressed, and hover states.
- The window is a 384 DIP card centred on the primary work area, per-monitor v2
  DPI aware, with a rounded window region on Windows 11 and a square card on
  Windows 10. It appears in the taskbar so it can be found, and `route` shows no
  card at all.

**Accessibility.** The phase and status lines are real native `STATIC` child
controls, not drawn text: Windows accessibility (MSAA/UIA) exposes them as
`StaticText` names, so Narrator and screen readers read the current phase, the
measured percentage and the terminal reason. They are themed through
`WM_CTLCOLORSTATIC` with the card colours and use the same Inter fonts and
rectangles as the painted capture path. On every visible change the card fires
`EVENT_OBJECT_NAMECHANGE` for both names plus `EVENT_OBJECT_LIVEREGIONCHANGED`,
and it throttles announcements while a measured phase is running to phase changes
and quarter steps so progress does not interrupt the user. The window title stays
`Clipper update`; the card never traps focus and the statics are not in the tab
order.

**Console note.** The launcher is a console-subsystem process, so Windows creates
its console before any launcher code runs; hiding it at startup can therefore
still show a brief flash on a shortcut launch. The guaranteed-silent path is the
one the app uses: it starts the launcher with `CREATE_NO_WINDOW`, so an update
handoff never creates a console at all.

**Evidence.** This is a new surface, so there is no before capture. Captures at
100 and 150 percent are produced from the code itself with
`python -m clipper.updater_ui --capture <dir> --scales 1.0,1.5`, which renders
each state through the same `layout`/`paint` path used on screen and writes PNGs
with the real corner mask. 200 percent is exploratory, matching the main window
rule. Required review: the six state captures at both scales, a focus capture,
contrast values for every foreground/background pair, and a live UI Automation
read of the two static names (the accessibility contract above), judged by an
independent DeepSeek reviewer on those images. Text-only or reconstructed
evidence is not a pass.
