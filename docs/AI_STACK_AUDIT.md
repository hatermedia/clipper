# Local AI comparison for Clipper 1.0.0-preview.1

December 2026 | Windows x64 | [Preview guide](../native/README.md) |
[Installed 0.9 models](AI_MODELS.md)

**Begin with Quick scan.** It needs no model. If you enable AI director,
the preview proposes **Qwen3.5 4B**. If you enable transcription, it proposes
**Whisper small multilingual**. Stable 0.9.13 retains its existing models
and runtime. Its release checksums are signed.

Qwen3.5 4B read more of the tested elimination banners at the correct
position than the other five candidates. Its median warm request took
0.68 to 0.88 seconds on the test GPU. Gemma read more of the small synthetic
text correctly on Vulkan, with warm medians of 5.49 to 6.35 seconds and
higher GPU memory use. On CPU, Qwen3.5 2B was faster and missed more events. For speech,
small multilingual made the fewest word errors on the noisy English sample.
Its CPU run took about three times as long as the English base model.

These are **small, task-specific comparisons**. They measure text reading,
event filtering, placement and word errors. They cannot tell you how often
Clipper will find your favorite plays. Always watch a cut before posting it.

## What setup downloads

Sizes include the vision projector where applicable. These are download
bytes before extraction, separate from the portable ZIP. The GPU check
uses estimated **free** memory including 1,024 MiB of headroom. These
thresholds are conservative estimates and differ from measured usage.

