# Clipper v0.9.3

Windows x64 release. Published 2026-11-29.

Fixes three issues reported right after 0.9.2.

## Readable failure reasons

When a file produced no clips, the reason was cut off at the end of the
highlights row. The full message is now available:

- hover the row for the complete tooltip, and
- open **Why this clip?** to read the whole reason.

The status line also reports that the scan stopped and why, rather than saying
the result was saved as though it had succeeded.

## Failed scans are not treated as finished

A watch-folder or queue job that failed because of GPU memory was being saved and
marked as already scanned. It is now marked failed and left unscheduled, so it
runs again once the GPU is free. Files that did finish stay finished.

## Launch after an update

The app could report "Clipper is already running" right after **Restart and
install**, because the previous copy was still shutting down when the new one
started. Startup now waits briefly for the old process to exit instead of
showing a false error.

## Everything from 0.9.2

0.9.3 includes the 0.9.2 change that stops a folder scan after the first
out-of-VRAM model start, and the 0.9.1 audit hardening. See
[`RELEASE_NOTES_v0.9.2.md`](RELEASE_NOTES_v0.9.2.md) and
[`RELEASE_NOTES_v0.9.1.md`](RELEASE_NOTES_v0.9.1.md).

## Verification

- Full test suite: **294 passed, 1 skipped**.
- The failure row and full-reason panel were captured from the real desktop app.
- Final package and installation results are recorded in
  [`VALIDATION_0.9.3.md`](VALIDATION_0.9.3.md).

## Notes

- The installer remains unsigned.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime remains
  NVIDIA/CUDA-focused.
