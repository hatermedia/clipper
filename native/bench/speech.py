"""Optional speech comparison. Only public LibriSpeech speech is used.

This benchmark depends on the Python edition for the old comparison arm.
It is never invoked, imported, or shipped by the native application.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
import wave
from pathlib import Path


def words(text: str) -> list[str]:
    return re.findall("[a-z0-9]+", text.lower().replace("'", "").replace("’", ""))


def edits(expected: list[str], actual: list[str]) -> int:
    previous = list(range(len(expected) + 1))
    for index, value in enumerate(actual, 1):
        row = [index]
        for pos, target in enumerate(expected, 1):
            row.append(min(previous[pos] + 1, row[-1] + 1, previous[pos - 1] + (target != value)))
        previous = row
    return previous[-1]


def fetch(url: str) -> bytes:
    if urllib.parse.urlsplit(url).hostname != "datasets-server.huggingface.co" or not url.startswith("https://"):
        raise ValueError("Unexpected dataset server")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=45) as response:
                return response.read(8 * 1024 * 1024)
        except OSError:
            if attempt == 2:
                raise
    raise RuntimeError("Download failed")


def ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *args], check=True, timeout=60)


def prepare(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    metadata = []
    with wave.open(str(root / "clean.wav"), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for index in range(24, 2620, 131):
            query = urllib.parse.urlencode(dict(
                dataset="openslr/librispeech_asr", config="clean", split="test", offset=index, length=1
            ))
            row = json.loads(fetch("https://datasets-server.huggingface.co/rows?" + query))["rows"][0]["row"]
            flac = root / f"{index}.flac"
            if not flac.is_file():
                flac.write_bytes(fetch(row["audio"][0]["src"]))
            wav = flac.with_suffix(".wav")
            ffmpeg("-i", flac, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav)
            with wave.open(str(wav), "rb") as sound:
                out.writeframes(sound.readframes(sound.getnframes()))
            out.writeframes(bytes(16000))  # a half-second gap
            metadata.append({"id": row["id"], "text": row["text"], "speaker": row["speaker_id"]})
    (root / "reference.json").write_text(json.dumps(metadata), encoding="utf-8")
    ffmpeg(
        "-i", root / "clean.wav", "-f", "lavfi", "-i", "anoisesrc=seed=77:color=pink:amplitude=0.09:r=16000",
        "-filter_complex", "[0:a][1:a]amix=inputs=2:duration=first:normalize=0", "-ar", "16000",
        "-ac", "1", "-c:a", "pcm_s16le", root / "noise.wav",
    )


def run(args: argparse.Namespace) -> None:
    root = args.folder
    rows = json.loads((root / "reference.json").read_text(encoding="utf-8"))
    expected = words(" ".join(item["text"] for item in rows))
    with wave.open(str(root / "clean.wav"), "rb") as sound:
        seconds = sound.getnframes() / sound.getframerate()
    results = []
    for condition in ("clean", "noise"):
        source = root / f"{condition}.wav"
        if args.legacy:
            from faster_whisper import WhisperModel

            start = time.perf_counter()
            model = WhisperModel(
                str(args.legacy), device="cpu", compute_type="int8", cpu_threads=6, local_files_only=True
            )
            segments, _ = model.transcribe(
                str(source), beam_size=1, vad_filter=True, condition_on_previous_text=False, language="en",
            )
            transcript = " ".join(s.text.strip() for s in segments if s.no_speech_prob <= 0.75)
            elapsed = time.perf_counter() - start
            del model
            results.append(dict(condition=condition, model="faster-whisper-base.en", seconds=round(elapsed, 3),
                                errors=edits(expected, words(transcript))))
            print(results[-1], flush=True)
        for weights in args.model:
            stem = root / f"{condition}-{weights.stem}"
            start = time.perf_counter()
            subprocess.run([
                args.exe, "-m", weights, "-ng", "-l", "en", "-t", "6", "-bs", "1", "-bo", "1",
                "-nf", "-oj", "-of", stem, "-f", source, "-np",
            ], stdout=subprocess.DEVNULL, check=True, timeout=1200)
            elapsed = time.perf_counter() - start
            data = json.loads(Path(str(stem) + ".json").read_text(encoding="utf-8"))
            transcript = " ".join(s["text"].strip() for s in data["transcription"])
            results.append(dict(condition=condition, model=weights.name, seconds=round(elapsed, 3),
                                errors=edits(expected, words(transcript))))
            print(results[-1], flush=True)
    report = dict(audio_seconds=seconds, speakers=len({r["speaker"] for r in rows}),
                  words=len(expected), results=results)
    (root / "results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--prepare", action="store_true", help="Fetch test clips from the public dataset viewer")
    parser.add_argument("--legacy", type=Path, help="Path to the installed base.en CTranslate2 directory")
    parser.add_argument("--exe", type=Path, default=Path("whisper-cli"))
    parser.add_argument("--model", type=Path, action="append", default=[])
    args = parser.parse_args()
    if args.prepare:
        prepare(args.folder)
    if args.legacy or args.model:
        run(args)
