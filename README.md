# Clipper

Find highlights in gameplay recordings, review the suggested cuts and
export the plays you want to keep. Clipper runs on Windows x64. Processing
is local by default, with no Clipper account or telemetry. A server you
configure can receive samples from your recording.

[Website](https://hatermedia.github.io/clipper/) ·
[Stable release](https://github.com/hatermedia/clipper/releases/tag/v0.9.13) ·
[Rust prerelease](https://github.com/hatermedia/clipper/releases/tag/native-1.0.0-preview.1) ·
[AI test results](docs/AI_STACK_AUDIT.md)

## Choose an edition

| | Stable 0.9.13 | Rust 1.0.0-preview.1 |
| --- | --- | --- |
| Windows x64 | [Installer, 404 MB](https://github.com/hatermedia/clipper/releases/download/v0.9.13/ClipperSetup-0.9.13.exe) or [portable ZIP, 506 MB](https://github.com/hatermedia/clipper/releases/download/v0.9.13/clipper-0.9.13-windows-x64-native.zip) | [Preview ZIP, 9.8 MB](https://github.com/hatermedia/clipper/releases/download/native-1.0.0-preview.1/clipper-1.0.0-preview.1-windows-x64.zip) |
| Trust and updates | Signed release checksums and installer update channel | Unsigned preview, separate profile, manual updates |
| First scan | Set up a vision model or connect a compatible server | Quick scan finds sound and motion peaks without a model |
| Video tools | FFmpeg included | Reuse compatible tools or download FFmpeg in the app (119 MB) |
| Review | AI evidence, HUD OCR, sound tags, notes, watch folders | Search, edit ranges, make manual cuts, preview a crop, choose audio tracks |
| Hardware | NVIDIA CUDA and CPU for managed AI | Vulkan, CUDA or CPU for AI; AMF, NVENC, Quick Sync or CPU for export |
| Programs | Windows desktop app. Python CLI and web UI available from source | Rust desktop app and standalone CLI |

**For an existing installation, stay on stable for signed updates.** The
0.9.13 release signs its [SHA-256 list](https://github.com/hatermedia/clipper/releases/download/v0.9.13/SHA256SUMS-0.9.13.txt)
with a [detached signature](https://github.com/hatermedia/clipper/releases/download/v0.9.13/SHA256SUMS-0.9.13.txt.sig).
The installer has no Windows publisher signature.

**Trying the preview?** The app and its [SHA-256 checksums](https://github.com/hatermedia/clipper/releases/download/native-1.0.0-preview.1/SHA256SUMS-native-1.0.0-preview.1.txt)
are unsigned. [Check the ZIP](native/README.md#download-and-verify), extract it
to a new folder and run `clipper-desktop.exe`. Leave your 0.9 installation in place.

## Inside the Rust preview

![Clipper Rust preview showing a checkpoint in the generated Summit Run recording, a list of suggested ranges and the selected clip's timing](docs/media/preview-review.png)

*Quick scan on a [generated driving sequence](native/bench/road.py).
[See the trim and framing controls](https://hatermedia.github.io/clipper/#demo).*

1. Open a video or folder in **Review**. Choose **Quick scan** and click
   **Find highlights**. Select a row to inspect a paused frame.
2. Press **Space** to play, **K** to change Keep, or **T** to trim the
   range around the detected peak. Use **New cut** for any other moment.
3. Press **Ctrl+E**. Choose the current clip or all kept clips, preview the
   framing and check the audio. **All audio tracks** can include private
   voice chat. Player mute does not mute the exported file.

**Lossless cut** uses stream copy and may include footage from an earlier
keyframe. Check both ends. Use H.264 or HEVC for more precise timing. A
separate subtitle file can still contain speech from an excluded track.

The preview stores its library, settings and downloads in
`%LOCALAPPDATA%\Clipper\Native`. It can reuse compatible 0.9 assets
read-only. **Import 0.9 library...** explicitly copies reviews. Changes in
one edition do not sync to the other.

### AMD and other hardware

For Radeon, try **AI processor > Vulkan** and **Export > Encoder > AMD AMF**.
Use **Hardware > Test hardware** to check H.264 and HEVC separately. Automatic
encoding tries working AMF, NVENC and Intel Quick Sync encoders in that order.
The CPU path is available if acceleration fails.

The development machine has an RTX 3080. Vulkan, CUDA, NVENC and CPU
fallback were exercised there. **Physical Radeon and Intel GPUs remain
untested.** A working Vulkan run on NVIDIA cannot establish Radeon performance.

### Optional AI

The preview offers **Qwen3.5 4B** for AI director and **Whisper small
multilingual** for transcription. Both are optional downloads. See the
[comparison](docs/AI_STACK_AUDIT.md) for actual sample sizes, errors,
timings, memory requirements, license terms and reproduction commands.
The tests cover a limited set of banners and speech samples.

## Stable 0.9.13

The installer includes FFmpeg, Whisper `base.en`, RapidOCR and YAMNet.
**Detect highlights** requires vision setup. Clipper can download its own
llama.cpp runtime (749 MB) and one model (2.05 to 7.56 GB). Ollama is optional.
For CUDA on Windows, use NVIDIA driver 551.61 or newer. See the
[installation guide](docs/INSTALL_0.9.md), [model licenses and setup](docs/AI_MODELS.md),
[0.9 workflow](docs/WORKFLOW_0.9.md) and [release notes](docs/RELEASE_NOTES_v0.9.13.md).

## Privacy

Managed processing runs locally. Setup and update checks contact external
services. **0.9** can send frames, HUD crops, transcripts and audio samples
to a configured server. With its server field empty, the Python web UI
uses the configured Ollama endpoint or an installed Clipper model,
depending on the model ID. Plain HTTP is unencrypted.
**Rust preview** limits its Local server connection to this PC and sends
sampled frames and focus text. A server can log or forward what it receives.

Treat scans, exports and logs as private. Remove filenames, paths,
transcripts and identifying details before
[reporting a problem](https://github.com/hatermedia/clipper/issues).

## Development

The Rust workspace lives in [`native/`](native/). Run from the repository root:

```powershell
cargo run --locked --bin clipper-desktop
cargo run --locked --no-default-features --bin clipper -- --help
cargo test --locked --workspace
```

[Native setup and CLI](native/README.md) ·
[Windows packaging](packaging/native/BUILD.md) ·
[Media source coverage](packaging/native/MEDIA_SOURCES.txt)

The Python edition remains in [`src/clipper/`](src/clipper/). The source on
`main` has changes since the 0.9.13 binaries. See the
[Python desktop, CLI and web setup](docs/INSTALL_0.9.md#build-from-source)
and [Docker instructions](docs/INSTALL_0.9.md#web-ui-and-docker).

Clipper code is [MIT licensed](LICENSE). Third-party software, models and
recordings have their own terms. See the [installed edition notices](THIRD_PARTY_NOTICES.txt)
and [preview notices](packaging/native/THIRD_PARTY.txt).
