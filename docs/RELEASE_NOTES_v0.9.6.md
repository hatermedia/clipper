# Clipper v0.9.6

Windows x64 release.

A security and reliability pass over updates, exports, the local web UI, and
long recordings. No new models.

These are the changes prepared for 0.9.5, which was tagged but never published:
its release build stopped before upload at the payload sanitizer, which
rejected upstream wheel debug paths inside bundled native extension modules.
0.9.6 is the first release that carries them.

## Safer updates

- Clipper reads release information only from GitHub, never from addresses
  stored in its own local update state.
- Update file names and cache folders are validated before use, and a cached
  update must stay inside the update cache.
- Only HTTPS links on GitHub's release hosts are accepted for the installer
  and its checksum file.
- When signature checks are enabled, a checksum file is only trusted together
  with its own signature. Unsigned releases still verify against the SHA-256
  published on GitHub.
- An automatic install now requires the download to have been checked in the
  running session, so a file replaced after the check is refused.
- If an automatic install fails, Clipper stops retrying it on every launch and
  keeps the download for a manual retry. Downloading an update again grants
  one new automatic attempt.
- The update helper stops if Clipper is still running, checks the installer's
  exit code, and does not relaunch the old version after a failed install.
- Setup and uninstall stop before changing anything when Clipper is still
  running and could not be closed.

## Exports and the web UI

- Analysis and export jobs re-check every path against the allowed folders
  right before opening it, and omit anything that now points outside them.
- Audio analysis processes the recording in bounded chunks instead of holding
  an entire multi-hour file in memory.
- Exports are written to private temporary files and published without
  replacing an existing file, so two jobs that pick the same name keep both
  files.
- Cancelling an export stops the encoder and removes the partial file, and is
  reported as cancelled rather than as a failure.
- Only one analysis runs at a time; a queued job can still be cancelled.

## Queue and history

- The scan queue now limits only finished history. Running, queued, and
  retryable failed jobs are never dropped.
- Seen-file records are kept in full, so a folder holding thousands of videos
  is not rescanned from scratch after a restart.
- A queue job whose result could not be saved to the Library is no longer
  shown as Done, and its files are not marked as seen, so a watch folder does
  not skip footage that was never saved.
- Closing the Queue window by its button or titlebar no longer leaves it
  stuck behind a stale reference.
- A damaged queue file produces a clear error instead of being silently
  rewritten.
- Rescans inherit keep or reject, notes, tags, and export history from the
  newest earlier record of each clip, including clips reviewed in a different
  scan.

## Scan results

- An AI director failure is now recorded as a file error instead of a
  successful scan with no clips. A genuinely empty result stays a warning,
  and cancellation or an out-of-VRAM stop is never hidden.
- Story review spreads its windows across the recording, so a late moment that
  was actually detected stays inside the shortened cut instead of being
  dropped because the video is long. Malformed event timestamps are repaired
  instead of appearing in clip evidence.

## Packaging and provenance

- Both packages include `BUILD_INFO.txt` with the application version, full
  Git commit, build date, platform, build type, and the Python, PyInstaller,
  and PySide6 versions used.
- `Clipper.exe` carries 0.9.6 file and product version resources.
- The payload is built from a clean working tree and then sanitized: stale
  editable-install metadata, Python cache directories, and vendor SBOMs are
  removed, and a clean versioned package record is written.
- The sanitizer fails the build if a personal filesystem path, a local
  `direct_url.json`, or stale Clipper metadata remains in the payload.
- The sanitizer separates two kinds of path string. Paths into the machine that
  ran the build are first-party leakage and fail the build. Scoped debug paths
  inside published vendor binaries, such as the upstream wheel extension
  modules under `_internal`, are recognized and permitted rather than treated
  as a leak. The 0.9.5 payload check lacked that distinction: the same vendor
  paths were a false positive there, and it stopped 0.9.5 before publication.
- The Windows builds verify the bundled FFmpeg files against the recorded
  SHA-256 pins before packaging and copy only the verified pair.
- The staged Whisper model is pinned by size and SHA-256 for every file.
- CI runs the full test suite on Linux for Python 3.10, 3.12, and 3.13, on
  Windows with an offscreen desktop smoke test, and the synthetic-footage
  pipeline and Docker web checks.

## Hosted release validation

The release workflow builds the installer and portable zip on a tagged push.
Publication is gated on that workflow: the artifacts are checked before they
are uploaded, so nothing is released unless the checks pass. For 0.9.6 the
predecessor step installs the published v0.9.4 installer first, authenticating
those bytes against a pinned SHA-256 before execution, then installs 0.9.6 over
it and checks the upgrade, `BUILD_INFO.txt`, the offscreen smoke test, the
portable zip, and the uninstall. Because v0.9.5 produced no artifacts, 0.9.6 is
the first tag to run that predecessor path.

## Notes

- The installer remains unsigned.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime
  remains NVIDIA/CUDA-focused.
