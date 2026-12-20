# Local AI models in Clipper 0.9

This page covers the [installed Python edition](INSTALL_0.9.md). For the Rust preview, see
the [native guide](../native/README.md) and [AI comparison](AI_STACK_AUDIT.md).

The managed setup runs locally. It uses a pinned llama.cpp
runtime that Clipper downloads on demand. There is no system install and no
background daemon. The app's AI model picker contains downloadable model tiers and
explicitly connected OpenAI-compatible local servers.

## Runtime

The managed runtime is llama.cpp release `b12776`, built for Windows x64 with
CUDA 12.4. It is downloaded to:

```text
%LOCALAPPDATA%\Clipper\ai-runtime\llama-b12776
```

Downloads:

| File | Size |
| --- | ---: |
| `llama-cuda.zip` | 357,982,680 bytes |
| `cudart.zip` | 391,443,627 bytes |
| **Total download** | **749,426,307 bytes (749 MB, 715 MiB)** |
| **Installed size** | **about 1.41 GB (1.31 GiB)** |

The runtime archive does not include the Microsoft Visual C++ runtime. The
packaged 0.9 app ships those DLLs and tries to copy `msvcp140.dll`,
`vcruntime140.dll`, `vcruntime140_1.dll` and related files beside
`llama-server.exe`. If the server reports a missing DLL, see the
[runtime troubleshooting steps](INSTALL_0.9.md#troubleshooting).

The runtime also includes its own CUDA user-mode DLLs. The CUDA Toolkit is not
required. An NVIDIA Windows driver version 551.61 or newer is required for the
CUDA 12.4 build; current drivers are recommended.

## Model tiers

Models are stored under `%LOCALAPPDATA%\Clipper\ai-models\<model-id>` and
survive app upgrades.

| Tier | Model | Download / installed | Planning target | Audio |
| --- | --- | ---: | ---: | --- |
| Lite | LFM3-Omni-2B | 2,049,471,328 bytes (2.05 GB, 1.91 GiB) | about 4 GB | native |
| Standard | MiniCPM-o 4.5 (vision) | 6,121,827,584 bytes (6.12 GB, 5.70 GiB) | about 8.5 GB | via LFM3 ears |
| Google | Gemma 4 12B (vision) | 7,556,499,296 bytes (7.56 GB, 7.04 GiB) | about 10.5 GB | via LFM3 ears |

With audio ears enabled, the **Standard** and **Google** tiers use a separate
Lite LFM3 model for audio. The Lite tier reuses the same model for both tasks.

### Actual VRAM use

The planning targets come from the model manifests. Actual GPU memory use
depends on context size, the vision projector,
driver, desktop composition, and other GPU apps.

Measured on the Clipper test machine (RTX 3080 10 GB, NVIDIA driver 610.88,
Windows, 8192 context for LFM3 and 4096 for the larger models), model load was
approximately:

| Model | Measured above idle | Total GPU use including desktop |
| --- | ---: | ---: |
| LFM3-Omni-2B | 2.9 GiB | about 4.4 GiB |
| MiniCPM-o 4.5 | 6.4 GiB | about 7.8 GiB |
| Gemma 4 12B | 7.8 GiB | about 9.3 GiB |

If the LFM3 audio ears run at the same time as a different vision model, add
about 2.9 GiB. Direct dual residency on the 10 GB test card peaked at
**9,733 MiB of 10,240 MiB**, leaving only about 0.5 GiB. Clipper therefore
serializes the two models when they do not fit with 1 GB of headroom, so a
10 GB card loads vision, unloads it for the ears pass, then reloads it for the
final edit. With the guard, a real 35-second scan peaked at **7,396 MiB** and
only one `llama-server` was resident. This is slower but avoids running on only
a few hundred MiB of free VRAM. On 8 GB or less, Lite is the safe choice.

### Live VRAM availability

Total capacity is not treated as free capacity. Immediately before each model
start, and again between the vision, ears, and final-edit stages, Clipper asks
the selected NVIDIA GPU for:

- GPU index and name.
- Total VRAM.
- Used VRAM.
- Free VRAM.

The query respects `CUDA_VISIBLE_DEVICES`, so it follows the GPU that the
llama.cpp child process will use. The decision uses measured incremental model
allocations, not downloaded file sizes:

| Model | Expected additional allocation |
| --- | ---: |
| LFM3-Omni-2B | 3,000 MiB |
| MiniCPM-o 4.5 | 6,600 MiB |
| Gemma 4 12B | 8,100 MiB |

A 1,024 MiB reserve is added to every decision. On a clean 10 GB desktop,
Clipper measured about 9,140 MiB free; both models need 9,600 MiB plus the
reserve, so it serializes. With a 3,072 MiB external CUDA allocation, free
memory was 6,037 MiB: MiniCPM alone did not fit and was refused with a clear
message, while LFM3 alone loaded and completed the scan. Games, OBS, browsers,
and other GPU workloads therefore change the decision while Clipper is running.

If telemetry is unavailable or returns invalid data, Clipper does not assume
that memory is available. It uses sequential inference and conservative checks,
and reports that live availability could not be verified. If a start still
hits CUDA out-of-memory, Clipper stops the failed process, waits for its
allocation to be released, retries once, and then reports the actual error.
There is no unbounded retry loop.

Practical minimum and recommended VRAM:

- Lite: 4 GB minimum, 6 GB recommended.
- Standard: 8.5 GB minimum, 10 GB recommended.
- Google: 10 GB works with little headroom, 12 GB recommended.

The Audio ears setting can be turned off to save the extra model. If the
selected vision model is LFM3, the same model handles vision and audio and no
second copy is used.

## Disk space

The app, runtime, and models are separate:

- Clipper 0.9.13 installer download: about 385 MiB.
- Installed app: about 1.05 GB (1.0 GiB), including the bundled Whisper model.
- llama.cpp runtime: 749 MB download, about 1.41 GB installed.
- Models: see the table above.

Approximate total disk use after setup:

| Configuration | Approx. total |
| --- | ---: |
| App + runtime + Lite only | 4.5 GB (4.2 GiB) |
| App + runtime + Standard + LFM3 ears | 10.6 GB (9.9 GiB) |
| App + runtime + Google + LFM3 ears | 12.1 GB (11.2 GiB) |

Leave extra space for the analysis proxy, temporary audio, preview frames, and
exports. A long source video can need several gigabytes of working space even
when the models are already installed.

Windows and apps may display disk sizes in GiB while labeling them GB. The byte
counts in this document are the source of truth.

## Setup flow

1. Open the **AI model** dropdown in the Local AI director panel.
2. Choose a managed tier or **Connect local server...**.
3. Click **Download** for a managed tier. Clipper installs the runtime first,
   then the model, with progress shown in the panel.
4. Wait for the model to report ready, then start a scan.

Downloads are pinned by size and SHA-256. Partial downloads are kept as `.part`
files and resume when possible. Installed 0.9 copies for the same Windows user
share models and the runtime. The Rust preview can reuse compatible files
read-only and keeps its own downloads in a separate profile.

## Audio ears

For each candidate clip the ears pass:

1. Slices the 16 kHz WAV into 5-second chunks (2.5-second steps).
2. Asks LFM3 for `speech`, `tone`, `laughter`, `shouting`, `sound`, and `proof`.
3. Cross-checks the heard words against Whisper's transcript.
4. Trusts a reaction only when the words overlap or the acoustic energy agrees.
5. Uses the best trusted chunk to boost confidence and tighten the clip.

The ears pass never invents a candidate and never deletes a HUD-verified clip.

In the current Python source, acoustic energy can support a laugh or a
shout. Clipper retains a quote only if the audio model and Whisper share
at least two content words and at least a quarter of the audio model's
content words match. Check the wording against the recording. This check
does not establish who spoke or guarantee a verbatim quote.

## Local server

The AI model picker also offers **Connect local server...**. It accepts an
OpenAI-compatible base URL, reads `/v1/models`, and lets the user explicitly
choose which model to add. The URL and selected models are saved for future
launches. The model must support vision input and JSON responses for the
Director. No API key is sent. Use a server you trust: it can receive frames,
HUD crops, transcripts and audio samples. Plain HTTP is unencrypted. Check
the server's address, logging and upstream connections before connecting.

Use the base URL, for example `http://127.0.0.1:1234`. Clipper appends
`/v1/models` and `/v1/chat/completions`. A server that requires an API key is
not currently supported by this connection flow.

## Ollama

Ollama is **not required** for the managed setup. Clipper does not install it
and the normal picker does not list Ollama models. It remains an optional
alternative backend for the CLI and existing configurations, and for models
that need Ollama-specific audio support. The normal first-run path is the
downloadable llama.cpp runtime plus one of the three model tiers.

## Low-power mode

Low-power mode keeps only one model resident at a time when the selected vision
model and the audio ears are different. It unloads the vision model before the
ears pass, then reloads it for the final edit, and releases both models when the
video finishes. This is significantly slower because every video pays the model
load cost again. If both roles use the same model, no swap is needed. The mode
also lowers analysis threads and proxy resolution.

Clipper also performs the same one-at-a-time swap automatically when live free
VRAM cannot fit the vision and ears targets with 1 GB of headroom, even when
Low-power mode is off. Low-power mode forces the swap and adds the lower
thread/proxy/priority preset.

## Model sources

- LFM3-Omni-2B: Ollama registry blobs,
  [LFM Open License v1.0](https://huggingface.co/LiquidAI/LFM3-Omni-2B/blob/481be81f08f3a8f6bec402b3f413a8f07fa9f660/LICENSE).
  Review the commercial-use conditions in section 5, including the
  US$10 million annual revenue threshold.
- MiniCPM-o 4.5: `openbmb/MiniCPM-o-4_5-gguf`, Apache-2.0.
- Gemma 4 12B: Ollama registry blobs,
  [Apache-2.0](https://ai.google.dev/gemma/docs/gemma_4_license).
  Earlier releases display an outdated link to the general Gemma terms.
- Qwen2.5-VL 7B: `ggml-org/Qwen2.5-VL-7B-Instruct-GGUF`, Apache-2.0.

Every download is pinned by size and SHA-256. Runtime archives are pinned to
llama.cpp release `b12776`.

## Evidence and local storage

The 0.9 director records the evidence behind each clip: model id, confidence,
transcript lines, HUD lines, audio and motion signals, reviewed windows, and the
final edit confirmation. The desktop evidence panel reads that record. The clip
library stores the same local evidence with notes, tags, and export history in
`%LOCALAPPDATA%\Clipper\library`. Treat this folder and diagnostic logs as
private. Managed analysis runs on this machine. A separate server you configure
can log or forward data.

## Troubleshooting

- **Runtime download fails:** check internet, VPN/proxy, firewall, and free
  disk. Retry; partial files resume when possible. The runtime is about
  1.41 GB installed.
- **Model download fails:** check free disk and retry. Model folders can be
  removed and downloaded again.
- **Model does not start:** open
  `%LOCALAPPDATA%\Clipper\ai-models\<model-id>\server.log`. Check the NVIDIA
  driver, free VRAM, and other GPU apps.
- **Out of VRAM:** Clipper checks live free memory and automatically serializes
  the Standard/Google vision model and LFM3 ears when they do not fit with
  headroom. If telemetry is unavailable, it serializes conservatively. If a
  scan still runs out of memory, close games and GPU-heavy apps, use Lite, or
  enable Low-power mode for the lower thread/proxy preset.
- **No CUDA device:** the runtime can fall back to the CPU, but it is much
  slower. NVIDIA/CUDA is the recommended path.
- **Local server fails:** confirm the base URL, `/v1/models`, and that the
  model accepts images and returns JSON. No API key is sent.
- **Audio ears fail:** the ears pass needs LFM3-Omni-2B. Download it from the
  Audio ears row or turn audio ears off.

## Still open

- MiniCPM-o 4.5 native audio needs `llama.cpp-omni`; upstream llama.cpp cannot
  load its audio projector.
- Gemma 4 12B native audio works through Ollama's OpenAI endpoint, not
  llama.cpp; the current tier uses LFM3 ears instead.
- Qwen2.5-VL 7B GGUF produced good clips but was much slower than Ollama on
  the test machine. It is not offered in the 0.9 picker.
