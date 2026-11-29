# Clipper v0.9.4

Windows x64 release. Published 2026-11-30.

Fixes the false "insufficient free VRAM" stop on multi-file scans, and makes
restarts apply a downloaded update automatically.

## Multi-file scans no longer stop on the second file

With a vision model plus Audio ears (for example MiniCPM-o 4.5 with LFM3 ears),
a folder scan could process the first file and then stop on the second with
"Insufficient free VRAM to safely initialise LFM3-Omni-2B", even though the
memory was available when the ears model actually loaded.

The preflight check ran before the serial model swap, so it demanded the ears
model's allocation while the vision model was still resident, memory that the
swap frees before the ears model loads. The preflight now measures the moment
the load actually happens. The safety intent is unchanged: a model that cannot
fit even after the swap releases the other one still stops the scan with the
full reason.

## Restarting applies a downloaded update

Restarting Clipper now automatically installs an update that was downloaded in
a previous session. The installer is only applied after the same checks as
before: the release must be newer than the installed version, the file must
still match the SHA-256 recorded at download time, and the app must be the
installed Windows build. If a scan or queue job is already running at startup,
the update waits behind the "Restart and install" button instead.

Downloading an update mid-session still asks before installing; automatic
application only happens on the next launch.

## Verification

- Full test suite: **302 passed, 1 skipped**.
- The serial-swap preflight is covered by four new regression tests, including
  a card that is too small for the model even with the credit.
- Final package and installation results are recorded in
  [`VALIDATION_0.9.4.md`](VALIDATION_0.9.4.md).

## Everything from 0.9.1 to 0.9.3

Includes the batch stop after a genuine out-of-VRAM failure, full failure
reasons in the row tooltip and **Why this clip?** panel, failed files no longer
marked as already scanned, and the reliable relaunch after an update. See
[`RELEASE_NOTES_v0.9.3.md`](RELEASE_NOTES_v0.9.3.md).

## Notes

- The installer remains unsigned.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime remains
  NVIDIA/CUDA-focused.
