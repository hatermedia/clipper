**Unsigned Windows x64 preview.** Try the Rust desktop app and CLI alongside
[stable 0.9.13](https://github.com/hatermedia/clipper/releases/tag/v0.9.13).
Keep the installed edition for its signed updates, bundled media tools, HUD
text recognition and audio tagging. This preview has its own library and no
installer or automatic updater.

## Make a first cut

1. Download `clipper-1.0.0-preview.1-windows-x64.zip`. Check its SHA-256
   against a trusted copy of `SHA256SUMS-native-1.0.0-preview.1.txt` before
   extracting it. Both the app and the checksums are unsigned. Matching
   checksums alone cannot establish who published a file.
2. Extract the whole ZIP to a new folder and start `clipper-desktop.exe`.
   Use an existing FFmpeg and ffprobe pair or choose **Set up FFmpeg**
   (119 MB from the vendor). The ZIP contains no FFmpeg binaries or models.
3. Drop a recording into **Review** and choose **Quick scan**. It finds
   sound and motion peaks without a model. Play a suggestion with **Space**,
   trim with **T**, or use **New cut** to pick your own moment.
4. Press **Ctrl+E** to compare framing and choose the audio. **All audio
   tracks** can include your microphone or private chat. Player mute only
   affects playback. Check any separate subtitles before sharing.
5. Choose H.264 or HEVC for precise timing. **Lossless cut** can include
   earlier footage and sound from the preceding keyframe. Review both ends.

## Hardware and optional AI

For Radeon, select **Vulkan** for AI and test **AMD AMF** for export.
**Hardware > Test hardware** probes H.264 and HEVC separately. NVIDIA NVENC,
Intel Quick Sync and CPU encoding are also available. Testing covered Vulkan,
CUDA and NVENC on an RTX 3080, plus CPU fallback. **Physical Radeon and
Intel GPUs remain untested.**

AI director starts with Qwen3.5 4B. Speech uses Whisper small multilingual
by default. Both are optional downloads. Managed analysis runs locally.
Local server mode sends frames and focus text to software on this computer
that could log or forward them.

Settings, downloads and scans live in `%LOCALAPPDATA%\Clipper\Native`.
The preview can read compatible 0.9 components. Importing a 0.9 library
copies reviews once; changes do not sync between editions.

`clipper-1.0.0-preview.1-media-sources.zip` contains **partial reference
sources** for FFmpeg, x264 and x265. It omits other libraries and the
vendor build environment. You do not need it to run Clipper.

[Preview guide and CLI](https://github.com/hatermedia/clipper/blob/main/native/README.md) ·
[Walkthrough](https://hatermedia.github.io/clipper/#demo) ·
[AI comparison](https://github.com/hatermedia/clipper/blob/main/docs/AI_STACK_AUDIT.md) ·
[Report a problem](https://github.com/hatermedia/clipper/issues/new/choose)

Reports are public. Leave out footage, filenames, paths, transcripts,
raw logs and scan JSON.
