# Clipper v0.9.2

Windows x64 release. Published 2026-11-29.

A small maintenance release for folder scans.

## Batch scans stop on the first GPU failure

When the AI model cannot fit in free VRAM, a folder scan now stops instead of
repeating the same failure for every remaining file.

- Finished files stay in the results.
- The file that hit the limit explains why, and the status line says the scan
  stopped.
- The remaining files are not retried, so the app does not spend minutes
  failing one file at a time.

This is the common case when Game Guard is off and a running game is holding
the GPU. Turn Game Guard on to pause scanning while a game runs, close
GPU-heavy apps, or use the Lite model.

## Everything from 0.9.1

0.9.2 includes the 0.9.1 security hardening and the resident-model batch fix.
See [`RELEASE_NOTES_v0.9.1.md`](RELEASE_NOTES_v0.9.1.md) for the full list.

## Verification

- Full test suite: **289 passed, 1 skipped**.
- A new test proves a three-file scan stops after the first out-of-VRAM file
  and keeps exactly one result.
- Final package and installation results are recorded in
  [`VALIDATION_0.9.2.md`](VALIDATION_0.9.2.md).

## Notes

- The installer remains unsigned.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime
  remains NVIDIA/CUDA-focused.
