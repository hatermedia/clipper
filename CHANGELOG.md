# Changelog

All notable changes to Clipper are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## Unreleased

### Rust 1.0.0-preview.1

- Added a Windows desktop workbench and command line with a shared Rust
  engine. Quick scan uses audio and motion without a model. Optional local
  analysis includes Qwen3.5 vision, Whisper speech and LFM3 reactions.
- Added Vulkan for managed AI and per-codec hardware checks for AMD AMF,
  NVIDIA NVENC and Intel Quick Sync. CPU fallback is available. See the
  [tested hardware and AI results](docs/AI_STACK_AUDIT.md).
- Review and search clips, trim or reset a suggestion, make manual cuts,
  compare framing and choose which audio tracks to save. Activity shows
  the actual encoder and duration. Check both edges of stream-copy cuts.
- Align sound and picture to the recording clock. Precise cuts preserve
  opening sound before the first picture and silence before a delayed track.
  Check the number of exported tracks before saving the file.
- Added a separate library, explicit 0.9 import, recovery for moved files,
  a persistent queue and watched folders. The [preview](native/README.md)
  does not replace the installed app or use the 0.9 update channel.

### Python source since the 0.9.15 acceptance candidate

- Keep audio review off after a refresh or restart when the user chose Off.
  Show progress and cancellation for managed downloads, preserve the selected
  model on failure and correct the links to the LFM3 and Gemma 4 licenses.
- Fixed local web client initialization, keyboard access to the file picker,
  stale results and cancellation. Explain where analysis samples go. Replace
  unused padding and weight controls with minimum clip length and merge gap.
- Respect display rotation and non-square pixels when making thumbnails,
  analysis proxies, AI review sheets and resized clips. Analyze the first
  audio track used for export, preserve delayed starts and exclude source
  tags and chapters from cuts. Invalidate cached readings made from earlier
  samples.
- Keep vision requests on the chosen backend after a model restart. Refresh
  cached judgments when the transcript, prompt or server changes. Handle
  malformed confidence values and text such as `"false"` in AI replies.
  Laughter or shouting alone no longer verifies a quotation.
- Check cuts for missing audio, report a failed stream copy that retried on
  CPU and allow cancellation while tracking a crop. Both editions use the
  fast AAC coder for precise exports after two other coders stalled on
  different generated timing tests with the pinned Windows FFmpeg 9.1 build.
- These source changes are separate from the published 0.9.13 binaries.

### Documentation and support

- Compare editions on the download page and follow a generated recording
  through review, trim, framing and export. The Python package has its own
  setup instructions.
- Replaced the retired service form with public bug reports and feature
  requests that explain how to keep recordings and personal data private.

## [0.9.15] - 2026-12-12

Unpublished full-installer acceptance candidate. This is not a public release
and it is not published, tagged or offered to any install.

- Successor to the unpublished 0.9.14 candidate for full-only release and
  install automation acceptance. The existing compact-capable client is
  retained unchanged, but no compact payload, envelope or base manifest is
  produced.
- Carries the reviewed release-request identity binding and the packaged QA
  manifest-validation fix from main. These change release automation and tests
  only; the application payload is unchanged apart from version metadata.
- No functional, UI, detection, preset, asset or dependency changes are
  included. No public download links, website changes or release announcement
  are part of this candidate.

Release notes: `docs/RELEASE_NOTES_v0.9.15.md`.

## [0.9.14] - 2026-12-12

Unpublished full-installer acceptance candidate. This is not a public release
and it is not published, tagged or offered to any install.

- Version-only successor to 0.9.13 for full-only release and install automation
  acceptance. The existing compact-capable client is retained unchanged, but
  no compact payload, envelope or base manifest is produced.
- No functional, UI, detection, preset, asset, dependency or PowerShell changes
  are included. The application payload is the 0.9.13 tree apart from the
  version metadata.
- No public download links, website changes or release announcement are part of
  this candidate.

Release notes: `docs/RELEASE_NOTES_v0.9.14.md`.

## [0.9.13] - 2026-12-11

The compact successor for the exact 0.9.12 base. An install of exactly 0.9.12
with the provisioned stable launcher is offered the signed compact payload;
every other install keeps using the full installer. The pinned trust anchor and
the compact eligibility rules are unchanged.

### Compact updates

- Ship the complete signed compact set for a successor (payload archive,
  envelope and the distinct 0.9.12 base manifest), so an exact 0.9.12 install
  with the provisioned launcher can update without the full-installer download.
- Stage the compact metadata against the exact `ClipperManifest-0.9.12.json`
  emitted by the 0.9.12 build. The envelope carries
  `setup_interlock_protocol: 1` only when the 0.9.13 installer carries the
  compile-time marker and the signed checksums list its real SHA-256.
- Keep every other path on the full installer: 0.9.11 and earlier, portable and
  wheel installs, a modified 0.9.12 tree, or an install without the launcher.

### Installer and updater

- The full-installer fallback keeps the signed claim handshake introduced in
  0.9.12: Setup takes the updater transaction lock and validates the claim
  before writing, and refuses a missing or mismatched claim.
- The updater card, measured progress, accessible status text and
  attempt-correlated outcomes are unchanged from 0.9.12.

### Upgrade notes

- 0.9.12 to 0.9.13 is the compact hop. It requires the exact 0.9.12 payload
  tree and the provisioned launcher; otherwise 0.9.13 installs normally.
- 0.9.11 and earlier receive 0.9.13 as a full-installer update.

Release notes: `docs/RELEASE_NOTES_v0.9.13.md`.

## [0.9.12] - 2026-12-11

The full-installer bridge for the next compact successor. 0.9.12 is published as
a normal full installer for every install; no compact payload archive or
envelope is offered for 0.9.12. It carries the compact client, the provisioned
stable launcher, opt-in recovery and the same-build base manifest, and it adds
the Setup half of the signed automatic-update claim protocol so a later compact
successor can hand off to Setup safely.

### Automatic Setup handoff

