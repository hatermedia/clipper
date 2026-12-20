# Clipper for Windows: Rust preview

The **1.0.0-preview.1** desktop and CLI share a Rust engine. This is an
**unsigned Windows x64 preview** with a separate profile. You can try it
alongside the [stable 0.9.13 installer](https://github.com/hatermedia/clipper/releases/tag/v0.9.13).
Stay on 0.9 for the signed update channel, bundled media tools, RapidOCR
and YAMNet. The preview has no installer or automatic updater.

## Download and verify

[Download the Windows x64 ZIP, 9.8 MB](https://github.com/hatermedia/clipper/releases/download/native-1.0.0-preview.1/clipper-1.0.0-preview.1-windows-x64.zip) ·
[SHA-256 checksums](https://github.com/hatermedia/clipper/releases/download/native-1.0.0-preview.1/SHA256SUMS-native-1.0.0-preview.1.txt) ·
[Release notes](https://github.com/hatermedia/clipper/releases/tag/native-1.0.0-preview.1)

Open PowerShell in the download folder. Check the ZIP **before extracting it**:

```powershell
(Get-FileHash -Algorithm SHA256 .\clipper-1.0.0-preview.1-windows-x64.zip).Hash
```

The app ZIP published for [commit `03efdd8`](https://github.com/hatermedia/clipper/tree/03efdd8a38b1e20b2395f80bcdfec00ccedb69e4)
has this SHA-256:

```text
6f87b19f816f59db979b507eea5c9a982c259d98694d52b3b596c325ec9b6504
```

Compare all 64 characters, ignoring case. Stop if they differ. Both the ZIP
and the checksum list are unsigned. A match checks the bytes against your
reference; it cannot establish the publisher's identity.

You only need the app ZIP to start. The optional
[media source snapshots](https://github.com/hatermedia/clipper/releases/download/native-1.0.0-preview.1/clipper-1.0.0-preview.1-media-sources.zip)
cover FFmpeg, x264 and x265. They omit other libraries and the vendor build
environment. For a local build of Clipper, see [From source](#from-source).

## First clip

1. Extract the entire app ZIP to **a new folder**. Leave any existing
   0.9 installation in place.
2. Start `clipper-desktop.exe`. If prompted, select **Set up FFmpeg**.
   This downloads about 119 MB from the [Windows build provider](https://github.com/GyanD/codexffmpeg/releases/tag/9.1).
   You can also use a trusted `ffmpeg.exe` and `ffprobe.exe` pair already
   installed with 0.9, on `PATH`, or in the absolute folder named by
   `CLIPPER_FFMPEG_DIR`. The preview ZIP contains no FFmpeg binaries.
3. Drop a finished recording or folder onto **Review**. Choose **Quick scan**
   and **Find highlights**. Quick scan measures changes in sound and motion
   locally. It works without any AI downloads. A quiet recording may have
   no picks. **New cut** lets you select a moment yourself.
4. Select a row to see the peak. Press **Space** to play from the beginning
   of the cut. Check the evidence in the **Clip** tab, add a note or tags, and
   press **K** to change whether the clip is kept. The search box looks
   through filenames, reasons, evidence, notes, tags and visible speech.
5. Press **T** to trim. Enter source times or use **I** and **O** while
   editing. Choose **Play range** before **Save trim**. A detected clip must
   include its original peak. **Reset range** restores the original bounds. Use
   **New cut** for a different event. Trimming does not rerun speech or
   generate new camera samples outside the original selection.
6. Press **Ctrl+E**, choose a destination and check the clip count, format
   and audio. **All kept** includes kept rows hidden by the current filter.
   Check the exported video and any subtitles before sharing.

**Audio privacy:** The default export includes **all audio tracks**, which
can include a microphone or private chat. Normal playback previews the
track chosen for scanning. In Export, choose one track to hear and save
just that stream, or **No audio** for a silent video. The volume slider and
playback mute affect only the player. A missing selection never switches
to a different track. For imported reviews, Clipper checks the original
file at export because 0.9 did not store a stream count. **Save .srt
subtitles** uses the scan transcript, even if you exclude that audio.
Changing the export audio selection clears the subtitle option.

### Shortcuts

| Keys | Action |
| --- | --- |
| Ctrl+O / Ctrl+Shift+O | Open recordings / a folder |
| Ctrl+Enter / Ctrl+F | Start a scan / search |
| Up / Down | Select the previous / next clip |
| Space / Left / Right | Play or pause / seek five seconds |
| L / F | Loop / expand the viewer |
| T / I / O | Edit a range / set its start / set its end |
| K / Ctrl+S | Toggle Keep / save review changes |
| Ctrl+E / F1 / Esc | Show export settings / open Help / return or cancel an edit |

## Choose a scan

| Mode | What it examines | Setup |
| --- | --- | --- |
| Quick scan | Audio and motion peaks | FFmpeg only |
| AI director | Six sampled frames per window, with local signal measurements | A managed llama.cpp runtime and vision model |
| Local server | Sampled frames and your focus text sent to software on this PC | A compatible loopback vision server and model ID |

**AI director** starts with Qwen3.5 4B (3.41 GB). Qwen3.5 2B uses less
memory. See the [model comparison, licenses and limitations](../docs/AI_STACK_AUDIT.md)
before installing a model. Results are suggestions. Short events can fall
between frames, and a model can misread a banner. Normal scans sample
selectively on long recordings. **Review the full timeline** uses overlapping
windows across the recording and takes longer. It still samples six frames
per window. A failed AI scan reports the problem; select Quick scan yourself
if you want to proceed without AI.

- **Transcribe speech** uses whisper.cpp on CPU. Small multilingual is the
  default speech model. Language starts at `en`; choose `auto` or a supported
  language code for other languages. Base English requires `en`. A spoken
  phrase in **Focus** can help find matching lines. The review stores lines
  associated with selected clips, so it is not a full transcription service.
- **Review reactions with LFM3** checks short audio samples around existing
  picks. It requires a separate model unless LFM3 is already installed.
  Clipper releases a different managed vision model before this step. The
  LFM Open License includes commercial restrictions.
- **Local server** supports HTTP on `127.0.0.1`, `localhost` or `[::1]`,
  optionally ending in `/v1`. Choose **List models** or enter the model ID.
  The server must handle images and JSON responses. Clipper sends sampled
  images and your focus text to the chosen server. It may log or forward
  them. Check its settings before using private footage. Managed speech
  and reaction analysis remain separate. Ollama is optional.
- Choose the analysis track in **Advanced settings**. **Limit CPU threads**
  reduces supported analysis work to two threads. **Game Guard** checks
  process names, waits before starting queued work, and can interrupt AI
  review and unload managed models during a game. It cannot unload another
  application's models. Recognition is incomplete.

## AMD, NVIDIA, Intel and CPU

There are two separate settings:

1. **Scan > AI processor** controls managed AI inference. For Radeon, use a
   current driver, choose **Vulkan** and review the setup list. The Vulkan
   runtime is about 39 MB. On a fresh profile Automatic proposes Vulkan.
   With existing runtimes it tries installed CUDA first, then Vulkan, then
   CPU. Choose Vulkan explicitly if an older NVIDIA runtime is still present.
   The engine checks free GPU memory before launch. If GPU startup fails it
   can retry on CPU, which can be much slower. Check the actual scan backend
   and warnings.
2. **Export > Encoder** controls compression. **Hardware > Test hardware**
   encodes three frames for each available driver and codec. H.264 and
   HEVC can give different results. Automatic prefers a working AMD AMF,
   then NVIDIA NVENC, then Intel Quick Sync encoder for the selected codec.
   A failed GPU encode retries on CPU. **Lossless cut** bypasses encoders.

The hardware page also lists devices from installed AI runtimes. **Found**
indicates files are present. **Verify...** checks hashes and offers repair.
Setup contacts the component distributors. Optional runtimes may need the
[Microsoft Visual C++ x64 Redistributable](https://aka.ms/vc14/vc_redist.x64.exe).
Testing covered Vulkan and CUDA on an RTX 3080, NVENC, and CPU fallback.
**Physical Radeon and Intel GPU operation remains unverified.**

## Cuts and output

**Lossless cut** copies the original video stream and selected audio streams
into a file with the source extension. It can start at an earlier keyframe,
including footage and sound outside your selection. **Activity details**
and the CLI report the actual duration. A difference of more than half a
second triggers a warning. Check both ends even if there is no warning.
Use a precise cut to avoid including earlier footage or to write subtitles.
All precise formats use MP4 and encode included audio to AAC.

Picture and sound can start at different times. Clipper uses the recording
clock for analysis, playback and precise cuts:

- If a microphone starts late, the track starts with silence. If sound
  comes first, playback and precise cuts show black until the first picture.
  When paused in this opening, **Before the first picture** shows when
  video starts. Extend the cut past that time to save it. `probe` reports
  the start in seconds as `video_start`.
- A lossless cut cannot insert black frames or silence. If a selected
  track has no packets in the cut, the container may leave that track out.
  Clipper rejects a result with the wrong track count. Choose a precise
  format to keep the timing, or **No audio** to omit every track.

| CLI format | Output |
| --- | --- |
| `copy` | Lossless cut (default) |
| `h264`, `hevc` | Source size |
| `vertical`, `vertical-hevc` | 1080 x 1920 |
| `square` | 1080 x 1080, H.264 |
| `landscape` | 1920 x 1080, H.264 |

For a resized format, compare **Original** and **Export** in the viewer.
**Follow action** tracks horizontal movement and centers manual cuts.
Choose a fixed crop or **Fit full frame** to keep a HUD in view. The preview
shows framing; final pixel rounding, compression and audio encoding can differ.
The viewer accounts for rotation and non-square pixels. `probe` reports
the coded width and height and the separate `rotation_degrees` value.
Stream copy can preserve the display rotation. Precise formats apply it
to the picture, and resized formats use square pixels.

Clipper disables automatic copying of source tags and chapters. This cannot
anonymize the recording. Check the picture, sound, filename, file properties
and any subtitles before sharing.

Filenames default to `{source}_{index}_{start}`. Other fields are `{end}`,
`{peak}`, `{duration}`, `{score}`, `{tag}` (first tag), `{date}` (export date
in UTC), `{game}` (parent folder) and `{preset}`. Existing files get a numeric
suffix. Stopping a batch leaves completed files in place. If Clipper reports
that the library could not be updated, check the destination before retrying.

## Library, queue and privacy

Portable refers to the executables. By default the preview stores settings,
downloads, queue and scans under `%LOCALAPPDATA%\Clipper\Native`. Set
`CLIPPER_NATIVE_HOME` to another absolute folder **before launch** to
isolate a profile. The override disables automatic model sharing unless
`CLIPPER_SHARED_HOME` also points to the 0.9 data folder.

- The preview can read compatible installed models and the CUDA runtime.
  **Library > Import 0.9 library...** copies reviews from
  `%LOCALAPPDATA%\Clipper\library\library.json`. It skips reviews already
  active or archived. Changes do not sync between editions.
- **Archive** hides a scan; enable **Archived** to restore it. Recordings
  and exported files stay in place. If a recording moved, **Locate original**
  checks available file metadata and saves a separate review. Confirm you
  selected the right file; size, resolution and duration cannot prove identity.
- **Queue** runs one scan at a time while the app is open. A watched folder
  ignores its initial contents and waits for a new or changed file's size
  and modification time to stay stable for at least 15 seconds. Keep the
  export directory separate from watched recordings. Pausing stops new jobs
  and folder checks; the current job can finish. Clearing finished jobs leaves
  their scans in Library.
- Close the app before backing up the profile. It contains private filenames,
  paths, notes, focus text and possibly transcripts. Treat CLI output and
  diagnostics as private too. Redact these details before
  [reporting a problem](https://github.com/hatermedia/clipper/issues).

## PowerShell examples

Run from the extracted folder. Use the explicit `.exe` path to distinguish
this CLI from a Python installation. Replace the example paths with yours.
Progress goes to stderr and results are JSON on stdout. Check the process
exit code and any `warnings`, `errors` or `history_error` before continuing.

```powershell
.\clipper.exe --help
.\clipper.exe models
.\clipper.exe setup --ffmpeg
.\clipper.exe doctor
.\clipper.exe probe "D:\Recordings\round.mkv"
.\clipper.exe scan "D:\Recordings\round.mkv" --track 1 --before 4 --after 3
.\clipper.exe library
.\clipper.exe cut "D:\Recordings\round.mkv" --start 22 --end 29 --format vertical --hardware amf --audio-track 1 -o "D:\Clips"
```

For a saved review, copy its ID from `library`. Read the current revision
before editing. Clip numbers and command-line track numbers start at 1.
`settings.track` in the saved JSON is zero-based.

```powershell
$id = 'replace-with-scan-id'
$review = .\clipper.exe library $id | ConvertFrom-Json
.\clipper.exe edit $id --revision $review.revision --clip 1 --keep true --tags finish
.\clipper.exe export $id --clip 1 --format h264 --mute -o "D:\Clips"
.\clipper-desktop.exe --scan-id $id
```

Optional AI setup and a scan without library writes:

```powershell
.\clipper.exe setup --model qwen --compute vulkan
.\clipper.exe setup --model qwen --compute vulkan --verify
.\clipper.exe scan "D:\Recordings\round.mkv" --mode director --compute vulkan --no-library
```

## From source

From the repository root, use `cargo run --locked --bin clipper-desktop`
or `cargo run --locked --no-default-features --bin clipper -- --help`.
Run `cargo test --locked --workspace` with `CLIPPER_MEDIA_TESTS=1` to
require real FFmpeg tests. See [Windows packaging and verification](../packaging/native/BUILD.md)
and the [scope of the media source snapshots](../packaging/native/MEDIA_SOURCES.txt).
