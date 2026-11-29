# Clipper 0.9.4 validation

This record covers the Clipper 0.9.4 Windows x64 release build. The packaged
binaries were built from commit
`8e90ed1399410f88e2486c15008c044e8fb920ef` (`8e90ed1`); the exact commit is
also recorded in `BUILD_INFO.txt` inside both packages. Final artifact sizes and
SHA-256 values are published in `SHA256SUMS-0.9.4.txt`.

## Automated checks

```text
pytest -q
302 passed, 1 skipped
```

The skipped test is `tests/test_e2e.py`, which requires `CLIPPER_E2E=1`.
`compileall` passed and the static website check found no missing local assets.

## Fixes verified

### Multi-file scans with Audio ears

Root cause: the per-model VRAM preflight ran before the serial model swap. After
the first file, the vision model stays resident for reuse; the preflight for the
ears model then demanded its allocation against current free memory, even
though the swap frees the vision model before the ears model loads.

Four regression tests cover the fix:

- a serial plan credits the resident vision model's 6,600 MB to the ears check,
- the same credit applies when the ears model is the resident one,
- the ears check passes with the credit at 2,800 MB free and fails without it,
- a 4,096 MB card still rejects a model that can never fit (total-memory guard).

Live check against the real GPU while the vision model was resident and
1,984 MB was free: the uncredited ears check failed with the user's exact
error; the credited check passed; the resident vision model was skipped.

End-to-end: a two-file folder scan with MiniCPM-o 4.5 plus LFM3 ears, the
user's reported configuration, completed both files. Results are in the
"Live two-file batch" section below.

### Restart applies a downloaded update

`load_pending_update` already rejects a pending update unless the release is
newer, the installer still exists, and its SHA-256 matches the hash recorded at
download time; a new test proves the pending state is cleared when the installer
file changes. On top of that, startup now applies a verified pending update
automatically:

- the auto path runs only for the installed Windows build,
- a scan or queue job that is already running defers it behind the
  "Restart and install" button,
- a download made mid-session still requires the manual click,
- the non-installed-build branch still shows "View release" only.

## Live two-file batch

Two real NVIDIA DVR recordings were scanned in one folder run with the bundled
llama.cpp runtime, MiniCPM-o 4.5 vision, and LFM3-Omni-2B ears on an RTX 3080.

| File | Result | Clips |
| --- | --- | ---: |
| Desktop 2025.11.29 (90.3 s) | completed, no error | 1 |
| Rocket League 2025.08.01 (73.9 s) | completed, no error | 1 |

Both files completed in 261 seconds. On the second file the preflight accepted
the ears model, the batch released the vision model ("Available VRAM recovered
(8554 MiB)"), loaded the ears model, listened, released it, and reloaded the
vision model for the final edit. The second file is the exact point where the
0.9.3 build stopped the batch with a false VRAM error. Two clips were returned
in total.

## Package audit

| Artifact | Size | SHA-256 |
| --- | ---: | --- |
| `ClipperSetup-0.9.4.exe` | 398,522,534 bytes | `6bd1d8c9ab0f5e3ab9113c48f7bf19477d1d7bb8c5f0ad9d157a2720eb85fce1` |
| `clipper-0.9.4-windows-x64-native.zip` | 493,811,729 bytes | `d9b8951b4a83b43331922cebd50b262c23598aac2846dd210c798d79e8e96369` |

Every line in `SHA256SUMS-0.9.4.txt` was re-hashed and matched, covering the two
0.9.4 artifacts and the four preserved FFmpeg source assets.

The payload passed the packaging integrity check with no stale Clipper metadata,
`direct_url.json`, Python cache, vendor SBOM, personal build path, GGUF weight,
video file, or temporary artifact. All 29 packaged Python files matched the
source tree byte for byte. `BUILD_INFO.txt` records commit `8e90ed1` and
`Clipper.exe` reports 0.9.4 file/product versions with Clipper and hatermedia
branding.

## Installation

The existing 0.9.2 installation was upgraded in place with the real
`ClipperSetup-0.9.4.exe` (silent install, 40 seconds, exit 0). The installed
`Clipper.exe` reports 0.9.4 file and product versions, `BUILD_INFO.txt` records
commit `8e90ed1`, and the installed model and settings survived the upgrade.

The installed app passed its smoke test (exit 0). A real installed-app AI story
test on the Desktop recording returned the same 14.8-45.59 s clip with the HUD
goal and LFM3 laughter evidence, exited 0, and left no `llama-server` process
behind.

The published v0.8.4 through v0.9.3 releases are unchanged. The 0.9.4
release was published from the locally validated artifacts; the new
`release.yml` workflow detects the existing release and does not overwrite it.

## Remaining limitations

- The installer is unsigned, so SmartScreen warnings remain.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime remains
  NVIDIA/CUDA-focused.
- The automatic update application is covered by unit and contract tests; it
  will run for real the first time a release newer than 0.9.4 ships.