- Setup now takes the same exclusive transaction lock as the updater before it
  checks or writes anything. When the helper launches it automatically, Setup
  validates the signed claim (`clipper-setup-claim/1`) under that lock: the
  attempt id, target version, install root and transaction root must all match.
- The automatic route is used only when the signed update metadata declares
  `setup_interlock_protocol: 1`. Without that proof the existing manual
  full-installer flow is unchanged and no claim is sent.
- A refused claim writes nothing. Distinct exit codes separate a lock that
  could not be taken (6), a claim or precondition refusal (7), and an install
  that completed but could not quarantine a stale record (8).
- After a verified complete install, Setup quarantines an orphan marker,
  journal or claim instead of deleting it. The helper leaves the marker to
  Setup after handoff so a fast successful install is never re-marked.

### Updater card and outcomes

- Replace the updater's console-only feedback with a native Windows progress
  card: one changing phase, measured byte progress only for phases that can be
  measured, and an indeterminate block where they cannot.
- The card exposes its phase and status text to Narrator, throttles progress
  announcements to phase changes and quarter steps, and keeps the swap window
  non-cancellable.
- Safe failure, restored backup and unresolved repair are reported as distinct
  outcomes, and the durable outcome is attempt-correlated so a successful
  update is never reported as a restart failure.

### Packaging

- The installer is compiled with the Setup interlock and the build fails if the
  produced installer lacks the compile-time marker.
- The build emits `ClipperManifest-0.9.12.json` from the exact tree NSIS
  packages. That manifest is the base for the next compact successor; 0.9.12
  itself publishes no compact payload archive or envelope.

### Upgrade notes

- Every 0.9.11 and earlier install, portable or wheel install, and install
  without the launcher updates to 0.9.12 with the full installer.
- Keep the provisioned stable launcher and recovery switch to be eligible for
  the next compact successor, which targets the exact 0.9.12 tree.

Release notes: `docs/RELEASE_NOTES_v0.9.12.md`.

## [0.9.11] - 2026-12-10

The first compact successor release. 0.9.11 is published as a signed compact
target for the 0.9.10 base and stays a normal full installer for every other
install. The pinned trust anchor and the compact eligibility rules are
unchanged.

### Compact updates

- Ship the complete signed compact set for a successor (payload archive,
  envelope, and the distinct 0.9.10 base manifest), so an exact 0.9.10 install
  with the provisioned launcher can update without the full installer download.
- Keep every other path on the full installer: 0.9.9 and earlier, portable and
  wheel installs, a modified 0.9.10 tree, or an install without the launcher.

### Installer and updater

- **Restart and install** can hand off to Setup's own progress window
  (`/CLIPPERPROGRESS`) instead of a silent install. It needs a 0.9.11 or later
  running client and a 0.9.11 or later Setup, so upgrading from 0.9.10 still
  installs silently. Setup closes that window when it finishes and the helper
  relaunches Clipper; `/S` stays silent for scripted callers, and older
  installers ignore the unknown switch.
- A launcher folder Setup did not create (it holds other files, or it is a link)
  is still left untouched, and the refusal now names that folder and asks for it
  to be renamed as a backup before retrying.
- After an install that stopped, the update bar reports that the update did not
  install instead of showing it as ready, and the status line explains that Setup
  continues in its own window.

### Upgrade notes

- 0.9.10 to 0.9.11 is the first compact-eligible hop. It requires the exact
  0.9.10 payload tree and the provisioned launcher; otherwise 0.9.11 installs
  normally.
- 0.9.9 and earlier receive 0.9.11 as a full-installer update.

Release notes: `docs/RELEASE_NOTES_v0.9.11.md`.

## [0.9.10] - 2026-12-09

The compact-capable base release. 0.9.10 is still a **full** installer built from
this source and signed with the pinned 0.9.9 key; it adds the opt-in stable
launcher and enables compact updates only when every trust condition holds.
0.9.9 installs receive it as a normal full-installer update.

### Compact updates

- Enable the compact client (`COMPACT_UPDATES = True`). It cannot be exercised
  without a pinned release key, a provisioned stable launcher, an exact base
  version, and a complete signed payload set; every other case falls back to the
  full installer.
- Add the desktop offer, explicit **Restart and install** consent, staged-tree
  verification, and handoff to the separately provisioned runner. The app never
  replaces its own directory while running.
- Add prepared, opt-in release staging (`packaging/prepare_compact_release.py`)
  and a read-only asset gate workflow. Nothing auto-publishes compact assets.

### Packaging and installer

- Add opt-in stable-launcher provisioning beside the install root. The launcher
  is a separate onedir bundle; the installer refuses a reparse-point or foreign
  unowned target, copies the bundle recursively (including its `_internal`
  runtime), writes runtime paths plus the recovery switch, and uninstalls only
  its known files and its own bundle folder with the reparse-safe walker.
- `packaging/launcher/build_launcher.ps1` pins `UPDATE_PUBLIC_KEYS` into the
  launcher binary by default and records every bundle file and pinned key in
  `ClipperLauncher.build.json`. `build_installer.ps1` verifies that metadata,
  refuses extra or tampered files, and refuses a compact-enabled build without
  the launcher and `-EnableRecovery`.
- `-EnableRecovery` is refused unless the source pins a release key; the
  provisioned config never carries keys and cannot authorize recovery on its own.
- The tag release workflow refuses to auto-publish a compact-capable checkout,
  because it does not build or provision the launcher. 0.9.10 is built, signed,
  and published from validated artifacts.
- The publish gate treats the target's own same-build manifest as a full-release
  artifact, and a compact successor only as payload + envelope + a distinct
  older base. Partial sets and stale multiple base manifests are refused, and
  re-staging prunes stale version-named manifests and their checksum lines.

### Upgrade notes

- 0.9.9 → 0.9.10 is a full-installer update and is supported by the 0.9.9
  updater's pinned trust chain.
- 0.9.10 → 0.9.11 is the first compact-eligible hop. It requires the exact 0.9.10
  payload tree and the provisioned launcher; otherwise 0.9.11 installs normally.

