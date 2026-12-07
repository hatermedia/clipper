# Clipper v0.9.8

Windows x64 release.

A hardening release for the Windows build: the installer is stricter about
where it writes and what it deletes, and the updater now verifies an update
again before it can be installed. Two confinement fixes cover web export
destinations and the evidence panel during a live scan. No new AI models and
no data migration.

## Installer safety

- Setup classifies its destination before writing anything: a folder it can
  prove is Clipper's, one that is missing or empty, or one it must refuse.
  Only the first two are written to.
- An existing non-empty folder that Clipper cannot prove it owns is refused,
  as is a regular file at the install path. A lone `Clipper.exe`, or a couple
  of common notice file names, no longer counts as proof of ownership.
- A junction or symbolic link at the install root or in `_internal`, `bin`, or
  `licenses` is refused rather than followed.
- Recursive cleanup no longer walks through a link: a nested junction or
  symlink is unlinked instead of deleting whatever it pointed at.
- Upgrades and uninstalls keep unrelated files at the install root and in
  `bin\` and `licenses\`. Known limit: a file placed inside `_internal` is
  removed with the PyInstaller bundle, because that tree changes every release.

## Update verification

- Installing an update always requires the **Restart and install** click. A
  downloaded update is never applied on its own at launch.
- Before download and again before install, Clipper re-reads the release from
  the fixed GitHub API record and refuses a cached record that names a
  different version.
- Release asset addresses must be exactly this repository's download address
  for the release tag: no API or raw-content hosts, no prefix match, and no
  query or fragment.
- The installer is only offered for install when this session already holds a
  verified SHA-256 for exactly those bytes; otherwise Clipper fails closed
  instead of offering an install that would be refused.
- The helper re-checks the file's SHA-256 immediately before it runs the
  installer.
- The command-line update path uses the same verified digest and will not run
  an installer without one.

## Export destination and live evidence

- The web export destination must be a folder inside the allowed roots. A name
  already taken by a file or a dangling link is refused instead of resolved,
  so an export cannot be written outside the folder that was checked.
- Analysis and export workers re-check the destination when the job starts,
  not only when the request is accepted.
- Selecting a clip during a scan now shows its **Why this clip?** evidence.
  Rows from a live scan carry their clip before the library assigns ids, so
  the panel is no longer empty while detection is running.

## Notes

- Windows x64 only. The installer remains unsigned and release checksums are
  unsigned, as in recent releases; this build ships no release key, so unsigned
  checksums are still accepted by the updater.
- No data migration. No persisted setting, library or queue field, model ID, or
  data format changed.
- Detection presets, the CLI, and the local web UI keep their existing
  contracts. No new AI models.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime
  remains NVIDIA/CUDA-focused.