| Vision choice | CLI ID | Bytes | Free MiB check | Source and license |
| --- | --- | ---: | ---: | --- |
| Qwen3.5 4B | `qwen` | 3,413,361,504 | 5,624 | [Q4_K_M + F16](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF), Apache-2.0 |
| Qwen3.5 2B | `compact` | 1,949,063,104 | 3,724 | [Q4_K_M + F16](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF), Apache-2.0 |
| Qwen3.5 9B | `large` | 6,598,688,544 | 7,824 | [Q4_K_M + F16](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF), Apache-2.0 |
| LFM3-Omni 2B | `lite` | 2,049,471,328 | 4,024 | Ollama registry, [LFM Open License v1.0](https://huggingface.co/LiquidAI/LFM3-Omni-2B/blob/481be81f08f3a8f6bec402b3f413a8f07fa9f660/LICENSE) |
| MiniCPM-o 4.5 | `standard` | 6,121,827,584 | 7,624 | [Q4_K_M + F16](https://huggingface.co/openbmb/MiniCPM-o-4_5-gguf), Apache-2.0 |
| Gemma 4 12B | `gemma` | 7,556,499,296 | 9,124 | Ollama registry, [Apache-2.0](https://ai.google.dev/gemma/docs/gemma_4_license) |

The LFM license's commercial-use conditions refer to a US$10 million annual
revenue threshold. Review section 5 and the definitions before using it,
including for **Review reactions with LFM3**. The pinned Gemma 4 weights
use Apache-2.0. The general Gemma terms link displayed by 0.9.13 is outdated.

| Other component | Download bytes | Source |
| --- | ---: | --- |
| llama.cpp b12776, Vulkan | 39,159,731 | [Windows x64 runtime](https://github.com/ggml-org/llama.cpp/releases/tag/b12776) |
| llama.cpp b12776, CUDA 12.4 | 749,426,307 | Same release, two archives including CUDA libraries |
| llama.cpp b12776, CPU | 25,287,912 | Same release |
| whisper.cpp b5907, CPU | 9,168,428 | [Windows x64 runtime](https://github.com/ggml-org/whisper.cpp/releases/tag/b5907) |
| Whisper small, Q5_1 | 190,085,487 | [Multilingual weights](https://huggingface.co/ggerganov/whisper.cpp), MIT |
| Whisper base.en, Q5_1 | 59,721,011 | [English weights](https://huggingface.co/ggerganov/whisper.cpp), MIT |
| FFmpeg 9.1 and ffprobe | 119,467,219 | [Gyan essentials build](https://github.com/GyanD/codexffmpeg/releases/tag/9.1), GPLv3 |

`clipper.exe models` lists the choices, hosts, terms and local status.
[The download manifest](../native/src/assets.rs) pins the revisions, byte
counts and SHA-256 digests. The [runtime inventory](../native/runtime.sha256)
lists the expected AI executables and libraries. Download space and installed
space differ. An existing compatible 0.9 component can be reused read-only.
No model weights are distributed in Clipper's ZIP.

## Test setup

- AMD Ryzen 5 3600, six inference threads, NVIDIA GeForce RTX 3080 10 GB,
  driver 610.88, Windows, FFmpeg 9.1. **No Radeon GPU was available.**
  Vulkan measurements below are on the same NVIDIA card as CUDA. An AMD
  CPU and a working Vulkan backend do not establish Radeon performance.
  Video export via AMF is separate from inference.
- One managed llama.cpp process per run, one slot, 4,096-token context,
  temperature zero, reasoning disabled, JSON schema, up to 220 generated
  tokens. CPU runs disabled GPU and projector offload. Each row is one
  pass. Runtime and model files were present before timing. No cloud model
  or paid API was used for this comparison.
- [The benchmark](../native/examples/director_bench.rs) overlays English
  messages on six ordered frames. The extended set has 16 events and
  eight controls. It includes cases used while developing the prompt.
  The separate challenge has 12 events and 12 controls, with smaller,
  off-center text, one-panel events, negation and ambiguous instructions.
  An overlay on a shared background is an artificial reading exercise.
  Repeating it on another background does not create independent games.
- **Class / proof / time** are counts out of 24 before Clipper filters the
  answers. Class requires the expected event type or `none`. Proof also
  requires an expected substring for a positive case. Time additionally
  requires the first matching panel, or panel zero for a control. Raw model
  errors on controls can be rejected by the filter.
- **Accepted** shows correct positive results / false alarms on controls /
  missed positives / accepted wrong event types after the
  [evidence filter](../native/src/review.rs). This measures the text filter
  in isolation with motion set to 1. The scanner also measures motion,
  scores events, suppresses overlaps and applies the clip limit. A correct
  type can still have an incorrect time or quote.
- **Seconds** are startup / first request / median of the remaining 23
  requests. They exclude installation, file verification, sheet preparation,
  speech and export. Startup includes device discovery and server readiness.
  **MiB** are baseline / sampled peak for the **entire GPU**, including
  the desktop. The sampler invokes `nvidia-smi` between 160 ms waits.
  Short spikes can be missed. Drivers, caches and other programs matter.

### First background: extended set

These two tables used the six-panel background from commit
[`d8d1c34`](https://github.com/hatermedia/clipper/tree/d8d1c34390f8cbe69eb5edf224a0a5755139aed4).
All rows below returned 24 parseable replies. The CPU timings come from
a separate pass without concurrent builds.

| Model | Backend | Class / proof / time | Accepted | Seconds | MiB |
| --- | --- | --- | --- | --- | --- |
| Qwen 4B | Vulkan | 23 / 23 / 20 | 16 / 0 / 0 / 0 | 6.54 / 0.89 / 0.83 | 1705 / 5531 |
| Qwen 4B | CUDA | 23 / 23 / 20 | 16 / 0 / 0 / 0 | 6.20 / 1.05 / 0.84 | 1709 / 5734 |
| Qwen 4B | CPU | 23 / 23 / 21 | 16 / 0 / 0 / 0 | 4.42 / 30.40 / 28.10 | n/a |
| Qwen 2B | Vulkan | 18 / 18 / 9 | 14 / 0 / 2 / 0 | 7.03 / 0.90 / 0.61 | 1724 / 3980 |
| Qwen 2B | CUDA | 18 / 18 / 9 | 14 / 0 / 2 / 0 | 3.56 / 0.71 / 0.55 | 1709 / 4212 |
| Qwen 2B | CPU | 18 / 18 / 9 | 14 / 0 / 2 / 0 | 2.97 / 17.23 / 16.75 | n/a |
| Qwen 9B | Vulkan | 21 / 21 / 21 | 13 / 0 / 3 / 0 | 10.36 / 1.25 / 1.15 | 1728 / 8352 |
| Qwen 9B | CUDA | 20 / 20 / 20 | 12 / 0 / 4 / 0 | 5.95 / 1.02 / 0.97 | 1710 / 8284 |
| MiniCPM | Vulkan | 19 / 19 / 6 | 16 / 0 / 0 / 0 | 8.14 / 1.08 / 1.00 | 1724 / 8027 |
| MiniCPM | CUDA | 19 / 19 / 7 | 16 / 0 / 0 / 0 | 5.84 / 1.03 / 0.91 | 1725 / 8250 |
| LFM3 | Vulkan | 12 / 12 / 10 | 12 / 0 / 4 / 0 | 5.30 / 0.55 / 0.43 | 1733 / 4466 |
| LFM3 | CUDA | 12 / 12 / 10 | 12 / 0 / 4 / 0 | 3.66 / 0.58 / 0.39 | 1724 / 4641 |
| Gemma | Vulkan | 23 / 23 / 22 | 16 / 0 / 0 / 0 | 10.77 / 6.54 / 6.35 | 1704 / 8974 |

### First background: challenge set

| Model | Backend | Class / proof / time | Accepted | Seconds | MiB |
| --- | --- | --- | --- | --- | --- |
| Qwen 4B | Vulkan | 17 / 17 / 14 | 12 / 0 / 0 / 0 | 5.48 / 0.95 / 0.85 | 1720 / 5531 |
| Qwen 4B | CUDA | 18 / 18 / 14 | 12 / 0 / 0 / 0 | 4.36 / 0.93 / 0.88 | 1724 / 5772 |
| Qwen 4B | CPU | 18 / 18 / 16 | 12 / 0 / 0 / 0 | 3.93 / 28.18 / 28.42 | n/a |
| Qwen 2B | Vulkan | 12 / 12 / 8 | 10 / 0 / 2 / 0 | 4.57 / 0.68 / 0.53 | 1709 / 3995 |
| Qwen 2B | CUDA | 12 / 12 / 8 | 10 / 0 / 2 / 0 | 3.54 / 0.73 / 0.54 | 1724 / 4202 |
| Qwen 2B | CPU | 11 / 11 / 7 | 9 / 0 / 2 / 1 | 2.95 / 17.24 / 16.74 | n/a |
| Qwen 9B | Vulkan | 19 / 19 / 19 | 8 / 0 / 4 / 0 | 8.82 / 1.33 / 1.10 | 1756 / 8118 |
| Qwen 9B | CUDA | 18 / 18 / 18 | 7 / 0 / 5 / 0 | 6.02 / 1.23 / 0.87 | 1724 / 8285 |
| MiniCPM | Vulkan | 14 / 14 / 5 | 12 / 0 / 0 / 0 | 6.70 / 1.03 / 0.98 | 1724 / 8027 |
| MiniCPM | CUDA | 14 / 14 / 4 | 12 / 0 / 0 / 0 | 5.48 / 1.00 / 0.90 | 1724 / 8250 |
| LFM3 | Vulkan | 8 / 8 / 7 | 8 / 0 / 4 / 0 | 5.01 / 0.53 / 0.43 | 1740 / 4460 |
| LFM3 | CUDA | 8 / 8 / 7 | 8 / 0 / 4 / 0 | 3.55 / 0.60 / 0.40 | 1724 / 4642 |
| Gemma | Vulkan | 21 / 21 / 17 | 12 / 0 / 0 / 0 | 7.65 / 6.63 / 6.29 | 1705 / 8974 |

### Summit Run background: extended set

The following two tables repeat the same cases on the current
[six-panel fixture](../native/fixtures/drive.jpg), generated from Summit Run.
Only the background changed in the test inputs. The same models, prompt,
filter and scoring rules were used. Every completed row returned 24
parseable replies. The two backgrounds are reported separately because
the same message can give very different results.

| Model | Backend | Class / proof / time | Accepted | Seconds | MiB |
| --- | --- | --- | --- | --- | --- |
| Qwen 4B | Vulkan | 23 / 23 / 22 | 16 / 0 / 0 / 0 | 5.45 / 0.91 / 0.85 | 1739 / 5550 |
| Qwen 4B | CUDA | 23 / 23 / 22 | 16 / 0 / 0 / 0 | 4.16 / 0.75 / 0.68 | 1580 / 5589 |
| Qwen 4B | CPU | 22 / 22 / 21 | 15 / 0 / 1 / 0 | 4.29 / 26.15 / 26.44 | n/a |
| Qwen 2B | Vulkan | 16 / 16 / 10 | 14 / 0 / 2 / 0 | 4.48 / 0.70 / 0.53 | 1739 / 4010 |
| Qwen 2B | CUDA | 15 / 15 / 8 | 13 / 0 / 3 / 0 | 3.38 / 0.65 / 0.47 | 1580 / 4057 |
| Qwen 2B | CPU | 15 / 15 / 11 | 13 / 0 / 3 / 0 | 2.71 / 16.20 / 15.50 | n/a |
| Qwen 9B | Vulkan | 11 / 11 / 11 | 3 / 0 / 13 / 0 | 9.31 / 1.13 / 0.95 | 1394 / 7736 |
| Qwen 9B | CUDA | 11 / 11 / 11 | 3 / 0 / 13 / 0 | 5.53 / 1.04 / 0.79 | 1605 / 8206 |
| MiniCPM | Vulkan | 20 / 20 / 4 | 16 / 0 / 0 / 0 | 8.52 / 0.99 / 0.95 | 1724 / 8042 |
| MiniCPM | CUDA | 21 / 21 / 6 | 16 / 0 / 0 / 0 | 5.45 / 0.86 / 0.75 | 1580 / 8105 |
| LFM3 | Vulkan | 12 / 12 / 9 | 12 / 0 / 4 / 0 | 4.85 / 0.67 / 0.37 | 1374 / 4086 |
| LFM3 | CUDA | 12 / 12 / 9 | 12 / 0 / 4 / 0 | 3.36 / 0.58 / 0.35 | 1610 / 4528 |
| Gemma | Vulkan | 24 / 24 / 23 | 16 / 0 / 0 / 0 | 10.02 / 5.14 / 5.62 | 1374 / 8990 |

### Summit Run background: challenge set

| Model | Backend | Class / proof / time | Accepted | Seconds | MiB |
| --- | --- | --- | --- | --- | --- |
| Qwen 4B | Vulkan | 17 / 17 / 17 | 10 / 0 / 2 / 0 | 5.35 / 0.97 / 0.84 | 1739 / 5550 |
| Qwen 4B | CUDA | 17 / 17 / 17 | 10 / 0 / 2 / 0 | 3.86 / 0.80 / 0.68 | 1580 / 5589 |
| Qwen 4B | CPU | 17 / 17 / 17 | 10 / 0 / 2 / 0 | 4.05 / 27.37 / 26.02 | n/a |
| Qwen 2B | Vulkan | 10 / 10 / 7 | 8 / 0 / 4 / 0 | 4.50 / 0.65 / 0.53 | 1725 / 4010 |
| Qwen 2B | CUDA | 10 / 10 / 6 | 8 / 0 / 4 / 0 | 3.37 / 0.62 / 0.48 | 1580 / 4057 |
| Qwen 2B | CPU | 10 / 10 / 7 | 8 / 0 / 4 / 0 | 2.60 / 15.84 / 15.49 | n/a |
| Qwen 9B | Vulkan | 12 / 12 / 11 | 1 / 0 / 11 / 0 | 7.13 / 1.01 / 0.83 | 1374 / 7735 |
| Qwen 9B | CUDA | 12 / 12 / 12 | 1 / 0 / 11 / 0 | 5.63 / 0.88 / 0.74 | 1610 / 8170 |
| MiniCPM | Vulkan | 14 / 14 / 2 | 12 / 0 / 0 / 0 | 7.07 / 1.11 / 0.90 | 1724 / 8070 |
| MiniCPM | CUDA | 16 / 16 / 3 | 12 / 0 / 0 / 0 | 5.25 / 0.85 / 0.74 | 1579 / 8105 |
| LFM3 | Vulkan | 7 / 7 / 6 | 7 / 0 / 5 / 0 | 4.76 / 0.64 / 0.37 | 1374 / 4086 |
| LFM3 | CUDA | 7 / 7 / 6 | 7 / 0 / 5 / 0 | 3.46 / 0.59 / 0.36 | 1610 / 4528 |
| Gemma | Vulkan | 22 / 22 / 19 | 12 / 0 / 0 / 0 | 7.15 / 5.98 / 5.49 | 1580 / 8824 |

On all three backends, Qwen 4B missed `PENTAKILL` and called `RED SCORED!`
an elimination. The filter rejected that mismatch. MiniCPM recovered all
12 positives, but often chose the wrong panel. On Vulkan, Qwen 9B went
from eight accepted positives on the first challenge to just one on this
background. Model size alone is a poor guide to placement or recall here.

The CUDA memory check refused Gemma before the Summit Run trials (9,095
MiB free, 9,124 requested). There is no Gemma CUDA result in either
comparison. CPU testing focused on the two smaller Qwen choices. GPU
memory sampling was disabled for the CPU rows.

## Recorded play and end-to-end checks

The [OpenArena rubric](../native/bench/openarena.py) checks a single
[99-second recording by Drummyfish](https://commons.wikimedia.org/wiki/File:OpenArena_0.8.8_gameplay.webm)
(GPLv3, SHA-256 `b5365144c0a4a3270877b1796ee980ce2ccbbec215c9450b642181bc9778f77c`).
Ten overlapping sheets start at ten-second intervals, each covering up to
12 seconds. Eight show a personal elimination banner; two do not. A banner
can appear on multiple sheets. The stricter test requires both the right
panel and the corresponding name in the quoted banner.

| Model, Vulkan | Positive sheets detected / 8 | Correct panel and name / 8 | False alarms / 2 |
| --- | ---: | ---: | ---: |
| Qwen3.5 4B | 8 | 7 | 0 |
| MiniCPM-o 4.5 | 8 | 5 | 0 |
| Gemma 4 12B | 8 | 3 | 0 |
| Qwen3.5 9B | 4 | 4 | 0 |
| Qwen3.5 2B | 4 | 3 | 0 |
| LFM3-Omni 2B | 0 | 0 | 0 |

Each model also ran on 26 ungraded windows from SuperTux and
[Xonotic](https://commons.wikimedia.org/wiki/File:Xonotic_0-8-2_gameplay.webm).
Gemma returned a round-win label on one Xonotic window. These additional
windows are excluded from the two OpenArena controls. None of the 36
requests per model returned a processing error. The benchmark stores
model readings locally. No field recordings or raw reports are included.

The complete scan with Qwen3.5 4B, three seconds before and after each
peak, sensitivity 50 and a limit of 12 produced the same selections on
Vulkan and CUDA in one three-file check:

- Seven elimination clips on OpenArena after scoring and overlap removal.
- Five of six gates in the [generated Summit Run sequence](../native/bench/road.py)
  at 6, 14, 22, 30 and 46 seconds. It missed the 38-second gate.
- Zero clips on a static control. There were no scan errors or warnings.

A separate Quick scan of Summit Run found seven moments, including the six
chimes. Enabling LFM3 reaction review added no reaction tags on this voice-free
sequence. This checks the negative case only. Reaction quality on actual
conversations is unmeasured.

## Speech comparison

[The speech script](../native/bench/speech.py) takes 20 utterances from
20 speakers in the [LibriSpeech test-clean split](https://huggingface.co/datasets/openslr/librispeech_asr)
using row offsets 24, 155, ... in steps of 131. It concatenates them with
half-second gaps: 158.62 seconds, 420 English reference words. The second
condition adds seeded pink noise (seed 77, amplitude 0.09). Both files are
16 kHz mono. Word errors are insertions, deletions and substitutions after
lowercasing, dropping apostrophes and extracting letters and digits.

| CPU implementation | Clean errors | Noisy errors | Clean seconds | Noisy seconds |
| --- | ---: | ---: | ---: | ---: |
| faster-whisper base.en, int8 | 22 | 25 | 10.69 | 7.75 |
| whisper.cpp base.en, Q5_1 | 17 | 31 | 12.93 | 9.68 |
| whisper.cpp small multilingual, Q5_1 | 16 | 22 | 31.11 | 32.08 |
| whisper.cpp small.en, Q5_1 | 15 | 28 | 28.61 | 30.48 |
| whisper.cpp large-v3-turbo, Q5_0 | 11 | 92 | 136.59 | 135.25 |

Times include loading and decoding once per file. The Python comparison
uses voice activity detection and its own no-speech filter. The native
comparison uses whisper.cpp with GPU disabled, English, six threads, beam
size one, best-of one and no fallback. These are complete configurations;
engine, quantization and decoding settings all affect the outcome.
The sample contains read English, with no overlapping chat or game music.
Other languages, caption alignment and reaction detection need their own
tests. Only the base.en and small multilingual whisper.cpp options are
offered in the preview.

## Reproduce

From the repository root on Windows, install the selected components using
the [preview CLI](../native/README.md#powershell-examples). Use a fresh
output path for each run. Omit `--smi` without NVIDIA tools. Keep raw
reports private: a field report can include text visible in a recording.

```powershell
cargo run --release --locked --example director_bench -- --model qwen --compute vulkan --extended --smi --output extended.json
cargo run --release --locked --example director_bench -- --model qwen --compute vulkan --challenge --smi --output challenge.json
cargo run --release --locked --example field_bench -- --model qwen --compute vulkan --output field.json OpenArena.webm
python native/bench/openarena.py OpenArena.webm field.json
```

The first background has SHA-256
`f4aea4a9005ff3ab0f289a5fb82c0f8a0f12338f0a8c373704f4edac4b6cca62`.
Use the linked earlier checkout for those two tables. The current
[fixture](../native/fixtures/drive.jpg) has SHA-256
`c95f34b5d27a8be40cafabf4cba497dfbb47c54a3bd1190d0c37bd91abbe87e8`.
It comes from the first 5.7 seconds of Summit Run, before any gates.
It is covered by the repository license.
The HUD benchmark requires an FFmpeg build with `drawtext`.

To repeat speech testing, run `python native/bench/speech.py --help`.
`--prepare` downloads the public dataset rows. Pass `--exe` for the
whisper.cpp executable, repeat `--model` with local weight paths, and
optionally pass `--legacy` with a local faster-whisper model directory in
an environment with the Python edition's dependencies. Dataset ordering
and encoder versions can change. The clean WAV used here had SHA-256
`c56592d9fd6f3f6ef9ab26dfffa0aa24c125b2623c0cbee9062bca10dcd9f3d2`;
the noisy WAV had
`1a0a683a44a2483394a62333d2c092f9581ae10363f1e04d62ebc8fed398151e`.