## [0.9.9] - 2026-12-09

A signed-trust bootstrap release. The Windows build pins the offline Ed25519
release key, so every later update must carry a valid signature from that key.
The same build publishes an exact payload manifest for audit and future compact
work. This release does **not** enable compact updates, does not provision the
experimental stable launcher, and makes no compact-readiness claim.

### Security

- Pin the 0.9.9 release public key in `UPDATE_PUBLIC_KEYS`. An installed 0.9.9
  app refuses update checksums that are unsigned or signed by another key.
- Publish `SHA256SUMS-0.9.9.txt.sig` next to the checksums and list it in the
  release assets.

### Packaging

- Add `-EmitCompactManifest` to `build_installer.ps1`. It writes
  `ClipperManifest-0.9.9.json` from the exact tree NSIS packages and lists it in
  the signed checksums. The installer itself is unchanged.
- Add `packaging/verify_release.py`, a fail-closed gate that refuses to pass an
  unsigned release, a signature from an unpinned key, mismatched checksum files,
  or a missing/tampered installer, portable zip, or manifest.
- The tag release workflow now refuses to build a key-pinned release without a
  signing secret, and refuses to publish without a valid signature and exact
  manifest. The supported bootstrap path is a local build plus the manual gate,
  not a tag-triggered auto-publish.

## [0.9.8] - 2026-12-08

A Windows hardening release. Setup refuses install targets it cannot prove it
owns and no longer follows links during removal, the updater re-verifies a
release before it can be installed, and web export destinations are confined
to folders. No new models and no data migration.

### Security

- Setup classifies its destination before writing anything: a proven Clipper
  folder, a missing or empty folder, or one it refuses. An existing non-empty
  folder that Clipper cannot prove it owns is refused, as is a regular file at
  the install path. A lone `Clipper.exe` or a couple of common notice file
  names is no longer treated as proof of ownership.
- A junction or symlink at the install root or in `_internal`, `bin`, or
  `licenses` is refused instead of followed, and recursive cleanup unlinks a
  nested link rather than deleting whatever it pointed at.
