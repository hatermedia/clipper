# Clipper 0.9.3 validation

This record covers the Clipper 0.9.3 Windows x64 release build. The packaged
binaries were built from commit
`82b261a684e0dcdfca87198d5ca1e40605c23a15`; the exact commit is also recorded in
`BUILD_INFO.txt` inside both packages. Final artifact sizes and SHA-256 values
are published in `SHA256SUMS-0.9.3.txt`.

## Automated checks

```text
pytest -q
294 passed, 1 skipped
```

The skipped test is `tests/test_e2e.py`, which requires `CLIPPER_E2E=1`.
`compileall` passed and the static website check found no missing local assets.

## Fixes verified

### Full failure reason

A real desktop render used the failing Arc Raiders scan and its 275-character
VRAM message. Assertions confirmed:

- the row tooltip holds the complete error text,
- the row stores it separately from the clip columns, and
- the **Why this clip?** panel renders the whole message under
  `Scan failed for this file`.

A screenshot of that panel was captured from the running app.

### Failed scans are not retired

Source assertions cover the queue path:

- failed files are excluded from `mark_seen`, so a watch folder retries them,
- the queue job is failed instead of finished when any file errored, and
- the free-text status reports that the scan stopped and why.

### Launch after an update

The single-instance lock now retries for up to 8 seconds and treats only
locks older than 30 seconds as stale. Verified directly against Qt:

| Case | Result |
| --- | --- |
| Previous copy still exiting | New instance acquires the lock in 0.22 s |
| Free-text lock from a dead PID | Reclaimed immediately |
| Holder still alive after 34 s | Second instance is still refused |
| Holder exits | Lock is acquired on the next attempt |

## Installer and portable package

| Artifact | Size | SHA-256 |
| --- | ---: | --- |
| `ClipperSetup-0.9.3.exe` | 398,521,964 bytes | `b8e5f1978eb66fcfed006e9fa22b2cfe489faa8e7c9ec715dd4dc27b9691a41c` |
| `clipper-0.9.3-windows-x64-native.zip` | 493,809,174 bytes | `1932b8d3abe26931baa68a631cde4b42d879dcbbaf81059c4172c995015eb7e1` |

Every line in `SHA256SUMS-0.9.3.txt` was re-hashed and matched, covering the two
0.9.3 artifacts and the four preserved FFmpeg source assets.

The payload passed the packaging integrity check with no stale Clipper metadata,
`direct_url.json`, Python cache, vendor SBOM, personal build path, GGUF weight,
video file, or temporary artifact. `BUILD_INFO.txt` records commit `82b261a` and
`Clipper.exe` reports 0.9.3 file/product versions with Clipper and hatermedia
branding.

## Isolated installation

The installer was installed to an isolated directory. Installation exited 0,
the registry reported `DisplayVersion` 0.9.3, and both shortcuts targeted the
test install. The installed app passed its smoke test and screenshot check, and
its real AI story test returned two clips and exited 0.

The test uninstaller removed the isolated install. The existing 0.9.2
installation was moved aside for the test and restored afterward, and the
published 0.9.0 to 0.9.2 releases remain unchanged.

## Remaining limitations

- The installer is unsigned, so SmartScreen warnings remain.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime remains
  NVIDIA/CUDA-focused.
- A failed scan is still listed in the Library as a record of the attempt; only
  the automatic watch-folder retry behavior changed.
