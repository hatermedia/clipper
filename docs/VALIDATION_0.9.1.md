# Clipper 0.9.1 validation

This record covers the Clipper 0.9.1 Windows x64 release build. The packaged
binaries were built from commit
`83694551de805bb21ae363e9dfcca3ec2dd93bc0`; the exact commit is also recorded in
`BUILD_INFO.txt` inside both packages. Final artifact sizes and SHA-256 values
are published in `SHA256SUMS-0.9.1.txt`.

## Automated checks

```text
pytest -q
288 passed, 1 skipped
```

The skipped test is `tests/test_e2e.py`, which requires `CLIPPER_E2E=1`.
`compileall` passed, the static website check found no missing local assets,
and the full test suite covers the new signing verifier, updater trust checks,
web guards, llama API key, resident-model planning, filenames, and desktop
contracts.

## Batch-scan regression

The 0.8.4 VRAM preflight rejected later files in a folder because it checked the
full model allocation against free memory even when a live MiniCPM server was
already resident. 0.9.1 skips that allocation check for resident servers and
counts only missing models in the serial plan.

A direct regression test scanned two real recordings in one Standard MiniCPM
batch with Audio ears disabled:

| File | Result |
| --- | --- |
| Desktop 2025.11.29, 90.3 s | 1 clip, no warnings |
| Rocket League 2025.08.01, 73.9 s | 1 clip, no warnings |

Both files were analyzed by the same resident server, the run returned two
clips total, and no low-VRAM warning or leftover `llama-server` process remained.

## Installer and portable package

| Artifact | Size | SHA-256 |
| --- | ---: | --- |
| `ClipperSetup-0.9.1.exe` | 398,521,556 bytes | `a76ed9bc7ead828bfee0fc65e47e7103cf091779059aacb9d59775bc9bee2e0f` |
| `clipper-0.9.1-windows-x64-native.zip` | 493,807,831 bytes | `f429796b87fea5c3aa2d2b1879fac4bfb3889e754fd421d0874abf58b9528e28` |

Every line in `SHA256SUMS-0.9.1.txt` was re-hashed and matched, covering the two
0.9.1 artifacts and the four preserved FFmpeg source assets.

Both extracted payloads were clean:

- `BUILD_INFO.txt` contains 0.9.1, the full build commit, build date, platform,
  build type, Python, PyInstaller, and PySide6 versions.
- `Clipper.exe` reports 0.9.1 file/product versions, the Clipper product name,
  and hatermedia branding.
- `_internal/clipper_gg-0.9.1.dist-info/METADATA` reports version 0.9.1.
- No stale `clipper_gg-0.7.0.dist-info`, `direct_url.json`, Python cache, vendor
  SBOM, personal build path, GGUF weight, video file, or temporary artifact is
  present.
- All 29 packaged Python files match the source tree byte for byte.
- The README says `Clipper 0.9.1 - Windows x64` and includes the workflow section.
- The installer and portable zip have identical common payload files.

## Isolated installation

The installer was installed to an isolated directory. Installation exited 0,
the registry reported `DisplayVersion` 0.9.1, both shortcuts targeted the test
install, and the installed payload contained `BUILD_INFO.txt`, the clean 0.9.1
metadata, and the correct executable version resource.

The installed app passed its smoke test and screenshot check. Its real AI story
test returned two clips from the Desktop recording with HUD and LFM3 laughter
evidence, exited 0, and left no `llama-server` process behind. The test uninstaller
removed the isolated install.

The existing 0.9.0 installation was moved aside for the test and restored after
uninstall. Its registry values, shortcuts, README, and files were restored. The
published 0.9.0 and 0.8.4 releases remain unchanged.

## Exports, library, and queue

- Lossless, Shorts, TikTok, Reels, landscape, square, and two-clip batch exports
  completed without errors or warnings.
- All outputs matched their expected dimensions and contained audio.
- The largest audio/video duration difference was 0.017 s.
- The Shorts crop matched the planned source crop at 0.9891 correlation.
- Library restore preserved keep state, note, tags, evidence, and export history.
- The watch queue recovered a running job as queued with
  `Resuming after restart`.
- The desktop restored the saved clip, unchecked keep state, note, tags, and
  evidence panel.

## Security hardening coverage

The 0.9.1 test suite exercises the new Ed25519 verifier, optional release
signature enforcement, Authenticode refusal states, updater process targeting,
web Host/origin guards, path confinement, local-server URL validation, random
llama API keys, and prompt fencing. The installer remains unsigned and
`UPDATE_PUBLIC_KEYS` is empty, so checksum-signature enforcement is not active
for this release.

## Published website and downloads

- `https://hatermedia.github.io/clipper/` serves the 0.9.1 page from `main`.
- The 0.9.1 installer and portable zip links resolve with the published byte
  sizes; `RELEASE_NOTES_v0.9.1.md` and this validation record return HTTP 200.
- Both release files were downloaded again from the public v0.9.1 release and
  their SHA-256 values matched the table above.
- GitHub reports v0.9.1 as the latest release, not a draft or prerelease.

## Remaining limitations

- The installer is unsigned, so SmartScreen warnings remain.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime remains
  NVIDIA/CUDA-focused.
- Standard plus LFM3 Audio ears on a 10 GB card still requires sequential model
  swaps when simultaneous residency does not fit.