- Uninstall and upgrade remove the payload by name, keeping unrelated files at
  the install root and in `bin\` and `licenses\`. A file placed inside
  `_internal` is still removed with the bundle, because that tree changes every
  release.
- The updater re-reads the release from the fixed GitHub API record before
  downloading and again before installing, and refuses a cached record that
  names a different version. Release asset addresses must be exactly this
  repository's download address for the tag.
- An installer is only offered when the session already holds a verified
  SHA-256 for exactly those bytes, and the helper re-checks that hash
  immediately before running it. The command-line path uses the same digest.

### Changed

- Installing an update always requires the **Restart and install** click; a
  downloaded update is never applied on its own at launch.

### Fixed

- A web export destination that is an occupied name (a file or a dangling
  link) is refused instead of resolved, and the destination is re-checked when
  the export worker starts, so an export cannot land outside the validated
  folder.
- Selecting a clip during a live scan shows its **Why this clip?** evidence
  instead of an empty panel, because live rows now carry their clip before the
  library assigns ids.

### Notes

- Windows x64. The installer and release checksums remain unsigned; this build
  ships no release key, so unsigned checksums are still accepted.
- No data migration: no persisted setting, library or queue field, model ID, or
  data format changed. Detection presets, the CLI, and the local web UI keep
  their existing contracts.

## [0.9.7] - 2026-12-07

A desktop workspace redesign. The clip list and preview are now the main
surface; scanning, AI, and export settings stay complete but move into the
inspector and a compact export disclosure. Scan, export, updater, web UI, and
data behavior are unchanged.

### Changed

- One horizontal splitter plus one table/preview splitter replace the fixed
  510 DIP rail and the tabbed preview. The inspector flexes between 340 and 460
  DIP with a preferred 370 to 400 share, the results column keeps priority, and
  there is no stacked or narrow mode at any supported size.
- At 1120x720 with the export settings collapsed, the table shows four full
  rows and the preview holds 240 DIP at the same time. The 200-row list, long
  paths, and long reasons were captured at both supported sizes.
- The export block always shows its title, active format, `Export all`,
  `Export selected`, selection count, status, and Open folder. Folder, format,
  reframe, filename, and Reset sit behind a labelled `Export settings` toggle.
  Expanded at compact height the table drops to three full rows and the preview
  takes the remaining space; that tradeoff is recorded and is not claimed as
  four rows.

### Added

- Keyboard focus is drawn separately from row selection, including on the dense
  results table and the Library list. Icon-only controls have accessible names,
  and the export settings toggle announces itself and toggles with Space or Enter.
- A cancelled scan now states how far it got and that partial rows are kept,
  instead of only reporting that it was cancelled.

### Notes

- No data migration: no persisted setting, schema, library or queue field,
  model ID, or data format changed. The export disclosure is session-only
  presentation state.
- Tested with the full suite (599 passed, 6 skipped), the offscreen desktop
  smoke test, and the recorded layout, focus, contrast, export, 200-row, and
  cancelled-scan evidence in `docs/UI_AUDIT.md`. The historical performance
  gate is still not passed: one export timing metric remains outside its
  threshold and is documented there rather than waived.

## [0.9.6] - 2026-12-03

A security and reliability audit of the updater, exports, the local web UI,
and long-recording handling. No new models.

The same changes were prepared as 0.9.5, which was tagged but never
published: its release build stopped before upload at the payload sanitizer,
which rejected upstream wheel debug paths. 0.9.6 is the release that carries
them.

### Security

- The updater reads release metadata only from the fixed GitHub API origin.
  URLs or versions stored in the local update state are never used to build an
  API or download address.
- Installer names and cache directories taken from release metadata are
  validated before they are used, and a cached installer must resolve inside
  the update cache.
- Only HTTPS GitHub asset URLs are accepted, for the installer and for its
  checksum file alike. Release metadata that points at a non-GitHub asset host
  is rejected.
- When signature verification is enabled, a checksum manifest is paired only
  with its own signature, so an unrelated `.sig` asset is never attached to it.
  Unsigned releases still verify against the GitHub SHA-256.
- An automatic install now requires the download to have been verified in the
  running process. Restored size and timestamp are no longer enough, and bytes
  swapped after verification are refused.
- A failed automatic install is recorded and disarms further automatic
  attempts, so a broken release cannot be retried on every launch. A new
  explicit download grants one fresh automatic attempt.
- The update helper aborts while Clipper is still running, checks the
  installer exit code, and no longer relaunches the old app after a failed or
  partial install.
- Web UI: analysis and export jobs re-resolve every path against
  `CLIPPER_ROOTS` immediately before opening it and drop entries that now
  resolve outside, including a folder swapped after it was scanned. Rejected
  paths are left out of job results. Analysis jobs are serialized so
  two never share the model runtime, and a queued job stays cancellable.
- Export output is written to private same-directory temp files and published
  without replacing an existing file, so concurrent jobs keep both files
  instead of overwriting each other. Cancelling stops the child process,
  removes partial output, and is reported as a cancel rather than an encoder
  failure.

### Changed

- Audio analysis streams and memory-maps PCM WAV input; RMS, pitch,
  resampling, and YAMNet scoring run over bounded chunks instead of holding an
  entire multi-hour recording in memory.
- The scan queue caps only completed history. Running, queued, and retryable
  failed jobs are never evicted, and seen fingerprints are stored in full so a
  folder with thousands of files is not rescanned after a restart.
- A queue job whose result could not be saved to the Library is no longer
  reported as Done and its files are not marked seen, so a watch folder does
  not silently drop footage that was never recorded.
- Opening the Queue window no longer leaves a stale reference behind when it
  is closed by its Close button or titlebar.
- A malformed queue file raises a clear error instead of being silently
  rewritten.
- A rescan inherits keep/reject, notes, tags, and export history from the
  newest previous record of each clip, so footage reviewed in separate scans
  is not lost.
- Model cache keys follow the actual backend route, so a bundled model and an
  Ollama model with the same name no longer share a cache.
- Packaging verifies the bundled FFmpeg pair against the pins in
  `packaging/FFMPEG_SOURCE_MANIFEST.txt` before the build and copies only the
  verified files, and the staged Whisper model is pinned by size and SHA-256
  per file.
- Setup and uninstall now stop before changing anything if Clipper is still
  running and could not be closed.

### Fixed

- An AI director failure is recorded as a file error instead of an empty
  "no clips" success. A genuinely empty result stays a warning, and cancel or
  out-of-VRAM errors are never swallowed.
- HUD and story review spread their windows across the recording, so a
  verified late event is kept inside the shortened cut instead of being missed
  because the recording is long. Malformed HUD timestamps are repaired instead
  of reaching clip evidence.

## [0.9.5] - 2026-12-02

Tagged but never published. The release build stopped before upload in the
payload sanitizer, which rejected upstream wheel debug paths inside bundled
native extension modules (`_internal\scipy\*.pyd`, `_internal\tokenizers\*.pyd`,
`_internal\shapely\*.pyd`, and others). No installer or portable zip was ever
distributed under this version, and the existing v0.9.5 tag is kept as-is. The
fixes it prepared ship in 0.9.6.

## [0.9.4] - 2026-11-30

Multi-file scans with Audio ears no longer stop on the second file, and
restarting the app applies a downloaded update.

### Fixed

- The VRAM preflight ran before the serial model swap, so a folder scan with a
  vision model plus Audio ears could process the first file and then stop on
  the second with a false "insufficient free VRAM" for the ears model. The
  preflight now measures the moment the model actually loads. A model that
  cannot fit even after the swap still stops the scan honestly.

### Added

- Restarting Clipper automatically installs an update downloaded in a previous
  session, after the same version and SHA-256 checks as before. A scan or queue
  job that is already running defers the install behind the
  "Restart and install" button. Downloads made mid-session still ask first.

## [0.9.3] - 2026-11-29

Clearer failures, and failed scans are no longer treated as done.

### Fixed

- The full failure reason is available for a file that produced no clips: hover
  the row, or open **Why this clip?**. It was previously cut off at the end of
  the row.
- The status line now says the scan stopped and why, instead of claiming the
  result was saved as if it succeeded.
- A watch-folder or queue job that fails on GPU memory is marked failed and is
  not remembered as "already scanned", so it runs again once the GPU is free.
- The single-instance lock now waits briefly for the previous copy to exit, so
  the app opens normally after **Restart and install** instead of reporting that
  another Clipper is already running.

## [0.9.2] - 2026-11-29

Batch scans stop immediately when the GPU cannot fit the AI model.

### Fixed

- A folder scan now ends on the first out-of-VRAM model start instead of
  repeating the same failure for every remaining file. Finished files stay in
  the results, and the stopped file explains why. This matters when Game Guard
  is off and a running game is using the GPU.

## [0.9.1] - 2026-11-29

Security hardening, consistency fixes, and reliable batch scanning.

### Security

- Updater: optional Ed25519 signature over the release `SHA256SUMS` file
  (stdlib-only verifier, `packaging/sign_release.py` for keys and signing).
  Once `UPDATE_PUBLIC_KEYS` is set, unsigned or wrongly signed releases are
  refused. Installers with a broken or untrusted Authenticode signature are
  always refused; `UPDATE_PUBLISHER` can require a specific publisher.
- Updater: a downloaded update is no longer installed silently on the next
  launch; the user must click **Restart and install**.
- Updater and installer only stop `Clipper.exe` processes running from the
  install folder. The `taskkill /IM Clipper.exe` fallbacks are gone.
- Web UI: refuses foreign `Host` headers (DNS rebinding), cross-site and
  foreign-origin API calls; adds CSP and related headers; no longer reports
  the working directory or FFmpeg path; validates the x264 preset.
- Web UI: optional `CLIPPER_ROOTS` confines browse, scan, analyze, thumbnail,
  and export paths. The Docker image sets it to `/footage:/out`.
- Web UI: Alpine.js and a compiled Tailwind stylesheet are vendored; the page
  no longer loads scripts from CDNs.
- Local server URL must be `http(s)://`; the desktop app warns before sending
  footage to a server outside the local network, and flags plain HTTP.
