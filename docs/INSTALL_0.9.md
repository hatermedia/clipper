# Clipper 0.9 for Windows

This guide covers the **stable 0.9.13 desktop app**. For the unsigned Rust
preview with Quick scan and a standalone CLI, use the
[preview guide](../native/README.md).

The desktop app uses a vision model, speech, on-screen text, and sound to
suggest highlights. Open a recording, review the suggestions and export the
ones you want. Managed analysis runs locally. If you configure a separate
server, review [what it receives](#privacy) before scanning.

## Install

**Windows 10/11 installer (recommended):** [Download ClipperSetup-0.9.13.exe](https://github.com/hatermedia/clipper/releases/download/v0.9.13/ClipperSetup-0.9.13.exe)

- Per-user install, no admin prompt
- Installs to `%LOCALAPPDATA%\Programs\Clipper`
- Desktop and Start Menu shortcuts
- Built-in SHA-256 verified updates
- Uninstall removes the app and settings, not your footage, exports, models, or
  runtime

The installer is 404 MB (385 MiB). It includes FFmpeg, Whisper `base.en`, RapidOCR,
YAMNet, and the runtime they need. The installed app is about 1.05 GB (1.0 GiB),
including the 145 MB Whisper model. The installer is compressed per file, so an
upgrade does not wait behind one solid compression block.

0.9.13 is a **compact successor** to 0.9.12. An install of exactly 0.9.12 that
uses the provisioned stable launcher can update from the signed compact payload
instead of the full installer; every other install keeps using the full
installer. The [release checksums](https://github.com/hatermedia/clipper/releases/tag/v0.9.13)
are signed with the pinned release key. The installer does not carry a Windows
publisher signature.

A multi-gigabyte vision model is **not** bundled. Clipper downloads its own
llama.cpp runtime and a model only when you ask for them from the AI panel:

- Lite: LFM3-Omni-2B, 2.05 GB download / 1.91 GiB on disk
- Standard: MiniCPM-o 4.5, 6.12 GB download / 5.70 GiB on disk
- Google: Gemma 4 12B, 7.56 GB download / 7.04 GiB on disk

The llama.cpp runtime is a separate download of 749 MB (715 MiB), and about
1.41 GB (1.31 GiB) when installed. Runtime and models live under
`%LOCALAPPDATA%\Clipper` and survive app upgrades.

Running a newer installer over an older install reuses the same per-user folder
and overwrites it in place. It does not create a second Clipper installation.

Prefer a portable copy? [Download the 0.9.13 ZIP](https://github.com/hatermedia/clipper/releases/download/v0.9.13/clipper-0.9.13-windows-x64-native.zip)
and run `Clipper.exe`. Both packages include `BUILD_INFO.txt` with the version,
full build commit, build date, platform, and tool versions; `Clipper.exe`
reports 0.9.13 file and product versions in Windows Explorer.

Both the installer and the portable zip ship the graphical Clipper.exe only.
The `clipper` command line described in
[0.9 workflow](WORKFLOW_0.9.md) comes from installing the Python
package from source; it is not included in either Windows package.

### Requirements

- Windows 10 or Windows 11, 64-bit
- About 1 GB free disk for the app before AI setup
- Internet access for the first AI runtime/model download and update checks
- The installer runs per user and includes Python, FFmpeg and the Microsoft
  Visual C++ runtime files. Ollama and the CUDA Toolkit are optional.

An NVIDIA GPU is optional but recommended. The managed llama.cpp runtime is a
CUDA 12.4 build and needs an NVIDIA Windows driver version 551.61 or newer. No
CUDA Toolkit is needed. The runtime includes its own CUDA user-mode DLLs.
NVENC/NVDEC are used when the driver and GPU support them; otherwise FFmpeg uses
CPU encoding. The downloadable 0.9 AI runtime and accelerated encoding path
target NVIDIA. The [Rust preview](../native/README.md#amd-nvidia-intel-and-cpu)
adds Vulkan for AI, AMD AMF and Intel Quick Sync for encoding.

CPU-only AI is supported as a fallback and is much slower. OpenCV motion
scoring and audio analysis already run on the CPU; the GPU is used for
decode/encode and the AI models.

Approximate total disk use after setup:

- Lite only: about 4.5 GB (4.2 GiB)
- Standard plus LFM3 audio ears: about 10.6 GB (9.9 GiB)
- Google plus LFM3 audio ears: about 12.1 GB (11.2 GiB)

Leave extra space for the analysis proxy, temporary audio, preview frames, and
exports. Long source videos can need several gigabytes of working space.

## What it does

- **Padding and merging** - Clipper can add time around a detected event and
  merge nearby suggestions. Check the start and end in the player.
- **Flat highlight list** - every clip is one row with its source video, time
  range, score, and grounded reason. No nested video groups.
- **Inline preview player** - selecting a row shows its peak frame and stays
  paused. Play, pause, seek, and -5s/+5s controls are in the preview panel. A
  single click never starts playback; double-click is a shortcut to play.
- **AI director** - Detect highlights requires a vision model. Use a managed
  download or explicitly connect to a compatible server.
- **Game Guard** - pauses AI and frees VRAM while a game is running, then
  resumes automatically. It uses a large title map, Unreal Engine process
  detection, and major game-library paths.
- **Lossless cuts** - stream copy keeps the original video and first audio
  track, if present. It can include footage from an earlier keyframe.
  Clipper can retry a failed copy by encoding on CPU. Check both ends and
  any export warnings before posting.
- **GPU + CPU controls** - real NVENC test, balanced thread cap, and a low-power
  preset.

## Workflow features

Clipper 0.9 adds the post-detection workflow:

- **Clip library** - reopen previous scans with your keep decisions,
  notes, tags, evidence, and export history. Stored locally under
  `%LOCALAPPDATA%\Clipper\library`.
- **Creator presets** - YouTube Shorts, TikTok, Reels, square, landscape, H.264,
  HEVC, batch export, and filename templates.
- **Automatic vertical reframe** - action or facecam tracking with a smoothed
  crop path, plus a center fallback.
- **Why this clip?** - transcript, HUD proof, audio signals, reviewed windows,
  and model confidence for every clip.
- **Watch folders and queue** - baseline a folder, queue new recordings, wait for
  idle time or game exit, pause, resume, and recover after a crash.

See the [0.9 workflow](WORKFLOW_0.9.md) for behavior, storage, CLI
examples, and current limitations, or the
[0.9.13 release notes](RELEASE_NOTES_v0.9.13.md) for the release summary.

## First run and local AI

![Stable 0.9.13 at first launch. The AI director needs setup and Detect highlights is disabled.](media/stable-0.9.13.png)

Clipper 0.9 samples frames in short windows, transcribes speech with Whisper
and checks on-screen text and audio. It can miss brief events or misread text.

The AI model is required for Detect highlights, but it is not bundled. To set it
up:

1. Open the **AI model** dropdown in the Local AI director panel.
2. Choose **Lite**, **Standard**, or **Google**. The 0.9.13 picker labels
   these models **Bundled**. The files are downloaded separately.
3. Review the [model licenses](AI_MODELS.md#model-sources) and click
   **Download**. The Google tier in 0.9.13 displays an outdated license link;
   the pinned Gemma 4 weights use Apache-2.0. Clipper installs the
   llama.cpp runtime and the selected model, with progress shown in the panel.
4. Wait for the model to become ready, then click **Detect highlights**.

The picker shows the download size next to each tier. Installed models do not
show a download tag. The runtime and models are stored in:

- `%LOCALAPPDATA%\Clipper\ai-runtime\llama-b12776`
- `%LOCALAPPDATA%\Clipper\ai-models\<model-id>`

Audio ears are optional. Lite can reuse LFM3-Omni-2B for both vision and
audio review. With MiniCPM or Gemma, click **Install** next to **Audio ears**
to download LFM3 separately if needed. Choose **Off** to skip this review.
Whisper transcription and audio tagging are separate. In the published
0.9.13 app, check this choice after a restart or model refresh: it can
re-enable an installed LFM3. The Python source on `main` preserves Off.

The AI model dropdown also offers **Connect local server...**. It accepts an
OpenAI-compatible base URL, reads `/v1/models`, and lets you add exactly one
model. That model must accept image input and return JSON. No API key is sent.
This is optional and works with LM Studio, llama.cpp server, vLLM, Jan, and
similar local endpoints. Only `http://` and `https://` URLs are accepted. If the
server is not on this PC or your local network, Clipper warns you before using
it (and says so when the URL is plain HTTP), because frames, HUD crops,
transcripts, and audio clips are sent to that server.

The managed llama.cpp server listens on `127.0.0.1` and uses a random
per-launch API key.

Ollama is not required. Clipper does not download, install, or close it. It
remains an optional alternative backend for the CLI, the web UI, and existing
configurations, if you install it yourself. The normal first-run path is the
managed llama.cpp runtime and one of the three model tiers.

### VRAM guidance

The model picker shows conservative planning targets:

- Lite LFM3: about 4 GB VRAM
- Standard MiniCPM: about 8.5 GB VRAM
- Google Gemma: about 10.5 GB VRAM

These are not exact consumption figures. On the test machine (RTX 3080 10 GB,
driver 610.88, 8192 context for LFM3 and 4096 for the larger models), measured
model load was about 2.9 GiB above idle for LFM3, 6.4 GiB for MiniCPM, and
7.8 GiB for Gemma. Add about 2.9 GiB if LFM3 audio ears run at the same time as
a different vision model.

Clipper checks the selected NVIDIA GPU immediately before each model start and
again between the vision, ears, and final-edit stages. It uses total, used, and
free VRAM, not just the card's advertised capacity, so games, OBS, browser
hardware acceleration, and other GPU workloads affect the decision. The model
decision subtracts the measured model allocation and a 1 GiB reserve from live
free memory. It respects `CUDA_VISIBLE_DEVICES` and follows the GPU that
llama.cpp will use.

On a 10 GB card, Clipper automatically keeps only one model resident when the
selected vision model and LFM3 ears do not fit with 1 GB of headroom. Direct
dual residency on the 10 GB test card peaked at 9,733 MiB of 10,240 MiB, leaving
only about 0.5 GiB, so the guard is enabled for this pair. With a clean desktop,
the live check reports about 9,140 MiB free: 9,600 MiB for both models plus the
1,024 MiB reserve does not fit. It unloads the vision model before the ears
pass and reloads it for the final edit. With the guard, a real 35-second scan
peaked at 7,396 MiB and only one model was resident. This is slower because each
video pays the model load cost again.

If another application is using the GPU, the same rule applies to live free
memory. A 3 GiB external allocation left 6,037 MiB free: MiniCPM alone did not
fit and was refused with a clear message, while LFM3 alone loaded and completed
the scan. If GPU memory telemetry is unavailable, Clipper does not treat the
memory as sufficient; it uses sequential inference and conservative checks. If
a model start still hits CUDA out-of-memory, Clipper stops the failed process,
waits for its allocation to be released, retries once, then reports the error.

Practical minimum and recommended VRAM:

- Lite: 4 GB minimum, 6 GB recommended.
- Standard: 8.5 GB minimum, 10 GB recommended.
- Google: 10 GB works with little headroom, 12 GB recommended.

Low-power mode forces the same one-at-a-time swap and also lowers threads and
proxy resolution. On 8 GB or less, Lite is the safe choice. CPU-only fallback
works but is much slower.

### Low-power mode

Low-power mode is a performance preset, not a separate product:

- 2 CPU threads
- 256 px wide, 2 fps analysis proxy
- Below-normal process priority
- At most one AI model resident at a time when vision and ears differ
- Systems with low or busy VRAM serialize automatically even when this is off

The local AI director still runs. Low-power mode only trades speed for lower
resource use; it never turns highlighting off.

## Game Guard

Game Guard looks at local processes and paths. It covers a large built-in title
list, generic Unreal Engine shipping
processes, and games installed through Steam, Epic, GOG, Riot, EA, Ubisoft, and
Xbox paths. You can add private or missed titles in
`%LOCALAPPDATA%\Clipper\games.json`:

```json
{
  "mygame.exe": "My Game"
}
```

When a known game is running, Clipper pauses the director and releases model
VRAM. It resumes when the game closes.

## Privacy

Clipper is local by default. There are no Clipper accounts or telemetry.
Updates and setup contact GitHub and the model distributors. **Connect local
server...** sends analysis inputs to the endpoint you select. These can include
frames, HUD crops, transcripts and audio samples. The desktop app asks for
confirmation before connecting outside your network. HTTP is unencrypted.
Check where the server stores or forwards requests, including on a local
network. The CLI and web UI use their own server settings.

Treat `%LOCALAPPDATA%\Clipper` and diagnostic logs as private. The library
and queue can contain paths, notes, tags, evidence, transcripts and preview
JPGs. Redact identifying information before reporting problems.

**Before sharing a cut:** 0.9 exports the first audio stream. It might
contain voice chat or a microphone. In the published 0.9.13 app, analysis
can use a different track on a multi-track recording, and cuts can retain
titles, comments and track names. Check the exported file itself, including
its properties and both edges. Lossless cutting can include earlier footage.

**Changes in the current Python source:** analysis and export both select
track 1. Precise cuts preserve leading silence and show black if sound
starts before the first picture. Extend a cut past the first picture to
export it. Clipper disables copying source tags and chapters, checks the
output for video and expected audio, and reports when a failed stream copy
was re-encoded. If the source size has changed, scan the recording again.
These changes are separate from the published 0.9.13 downloads.

The 0.9.13 updater checks the Ed25519 signature on the checksums and the
SHA-256 of the download. The release signature is separate from Windows
publisher verification (see [Publishing](PUBLISHING.md)). Updates require
an explicit **Restart and install**.

## Web UI and Docker

After [installing from source](#build-from-source), `clipper ui` starts a
browser UI on `http://127.0.0.1:8765`. **Detect highlights** sends analysis
samples to the server entered on the page. With no server address, use
an installed Clipper model ID or an Ollama model. Check the Ollama endpoint
(`CLIPPER_OLLAMA_URL`) before scanning. The web UI has no login. Keep it private.

The director chooses cut boundaries. Set a minimum length and a limit per
recording. Under **Advanced tuning**, a merge gap of zero joins only
overlapping or touching cuts. Motion FPS controls sampling for movement
detection. Export uses the first audio track, if present.

- Only requests addressed to `localhost`, `127.0.0.1`, or `[::1]` are served.
  This blocks DNS-rebinding attacks from websites. Add trusted LAN names with
  `CLIPPER_ALLOWED_HOSTS=nas.lan,clipper.home`.
- Cross-site and foreign-origin API calls are refused, and the page loads no
  third-party scripts.
- `CLIPPER_ROOTS` (a path list) restricts which folders the API may browse,
  read, and export to. The Docker image sets it to `/footage:/out`.

```powershell
docker build -t clipper .
docker run --rm -p 127.0.0.1:8765:8765 -v D:\Videos:/footage:ro -v D:\Clips:/out clipper
```

Publish the port on `127.0.0.1` as shown. The image points
`CLIPPER_OLLAMA_URL` at `host.docker.internal:11434` so it can use Ollama on the
host.

## Troubleshooting

The full troubleshooting guide is in `README.txt` inside the installer and in
the portable zip. Common points:

- **SmartScreen warning:** Windows can show an unknown publisher. Check the
  file against the signed checksums on the official release. If you cannot
  verify its origin, stop.
- **AI download fails:** check internet, VPN/proxy, firewall, and free disk.
  Partial downloads resume; runtime and model files are SHA-256 verified.
- **Missing `msvcp140.dll` or `vcruntime140*.dll`:** close Clipper, then
  reinstall from the verified installer or extract the whole portable ZIP
  into a new folder. Keep `_internal` next to `Clipper.exe`. Check that your
  account can write to `%LOCALAPPDATA%\Clipper\ai-runtime\llama-b12776`
  and retry. Clipper tries to copy these files beside `llama-server.exe`
  before startup. If the error persists, use Microsoft's official
  [Visual C++ x64 Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)
  or ask your administrator. Avoid standalone DLL download sites.
- **Model does not start:** check
  `%LOCALAPPDATA%\Clipper\ai-models\<model-id>\server.log`. For CUDA,
  update the NVIDIA driver to 551.61 or newer. Close GPU-heavy apps and
  try Lite or Low-power mode.
- **No supported vision model installed:** download a managed tier or connect
  a local OpenAI-compatible server.
- **Local server fails:** use a base URL such as `http://127.0.0.1:1234`; the
  server must expose `/v1/models` and accept image input with JSON responses.
  Clipper does not send an API key.
- **"Clipper is already running":** only one Clipper window may edit the clip
  library and queue at a time. Switch to the open window. A lock left by a
  crash is cleared automatically.
- **Uninstall:** removes the app and settings, not footage, exports, models, or
  the llama.cpp runtime. Delete `%LOCALAPPDATA%\Clipper\ai-models` and
  `%LOCALAPPDATA%\Clipper\ai-runtime` manually to reclaim that space.

## Build from source

For development only. Check out the stable tag to work from the released code.
Use `main` for later source changes, including the updated web client.

```powershell
git clone https://github.com/hatermedia/clipper.git
cd clipper
git switch --detach v0.9.13
py -m venv .venv
.\.venv\Scripts\pip install -e ".[desktop]"
.\.venv\Scripts\python -m clipper.desktop
```

Packaging scripts and checksums live in `packaging/`. Third-party notices and
license texts are in `THIRD_PARTY_NOTICES.txt`, `packaging/FFMPEG_NOTICE.txt`,
and `packaging/licenses/`.

## License

MIT. See [LICENSE](../LICENSE). You are responsible for the rights to the footage
you process.
