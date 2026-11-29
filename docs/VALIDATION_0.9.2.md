# Clipper 0.9.2 validation

This record covers the Clipper 0.9.2 Windows x64 release build. The packaged
binaries were built from commit
`d47d2b48901e41f9bb6ef37090530322c207d3a7`; the exact commit is also recorded in
`BUILD_INFO.txt` inside both packages. Final artifact sizes and SHA-256 values
are published in `SHA256SUMS-0.9.2.txt`.

## Automated checks

```text
pytest -q
289 passed, 1 skipped
```

The skipped test is `tests/test_e2e.py`, which requires `CLIPPER_E2E=1`.
`compileall` passed and the static website check found no missing local assets.

## Batch stop on low VRAM

A new test in `tests/test_pipeline.py` scans three files where the first raises
`VramError`. It asserts that only one file is analyzed, that the failure is
reported once, and that finished work is retained.

The same behavior was verified against real footage and the real GPU. Three
recordings were scanned with Standard MiniCPM while only 6,750 MiB was free, the
condition a running game leaves with Game Guard off:

| Item | Result |
| --- | --- |
| Files offered | 3 |
| Files analyzed | 1 |
| Reported error | `Insufficient free VRAM to safely initialise MiniCPM-o 4.5... Scan stopped after 1/3 file(s).` |
| Status line | `Stopped: not enough GPU memory` |

The remaining two files were not attempted, and the run exited cleanly with no
leftover `llama-server` process.

## Installer and portable package

| Artifact | Size | SHA-256 |
| --- | ---: | --- |
| `ClipperSetup-0.9.2.exe` | 398,519,954 bytes | `f5bdba87d0036cbee380bd2718155ac21c5595f2f6efeb8ffa27f656c6eb1107` |
| `clipper-0.9.2-windows-x64-native.zip` | 493,808,066 bytes | `57f10f5af358cc1f4ffccc4448c701a0c02d006e02511d2474b2ea29663539f1` |

Every line in `SHA256SUMS-0.9.2.txt` was re-hashed and matched, covering the two
0.9.2 artifacts and the four preserved FFmpeg source assets.

Both packages were checked directly:

- `BUILD_INFO.txt` contains 0.9.2, the full build commit, build date, platform,
  build type, Python, PyInstaller, and PySide6 versions.
- `Clipper.exe` reports 0.9.2 file/product versions, the Clipper product name,
  and hatermedia branding.
- `_internal/clipper_gg-0.9.2.dist-info/METADATA` reports version 0.9.2.
- No stale Clipper metadata, `direct_url.json`, Python cache, vendor SBOM,
  personal build path, GGUF weight, video file, or temporary artifact remains.
- All 29 packaged Python files match the source tree byte for byte.
- The README says `Clipper 0.9.2 - Windows x64` and includes the workflow section.

## Isolated installation

The installer was installed to an isolated directory. Installation exited 0,
the registry reported `DisplayVersion` 0.9.2, and both shortcuts targeted the
test install. The installed app passed its smoke test and screenshot check, and
its real AI story test returned two clips and exited 0.

The test uninstaller removed the isolated install. The existing 0.9.1
installation was moved aside for the test and restored afterward, and the
published 0.9.0 and 0.9.1 releases remain unchanged.

## Remaining limitations

- The installer is unsigned, so SmartScreen warnings remain.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime remains
  NVIDIA/CUDA-focused.
- The scan still reports the VRAM reason rather than waiting for the game to
  release the GPU. Enable Game Guard or use the Lite model for that case.