- The bundled llama.cpp server now requires a random per-launch API key.
- Transcript, OCR, and earlier model text are fenced as untrusted data in
  director prompts (prompt version `director-v16`).
- Frozen builds use their bundled FFmpeg before anything on `PATH`;
  `nvidia-smi` is resolved from System32 first.

### Changed

- The web UI and Docker image now use the AI director, like the desktop app
  and CLI, instead of the old audio/motion peak picker.
- Removed the hidden Ollama download/silent-install path. Clipper no longer
  downloads, installs, or force-closes Ollama; an Ollama you install yourself
  still works as an optional backend.
- Removed the unused legacy single-peak AI reviewer.
- Only one desktop instance can run at a time, so the library and queue are
  never edited by two copies.
- Model downloads show the model licence once before the first download.
- Export filenames keep letters and digits from any script (for example
  Japanese or accented names); oversized format widths in name templates are
  refused.
- The AI path no longer computes the unused fused audio/motion score.
- CI runs the test suite and a desktop smoke test on Windows and builds and
  probes the Docker image.

### Fixed

- The AI Director reuses an already-running model server instead of rejecting
  later files in a batch with a false low-VRAM error.
- Files that finish with warnings but no clips now appear in the highlights
  list, so the reason is visible instead of an unexplained empty scan.

## [0.9.0] - 2026-11-28

Windows x64 release.

### Added

- **Clip library.** Previous scans are saved locally with clip decisions,
  notes, tags, evidence, and export history. A rescan inherits decisions for
  clips whose boundaries still match.
- **Creator export presets.** YouTube Shorts, TikTok, Instagram Reels, square,
  landscape, Shorts HEVC, and frame-accurate H.264 outputs. The desktop and CLI
  share one preset registry.
- **Automatic vertical reframe.** Action and facecam tracking produce a smoothed
  FFmpeg crop path for 9:16 and 1:1 exports, with center-crop fallback.
- **Filename templates.** `{source}`, `{index}`, `{start}`, `{end}`, `{duration}`,
  `{score}`, `{peak}`, `{preset}`, `{game}`, and `{date}` are available in the
  desktop and CLI.
- **Why this clip?** panel. Shows the transcript, HUD proof, audio and motion
  signals, reviewed windows, final-edit proof, confidence, notes, tags, and past
  exports for the selected clip.
- **Watch folders and scan queue.** New recordings are queued after they settle,
  scanned when the PC is idle and no known game is running, and recovered after
  a restart. The queue supports pause, retry, clear-finished, progress, and ETA.
- CLI flags: `--export-preset` (alias `--format`), `--reframe`, and
  `--name-template`.

### Changed

- Export results now include per-clip items and warnings, so the library can
  attach output history and the UI can report a reframe fallback.
- Clip metadata now survives scan JSON round-trips, including evidence, keep
  state, notes, tags, and exports.

### Fixed

- Final evidence now discards schema placeholders that a small model sometimes
  echoes from the prompt instead of displaying them as proof.
- Vertical reframe commands are interpolated at 60 Hz, removing the visible
  0.5-second crop steps from the first tracking implementation.
- Bundled llama.cpp servers now stop on process exit, including the hidden
  story-test path. The frozen AI check previously left `llama-server` running.
- Detect now checks the selected bundled model or local server instead of
  requiring an Ollama process.
- Desktop scans and the watch queue exclude the export folder, so Clipper does
  not analyze its own output.
- The watch queue remembers manual scans and active folder jobs, preventing
  duplicate work.

## [0.8.4] - 2026-11-27

### Changed

- **Bundled AI setup documentation.** The installer README, website, main
  README, AI model guide, CLI portable README, and third-party notices now
  describe the bundled llama.cpp runtime and model tiers. Ollama is optional.
- **Live VRAM guard.** Clipper checks the selected GPU's total, used, and free
  memory immediately before each model start, and again between stages. It uses
  measured model allocations plus a 1 GiB reserve, so games and other GPU
  workloads change the decision. The default 10 GB Standard plus LFM3
  configuration loads one model at a time. Telemetry failure uses sequential
  inference, and a CUDA out-of-memory startup gets one clean retry before a
  clear error.
- **Low-power clarification.** Low-power mode still forces one model at a time
  and lowers threads, proxy resolution, and process priority.
- **Current media.** Replaced stale screenshots and added a workflow demo for
  footage selection, detection, preview, and export.

### Fixed

- Removed automatic Ollama startup and stale Ollama setup status from the
  desktop app. The picker uses bundled models and explicit local servers.
- Fixed the AI model Download button label clipping.
- Corrected CLI help text that still described hybrid audio and motion
  detection.

## [0.8.3] - 2026-11-26

### Fixed

- **Update downloads are cached.** A verified installer is reused from
  `%LOCALAPPDATA%\Clipper\updates` instead of downloading the full app again.
- **Later installs on next launch.** The pending installer is persisted and
  applied silently on the next Clipper start.
- **Restart and install no longer silently fails.** Removed the confirmation
  step and made the updater wait for the helper to confirm startup; failures
  keep Clipper open and show an error.
- Pending installers are cleared after the new version launches.

## [0.8.2] - 2026-11-26

### Changed

- **Faster installer extraction.** Switched from solid LZMA to per-file LZMA so
  the bundled Whisper model no longer waits behind the whole payload.
- **In-place upgrades.** Removed the install-directory page and added an
  uninstall-registry fallback, so a newer installer overwrites the existing
  install instead of creating a second copy.
- **More game-aware direction.** Added NVIDIA-library game aliases and Director
  guidance for Arc Raiders, Chained Together, Destiny 2, Forza Horizon 5,
  Garry's Mod, PEAK, Satisfactory, Muck, FiveM, and Warframe.
