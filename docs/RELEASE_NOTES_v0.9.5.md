# Clipper v0.9.5

Windows x64 release.

> **Status:** tagged but not published. The release build stopped before upload
> in the payload sanitizer, so no installer or portable zip exists for 0.9.5.
> The changes below ship in [`RELEASE_NOTES_v0.9.6.md`](RELEASE_NOTES_v0.9.6.md).

A security and reliability pass over updates, exports, the local web UI, and
long recordings. No new models.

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

## Packaging

- The Windows builds verify the bundled FFmpeg files against the recorded
  SHA-256 pins before packaging and copy only the verified pair.
- The staged Whisper model is pinned by size and SHA-256 for every file.
- Setup and uninstall stop before touching any files or registry entries when
  Clipper is still running and could not be closed.

## Notes

- The installer remains unsigned.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime
  remains NVIDIA/CUDA-focused.