- **Social/Desktop clips.** Desktop and Omegle-style footage is detected as
  Social, with guidance that ignores game HUD and prioritises jokes, trolling,
  reactions, and banter.
- **Silent Ollama setup.** No tray/onboarding/IDE window; Clipper starts a
  headless server it can stop. Install model now offers a supported-model
  choice, and progress streams through Ollama's API.
- **Memory cleanup.** Closing Clipper unloads the model and stops its Ollama
  server; cancelling a job unloads the model too.
- Fixed the Advanced toggle width/scroll jump.

## [0.8.1] - 2026-11-26

### Fixed

- **Game Guard no longer treats launchers as games.** Riot Client components,
  League Client, Steam, Epic, Battle.net, EA Desktop, Ubisoft Connect, GOG
  Galaxy, Xbox app, Playnite, Rockstar, Bethesda, Paradox, Wargaming, Minecraft
  Launcher, and itch are excluded by process family and install path.
- **Only supported vision models are listed.** The picker now contains
  `gemma3`, `qwen2.5vl`, and `qwen3-vl` models only. Text models, the “Other
  local models” group, and custom tags were removed.
- Added launcher regression tests and model-family tests.

## [0.8.0] - 2026-11-26

### Changed

- **AI-only highlighting.** Removed Lite mode, the AI toggle, and the
  heuristic-only fallback. Detect stays disabled until a local model is ready,
  and director failures are reported instead of replaced with non-AI peaks.
- **Grouped model picker.** Local vision models, other installed Ollama models,
  and a custom model tag option. Custom tags are saved.
- **Corner caption buttons.** Edge-style minimize/maximize/close buttons fill the
  top-right corner with no gaps.
- **Drop zone wording.** “Drop a video here” with “or click to choose a video
  file” underneath; Browse opens the native folder picker.
- Removed stale Lite and heuristic wording, including the low-power tooltip.
- Added a full-clip coverage test for the director.

## [0.7.5] - 2026-11-26

### Changed

- **Native input pickers.** Browse opens the Windows folder picker directly;
  clicking the drop zone opens the Windows video-file picker. Dragging still
  accepts folders and files.
- **Automatic game presets.** Removed the Game dropdown. The game is inferred
  from the footage folder or file name.
- **Lossless exports only.** Removed the frame-accurate re-encode toggle,
  encoder selector, and CRF control from the desktop app. Exports always use
  stream copy.
- **Edge-style caption buttons.** Thin line icons, zero gaps, and a matching
  close-button hover.
- Removed the legacy Fast review mode; Director and Lite are the only AI modes.
- Removed 3B-model mentions from public copy and the Discord-presence sentence
  from the Game Guard help.

## [0.7.4] - 2026-11-26

### Added

- **One-click Ollama setup.** The AI panel downloads the official Windows
  installer, verifies GitHub's SHA-256 and Ollama's Authenticode signature,
  installs it per-user, and starts the local server. Progress, cancel, and
  resume are included.
- **Model download after setup.** `gemma3:4b` for 6 GB cards and
  `qwen2.5vl:7b` for 8 GB+ are offered by the existing in-app model action.
- **Safe fallback.** If GitHub's release API is rate-limited, Clipper uses the
  official latest download URL and still verifies the signer.

### Changed

- The AI setup panel no longer opens a browser for Ollama.
- Privacy copy now distinguishes the update check, Ollama prerequisite
  download, and model download from local analysis.

## [0.6.0] - 2026-11-24

### Added

- **In-app clip preview.** Click any clip row (or double-click it) to open a
  local video player for that exact segment, with play/pause, -5s/+5s, a seek
  bar, segment time, and an Open button for the source file.
- **Live batch results.** Each file appears in the results table as soon as its
  AI scan finishes, with its clips and previews. You can review and preview
  earlier files while the rest of the batch is still running.
- **Export selected or all.** Every clip row has a checkbox. Select all/None,
  see `N of M selected`, and choose Export selected or Export all. Clicking the
  row outside the checkbox opens the preview.
- **Auto game detection.** The Game selector defaults to Auto and reads the game
  per file from the folder/name, so one NVIDIA parent folder can contain Rocket
  League, Mimesis, Valorant, etc. without changing a setting.
- **Help tooltips.** Question-mark icons next to AI model, game, mode, Game
  Guard, sensitivity, pre/post-roll, GPU, and advanced tuning explain what each
  option does on hover.

### Fixed

- The encoder dropdown no longer looks disabled when re-encode is off. It opens
  normally; choosing a concrete encoder automatically turns re-encode on, and
  switching re-encode off resets it to Auto.

## [0.5.0] - 2026-11-24

### Added

- **Rocket League and Mimesis game profiles**, plus automatic preset selection
  from the footage path. The director now looks for Rocket League goals, saves,
  passing plays, demos, overtime/0-second goals and late-night fakes, and for
  Mimesis screaming, trolling, betrayal, prop chases, and friend banter.
- **Game Guard.** Clipper detects known running games from the local process
  list, pauses AI work, and unloads the Ollama model so the game keeps the VRAM.
  It checks before analysis and between every director window, and resumes when
  the game closes. Available in the native app and as `--game-guard`.
- **6 GB GPU support.** On cards with <=7 GB VRAM the app selects
  `qwen2.5vl:3b` when installed and the director uses a 4k context; 7B remains
  the recommendation for 8 GB+. The 3B model is less accurate, but playable on
  a 6 GB card.
- Larger window controls (42x30) with larger glyphs.

### Changed

- Game-specific guidance is included in every window prompt and cached per
  game.
- `Pause AI while gaming` is on by default and shows the detected game in the
  control panel.
- Discord does not expose other games' Rich Presence to third-party apps, so
  Game Guard uses the local process list rather than pretending to read Discord.

## [0.4.0] - 2026-11-24

### Added

- **Whole-clip AI director.** With AI enabled, Clipper now transcribes the audio
  locally with Whisper, samples every 15-20s window with four frames plus the
  transcript and audio energy, and keeps the actual story beats: funny
  interactions, trolling, banter, rage, reactions, clutches, round results, and
  unusual plays. Adjacent beats merge, so a 30-90s joke or teammate interaction
  stays together instead of being reduced to six-second peaks.
- `--ai-mode director|review` (default `director`) and an AI mode selector in the
  native app. `review` keeps the older peak-review pass.
- Local Whisper transcription via `faster-whisper` (CPU int8, roughly 2.5s for
  a 90-second clip). The `base.en` model downloads once to
  `%LOCALAPPDATA%\Clipper\models\huggingface`.
- Humour-cue validation so ordinary tactical callouts are not sold as funny
  banter, and transcript-based cut tightening for conversation clips.
- Director segments can be 4-120 seconds; the preview uses the strongest
  transcript/humour moment instead of the midpoint.

### Changed

- `pip install clipper-gg` now includes `faster-whisper` and a compatible PyAV
  pin, so the AI director works from the CLI without extra steps.
- The native build bundles the Whisper runtime. The first AI run still downloads
  the model once.

### Known limitations

- Whisper hears game voice lines and human chat on the same track. The humour
  cue check helps, but a strategy chat can still be misread as banter. This
  needs a labelled set of real clips to tune.
- Whisper runs on the CPU (very fast for these clips); the vision model runs on
  the GPU. Full-GPU transcription needs cuDNN and is a future packaging step.
- The director reviews sampled windows, not every frame. A 5-minute clip is
  covered in 15-20s windows rather than frame-by-frame video understanding.

## [0.3.5] - 2026-11-24

### Added

- Published `clipper-gg` 0.3.5 on PyPI: `pip install clipper-gg` (or
  `pip install "clipper-gg[desktop]"` for the native app).

### Changed

- The main window is now frameless: the duplicate native title bar is gone,
  leaving the in-app `CLIPPER` header. The header is the drag handle, window
  edges resize natively, and minimize/maximize/close buttons live in the
  header's top-right corner.
- The app icon's white background was removed so the transparent rounded
  corners no longer show white specks in the header or taskbar.

## [0.3.4] - 2026-11-24

### Changed

- Redesigned the native app around OpenCode's dark theme: `#0c0c0e`
  background, flat panels, OpenCode blue (`#4f8bff` / `#3b5cf6`) accents, and
  the same Inter + IBM Plex Mono typography (bundled locally, no download).
- Replaced the native Windows message boxes with a frameless custom dialog for
  updates, errors, and confirmations, so the update prompt matches the app.
- Recolored the app icon to OpenCode blue with a small peach status dot.
- Section labels, table headers, timecodes, scores, and header status now use
  IBM Plex Mono; body copy uses Inter.

### Fixed

- Long input and output paths display from the start instead of scrolling to
  the end.
- The scanned-file list is hidden when empty and grows only as files are added.

## [0.3.3] - 2026-11-24

### Fixed

- `clipper gpu` now lists only vision-capable Ollama models instead of every
  installed text model.

### Verified

- The public v0.3.2 → v0.3.3 update path: detection, download, SHA-256 check,
  silent install, and relaunch from the installed Windows build.

## [0.3.2] - 2026-11-24

### Fixed

- The detached update helper now launches through the Windows shell with the
  full PowerShell path, so it survives the app closing and can replace a running
  install. It writes a short diagnostic trail to
  `%LOCALAPPDATA%\Clipper\update.log`.
- The app waits 1.2 seconds before quitting after starting the helper, giving
  Windows time to hand off the process.

### Verified

- End-to-end from the frozen 0.3.2 app using a local release feed: detection,
  download, SHA-256 verification, helper handoff after the app exited, silent
  install, and relaunch all completed.
- Users still on 0.3.0 or 0.3.1 may need to install 0.3.2 manually once if the
  old helper cannot replace the running app. Releases after 0.3.2 use the
  hardened helper.

## [0.3.1] - 2026-11-24

### Added

- `clipper --version` / `clipper -V`.
- The release flow was exercised from an installed 0.3.0 build: it detected
  0.3.1, downloaded the installer, and verified its SHA-256. The helper handoff
  that performs the silent install was hardened in 0.3.2.

### Fixed

- The portable README bundled in the native zip and installer now documents the
  installer/auto-update flow, GPU-on-by-default behavior, and optional local AI.
- Launching the installer from a source/pip CLI no longer tries to reopen
  `python.exe`; it leaves the installed app on the Start Menu.

## [0.3.0] - 2026-11-24

### Added

- **Windows installer** (`ClipperSetup-0.3.0.exe`): per-user install to
  `%LOCALAPPDATA%\Programs\Clipper`, no admin prompt, Desktop and Start Menu
  shortcuts, Add/Remove Programs entry, and a standard uninstaller. Silent
  install (`/S`) supports in-place upgrades.
- **Built-in auto-updater**: checks GitHub Releases on launch and from the
  `Updates` button, downloads the installer, verifies its SHA-256 against the
  release's `SHA256SUMS.txt`, then installs silently and relaunches. No update
  is installed without a matching checksum.
- `clipper update` and `clipper update --install` for checking and installing
  releases from the terminal.
- **Optional local AI review** using Ollama vision models (default
  `qwen2.5vl:7b`, 100% GPU). It center-crops the game viewport, adds a zoomed
  top-HUD frame for the score and kill feed, rejects black/desktop/menu frames,
  and reviews candidate windows with structured JSON. Results are cached.
- CLI flags: `--ai`, `--ai-model`, `--ai-game`, `--ai-min-confidence`, and
  `--ai-max-candidates`.
- Native AI controls: model selector, game preset, and a GPU status label.
- `clipper gpu` now reports Ollama availability and installed vision models.

### Changed

- The primary download is now the installer instead of a zip. The portable zip
  remains available for users who prefer it.
- The left control panel keeps Detect/Cancel pinned while settings scroll.
- Checkbox indicators and the AI/update bars match the dark native theme.
- AI scores blend model confidence with the audio/motion score so the results
  table reflects both signals.

### Known limitations

- The local vision pass is a review layer, not a trained kill detector. It
  reliably skips menus, loading screens, and black frames, but can still
  misjudge a quiet gameplay moment; keep clips in the results table under
  review before exporting.
- `qwen2.5vl:7b` needs roughly 6 GB of VRAM at an 8k context. Smaller GPUs can
  use `qwen2.5vl:3b` at lower accuracy.
- OpenCV motion scoring and audio RMS remain CPU work. NVENC accelerates only
  decode, the analysis proxy encode, re-encode, and the AI runtime.
- The installer is unsigned, so SmartScreen may warn on first run.

## [0.2.1] - 2026-11-24

### Fixed

- GPU is now **enabled by default in the native app and CLI when a real
  one-frame NVENC test passes**, instead of being off by default or trusting
  the encoder list.
- The NVENC capability probe used a 128×128 test frame, which NVIDIA rejects as
  below its minimum supported dimension. It now uses 256×144 and correctly
  reports `NVENC H.264 test encode: PASS` on an RTX 3080.
- Analysis progress now reports the actual proxy backend (`NVENC`,
  `NVENC + hardware decode`, or CPU fallback), and a requested GPU that falls
  back to CPU produces a visible warning.
- Added `clipper gpu` diagnostics with the NVENC test result, `nvidia-smi`
  summary, and a clear note that OpenCV motion scoring/audio RMS remain CPU
  work.

## [0.2.0] - 2026-11-24

### Added

- Native Qt desktop app (`clipper-desktop` / `Clipper.exe`) with:
  - native folder picker and drag-and-drop,
  - sensitivity/padding controls and advanced tuning,
  - GPU/NVENC toggle for proxy encode and optional re-encode,
  - CPU thread cap, proxy size/FPS controls, and a low-power mode,
  - in-app progress, previews, results table, cancel, and export.
- Native Windows portable build now ships `Clipper.exe` (windowed, no console)
  with Python, PySide6, FFmpeg, and FFprobe bundled.
- CLI hardware controls: `--threads`, `--proxy-width`, `--gpu`, `--low-power`,
  and `--encoder auto`.
- Analysis defaults to a balanced half-core thread cap instead of using every
  core; low-power mode lowers process priority and caps threads/FPS/proxy size.

### Changed

- `clipper` with no arguments now opens the native desktop app when PySide6 is
  installed. `clipper ui` remains available as the optional local web UI.
- Re-encode defaults to `auto` (NVENC when available, libx264 fallback).

## [0.1.1] - 2026-11-23

### Added

- Windows x64 portable build with Python 3.13, FFmpeg, FFprobe, the web UI,
  and launcher scripts bundled. Unzip and double-click `Clipper UI.cmd`; no
  Python or FFmpeg install required.
- Frozen-build FFmpeg discovery: the executable now looks in its own folder,
  `bin/`, and `ffmpeg/bin/` before falling back to `PATH`.
- Public landing page, demo video/GIF, social preview, three guides, and a
  done-for-you clip request flow.

## [0.1.0] - 2026-11-22

### Added

- Folder and single-file batching for `.mp4`, `.mkv`, `.mov`, and `.avi`.
- Audio spike detector: 16 kHz mono PCM, 50 ms RMS windows, 4-second rolling
  median baseline, robust z-score, absolute-loudness blend, and p99
  normalization.
- Visual activity detector: FFmpeg 320px / 4fps proxy, OpenCV frame differencing,
  90th-percentile change, and brightness-flash scoring.
- Hybrid fusion with configurable audio/motion weights, agreement bonus,
  adaptive percentile peak picking, minimum peak spacing, smart padding, and
  overlapping-window merging.
- CLI with `--input`, `--output`, `--dry-run`, `--pre`, `--post`,
  `--sensitivity`, `--reencode`, hardware encoders, JSON output, and recursive
  scanning.
- Lossless stream-copy export with automatic H.264/AAC fallback when the source
  container or codec is incompatible.
- Local FastAPI + Tailwind/Alpine web UI with folder browser, sliders, preview
  thumbnails, background jobs, progress, cancellation, and export controls.
- Dry-run preview thumbnails and timestamped JSON reports.
- Synthetic footage generator and a gated end-to-end test.
- Dockerfile, GitHub Actions CI, MIT license, README, and Reddit launch kit.

### Known limitations

- Stream-copy clips can start on the previous keyframe; use `--reencode` for
  frame-accurate edges.
- Detection is heuristic. It understands loud and fast-moving, not game context.
- PyPI publication of `clipper-gg` is pending; install the release wheel or the
  GitHub source until then.

[Unreleased]: https://github.com/hatermedia/clipper/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/hatermedia/clipper/releases/tag/v0.6.0
[0.5.0]: https://github.com/hatermedia/clipper/releases/tag/v0.5.0
[0.4.0]: https://github.com/hatermedia/clipper/releases/tag/v0.4.0
[0.3.5]: https://github.com/hatermedia/clipper/releases/tag/v0.3.5
[0.3.4]: https://github.com/hatermedia/clipper/releases/tag/v0.3.4
[0.3.3]: https://github.com/hatermedia/clipper/releases/tag/v0.3.3
[0.3.2]: https://github.com/hatermedia/clipper/releases/tag/v0.3.2
[0.3.1]: https://github.com/hatermedia/clipper/releases/tag/v0.3.1
[0.3.0]: https://github.com/hatermedia/clipper/releases/tag/v0.3.0
[0.2.1]: https://github.com/hatermedia/clipper/releases/tag/v0.2.1
[0.2.0]: https://github.com/hatermedia/clipper/releases/tag/v0.2.0
[0.1.1]: https://github.com/hatermedia/clipper/releases/tag/v0.1.1
[0.1.0]: https://github.com/hatermedia/clipper/releases/tag/v0.1.0
