from __future__ import annotations

import csv
import math
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.signal import resample_poly

from .audio import ScoreTrack, _to_mono_float

SIGNAL_VERSION = "signals-v2"
ASSET_DIR = Path(__file__).resolve().parent.parent / "assets"
YAMNET_MODEL = ASSET_DIR / "yamnet.onnx"
YAMNET_CLASSES = ASSET_DIR / "yamnet_class_map.csv"

LAUGH_TAG = 0.25
CHEER_TAG = 0.30
SHOUT_TAG = 0.30
JERK_TAG = 0.55
LOUD_TAG = 0.55
FAST_TAG = 0.55
PITCH_TAG = 0.55

LAUGH_NAMES = {
    "laughter",
    "baby laughter",
    "giggle",
    "snicker",
    "belly laugh",
    "chuckle, chortle",
}
CHEER_NAMES = {"cheering", "crowd", "applause", "whoop"}
SHOUT_NAMES = {"shout", "bellow", "yell", "screaming", "children shouting"}

CALLOUT_RE = re.compile(
    r"\b(enemy remaining|reloading|rotating|rotate|site [abc]|plant|defus|spike|"
    r"watch|push|hold|mid|flank|behind|one shot|low|heal|buy|eco|force)\b",
    re.IGNORECASE,
)
EXCITEMENT_RE = re.compile(
    r"\b(let'?s go|go go|run|oh my god|what the|no way|holy|fuck|shit|bro|dude|"
    r"bruh|laugh|haha|insane|crazy|unbelievable|clip|stop|wait|look|we won|"
    r"come on|yes|yeah|wow|jesus|kidding|serious)\b",
    re.IGNORECASE,
)

_YAMNET_SESSION = None
_YAMNET_FAILED_AT = 0.0
_YAMNET_RETRY_SECONDS = 60.0
_YAMNET_LOCK = threading.Lock()
_YAMNET_INDEX: dict[str, list[int]] | None = None
_YAMNET_INDEX_LOCK = threading.Lock()


@dataclass
class AcousticSignals:
    times: np.ndarray = field(default_factory=lambda: np.array([]))
    rms_db: np.ndarray = field(default_factory=lambda: np.array([]))
    pitch_times: np.ndarray = field(default_factory=lambda: np.array([]))
    pitch_hz: np.ndarray = field(default_factory=lambda: np.array([]))
    yamnet_times: np.ndarray = field(default_factory=lambda: np.array([]))
    laugh: np.ndarray = field(default_factory=lambda: np.array([]))
    cheer: np.ndarray = field(default_factory=lambda: np.array([]))
    shout: np.ndarray = field(default_factory=lambda: np.array([]))
    p95_db: float = 0.0
    pitch_median: float = 0.0
    wps_median: float = 2.5
    yamnet: bool = False


@dataclass
class LineSignal:
    loud: float = 0.0
    fast: float = 0.0
    pitch: float = 0.0
    wps: float = 0.0
    pitch_ratio: float = 1.0
    laugh: float = 0.0
    cheer: float = 0.0
    shout: float = 0.0
    jerk: float = 0.0
    tags: str = ""

    def labels(self) -> list[str]:
        tags: list[str] = []
        if self.laugh >= LAUGH_TAG:
            tags.append("LAUGH")
        if self.jerk >= JERK_TAG:
            tags.append("JERK")
        if self.fast >= FAST_TAG:
            tags.append("FAST")
        if self.pitch >= PITCH_TAG and self.loud >= 0.45:
            tags.append("PITCH")
        if self.loud >= LOUD_TAG:
            tags.append("LOUD")
        if self.cheer >= CHEER_TAG:
            tags.append("CHEER")
        if self.shout >= SHOUT_TAG:
            tags.append("SHOUT")
        return tags

    def words_per_second(self) -> str:
        return f"{self.wps:.1f}wps"


@dataclass
class WindowSignal(LineSignal):
    start: float = 0.0
    end: float = 0.0
    quote: str = ""
    quote_start: float = 0.0
    quote_end: float = 0.0
    peak_time: float = 0.0

    def tag_parts(self) -> list[str]:
        parts: list[str] = []
        if self.laugh >= LAUGH_TAG:
            parts.append(f"laugh {self.laugh:.2f}")
        if self.jerk >= JERK_TAG:
            parts.append(f"jerk {self.jerk:.2f}")
        if self.fast >= FAST_TAG:
            parts.append(f"fast {self.wps:.1f}wps")
        if self.pitch >= PITCH_TAG and self.loud >= 0.45:
            parts.append(f"pitch +{max(0.0, self.pitch_ratio - 1.0) * 100:.0f}%")
        if self.loud >= LOUD_TAG:
            parts.append(f"loud {self.loud:.2f}")
        if self.cheer >= CHEER_TAG:
            parts.append(f"cheer {self.cheer:.2f}")
        if self.shout >= SHOUT_TAG:
            parts.append(f"shout {self.shout:.2f}")
        return parts

    def prompt_text(self) -> str:
        parts = self.tag_parts()
        if not parts:
            return "(no strong acoustic or motion signals)"
        peak = f" @ {self.peak_time:.1f}s" if self.peak_time > 0 else ""
        return "; ".join(parts) + peak

    def agreement(self) -> bool:
        tags = set(self.labels())
        quote = self.quote.strip()
        if quote and CALLOUT_RE.search(quote) and not EXCITEMENT_RE.search(quote):
            return False
        if quote:
            words = re.findall(r"[A-Za-z0-9']+", quote)
            if len(words) <= 1:
                # "Yeah." / "Stop." alone is not a social highlight. A one-word
                # yell may still be a laugh burst when the audio agrees.
                return "LAUGH" in tags and bool(tags & {"JERK", "LOUD"})
            strong = tags & {"LAUGH", "FAST", "PITCH", "SHOUT", "CHEER"}
            if (
                len(tags) >= 2
                and strong
                and EXCITEMENT_RE.search(quote)
            ):
                return True
            # Three independent cues including a camera/mouse jerk are enough
            # for a chaos clip even when the transcript is a flat sentence.
            if len(tags) >= 3 and "JERK" in tags and strong:
                return True
            return False
        # Whisper often returns nothing for a pure laughter burst.
        return "LAUGH" in tags and bool(tags & {"JERK", "LOUD"})

    def reason(self) -> str:
        parts = self.tag_parts()
        quote = self.quote.strip()
        if len(re.findall(r"[A-Za-z0-9']+", quote)) <= 1:
            quote = ""
        if parts:
            if quote:
                return f'"{quote}" [' + ", ".join(parts[:3]) + "]"
            return "[" + ", ".join(parts[:3]) + "]"
        if quote:
            return f'"{quote}"'
        return "[strong reaction]"


@dataclass
class SignalAnalysis:
    acoustic: AcousticSignals
    jerk: ScoreTrack

    @property
    def available(self) -> bool:
        return bool(self.acoustic.times.size or self.jerk.times.size)


_WAV_BLOCK = 1 << 16  # native sample frames decoded per streaming read

_YAMNET_RATE = 16000
_YAMNET_CHUNK = _YAMNET_RATE * 60
_YAMNET_OVERLAP = _YAMNET_RATE
_YAMNET_STEP = _YAMNET_CHUNK - _YAMNET_OVERLAP
_YAMNET_MIN = _YAMNET_RATE


def _wav_source(path: Path | str) -> tuple[int, np.ndarray]:
    """Memory-map a PCM WAV so a long VOD stays on disk.

    Only freshly sliced windows are decoded, so a multi-hour file never becomes
    a whole-file float array. Unsupported layouts raise exactly as before and
    the caller falls back to "no acoustic evidence".
    """

    sample_rate, data = wavfile.read(str(path), mmap=True)
    return int(sample_rate), data


def _wav_blocks(data: np.ndarray, block: int = _WAV_BLOCK):
    """Yield mono float32 blocks in file order, one small CPU chunk at a time."""

    total = int(data.shape[0])
    for start in range(0, total, block):
        yield _to_mono_float(np.asarray(data[start : start + block]))


class _RmsTracker:
    """Incremental RMS/dB track that retains at most one partial frame."""

    def __init__(self, sample_rate: int, hop: float = 0.05):
        self.frame = max(1, int(round(sample_rate * hop)))
        self.hop = hop
        self._carry = np.empty(0, dtype=np.float32)
        self._parts: list[np.ndarray] = []
        self.count = 0

    def push(self, block: np.ndarray) -> None:
        if block.size == 0:
            return
        buffer = (
            np.concatenate((self._carry, block)) if self._carry.size else block
        )
        usable = (buffer.size // self.frame) * self.frame
        if usable:
            frames = buffer[:usable].reshape(-1, self.frame)
            rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
            self._parts.append((20.0 * np.log10(rms + 1e-9)).astype(np.float32))
            self.count += usable // self.frame
        self._carry = buffer[usable:].copy()

    def finish(self) -> tuple[np.ndarray, np.ndarray]:
        if not self._parts:
            return np.array([]), np.array([])
        db = np.concatenate(self._parts)
        times = (np.arange(self.count) + 0.5) * self.hop
        return times, db


class _PitchTracker:
    """Incremental autocorrelation pitch track over overlapping frames.

    Frames are still anchored to the global ``index * step`` grid, so a block
    join in the middle of a frame window changes nothing. FFTs run in small
    batches to cap peak memory.
    """

    _BATCH = 64

    def __init__(self, sample_rate: int, frame: float = 0.04, hop: float = 0.02):
        self.sample_rate = sample_rate
        self.size = max(32, int(round(sample_rate * frame)))
        self.step = max(1, int(round(sample_rate * hop)))
        self.hop = hop
        self.half_frame = frame / 2.0
        self._window = np.hanning(self.size).astype(np.float32)
        fft_size = 1
        while fft_size < self.size * 2:
            fft_size *= 2
        self._fft_size = fft_size
        self._low_lag = max(2, int(sample_rate / 600.0))
        self._high_lag = min(self.size - 1, int(sample_rate / 80.0))
        self._buffer = np.empty(0, dtype=np.float32)
        self._parts: list[np.ndarray] = []
        self.count = 0

    def push(self, block: np.ndarray) -> None:
        if block.size == 0:
            return
        self._buffer = (
            np.concatenate((self._buffer, block)) if self._buffer.size else block
        )
        count = 0
        if self._buffer.size >= self.size:
            count = 1 + (self._buffer.size - self.size) // self.step
        if count:
            frames = np.lib.stride_tricks.sliding_window_view(
                self._buffer, self.size
            )[:: self.step][:count]
            for start in range(0, count, self._BATCH):
                self._parts.append(
                    self._frame_values(frames[start : start + self._BATCH])
                )
            self.count += count
            self._buffer = self._buffer[count * self.step :].copy()

    def _frame_values(self, frames: np.ndarray) -> np.ndarray:
        frames = frames - frames.mean(axis=1, keepdims=True)
        values = np.zeros(frames.shape[0], dtype=np.float32)
        energy = np.sqrt(np.mean(frames * frames, axis=1)).astype(np.float64)
        loud = energy >= 0.004
        if not np.any(loud):
            return values
        windowed = frames[loud] * self._window
        spectrum = np.fft.rfft(windowed, self._fft_size, axis=1)
        corr = np.fft.irfft(spectrum * np.conj(spectrum), axis=1)[:, : self.size]
        valid = corr[:, 0] > 1e-9
        if not np.any(valid):
            return values
        corr = corr / np.where(valid, corr[:, 0], 1.0)[:, None]
        lags = self._low_lag + np.argmax(
            corr[:, self._low_lag : self._high_lag], axis=1
        )
        strength = corr[np.arange(corr.shape[0]), lags]
        selected = valid & (strength >= 0.25)
        found = np.zeros(int(loud.sum()), dtype=np.float32)
        found[selected] = self.sample_rate / lags[selected]
        values[loud] = found
        return values

    def finish(self) -> tuple[np.ndarray, np.ndarray]:
        if not self._parts:
            return np.array([]), np.array([])
        values = np.concatenate(self._parts)
        times = (np.arange(self.count) * self.hop) + self.half_frame
        return times, values


def _yamnet_session(threads: int = 4):
    global _YAMNET_SESSION, _YAMNET_FAILED_AT
    if _YAMNET_SESSION is not None:
        return _YAMNET_SESSION
    now = time.monotonic()
    with _YAMNET_LOCK:
        if _YAMNET_SESSION is not None:
            return _YAMNET_SESSION
        if _YAMNET_FAILED_AT and now - _YAMNET_FAILED_AT < _YAMNET_RETRY_SECONDS:
            return None
        if not YAMNET_MODEL.is_file() or not YAMNET_CLASSES.is_file():
            _YAMNET_FAILED_AT = time.monotonic()
            return None
        try:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = max(1, min(4, int(threads or 4)))
            options.inter_op_num_threads = 1
            _YAMNET_SESSION = ort.InferenceSession(
                str(YAMNET_MODEL),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
            _YAMNET_FAILED_AT = 0.0
        except Exception:
            _YAMNET_FAILED_AT = time.monotonic()
            return None
    return _YAMNET_SESSION


def _mark_yamnet_failed() -> None:
    global _YAMNET_SESSION, _YAMNET_FAILED_AT
    with _YAMNET_LOCK:
        _YAMNET_SESSION = None
        _YAMNET_FAILED_AT = time.monotonic()


def _yamnet_indices() -> dict[str, list[int]] | None:
    global _YAMNET_INDEX
    if _YAMNET_INDEX is not None:
        return _YAMNET_INDEX
    with _YAMNET_INDEX_LOCK:
        if _YAMNET_INDEX is not None:
            return _YAMNET_INDEX
        if not YAMNET_CLASSES.is_file():
            return None
        try:
            index: dict[str, list[int]] = {"laugh": [], "cheer": [], "shout": []}
            with YAMNET_CLASSES.open(newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    name = str(row.get("display_name") or "").strip().lower()
                    try:
                        class_id = int(row.get("index") or -1)
                    except ValueError:
                        continue
                    if name in LAUGH_NAMES:
                        index["laugh"].append(class_id)
                    elif name in CHEER_NAMES:
                        index["cheer"].append(class_id)
                    elif name in SHOUT_NAMES:
                        index["shout"].append(class_id)
            _YAMNET_INDEX = index
        except (OSError, UnicodeDecodeError, csv.Error):
            return None
    return _YAMNET_INDEX


class _StreamResampler:
    """Resample a chunked mono stream to the YAMNet rate.

    ``resample_poly`` runs on overlapping slices and only its settled centre is
    emitted, so the concatenated result matches resampling the whole file while
    just a few milliseconds of margin stay resident.
    """

    def __init__(self, sample_rate: int, target: int = _YAMNET_RATE):
        divisor = math.gcd(int(sample_rate), int(target))
        self.up = int(target) // divisor
        self.down = int(sample_rate) // divisor
        self.identity = self.up == 1 and self.down == 1
        self._total = 0
        self._emitted = 0
        self._pending = np.empty(0, dtype=np.float32)
        self._pending_start = 0
        self._next_start = 0
        if self.identity:
            self.margin = 0
            return
        half = 10 * max(self.up, self.down)
        self.margin = ((half // self.down) + 2) * self.down

    def push(self, block: np.ndarray) -> list[np.ndarray]:
        block = np.asarray(block, dtype=np.float32)
        if block.size == 0:
            return []
        self._total += block.size
        if self.identity:
            self._emitted += block.size
            return [block]
        self._append(block)
        available = self._pending_start + self._pending.size
        end = (
            (available - self.margin - self._next_start) // self.down * self.down
            + self._next_start
        )
        if end <= self._next_start:
            return []
        piece = self._emit(self._next_start, end, final=False)
        self._next_start = end
        keep = max(0, self._next_start - self.margin)
        self._pending = self._pending[keep - self._pending_start :]
        self._pending_start = keep
        return [piece]

    def finish(self) -> list[np.ndarray]:
        if self.identity:
            return []
        end = self._pending_start + self._pending.size
        if end <= self._next_start:
            return []
        piece = self._emit(self._next_start, end, final=True)
        self._next_start = end
        return [piece]

    def _append(self, block: np.ndarray) -> None:
        self._pending = (
            np.concatenate((self._pending, block))
            if self._pending.size
            else block
        )

    def _emit(self, start: int, end: int, *, final: bool) -> np.ndarray:
        left = start - self.margin if start >= self.margin else 0
        if final:
            # Zero padding reproduces ``resample_poly``'s whole-file tail.
            segment = np.concatenate(
                (
                    self._pending[left - self._pending_start :],
                    np.zeros(self.margin, dtype=np.float32),
                )
            )
        else:
            stop = end + self.margin
            segment = self._pending[
                left - self._pending_start : stop - self._pending_start
            ]
        resampled = resample_poly(segment, self.up, self.down)
        skip = (start - left) // self.down * self.up
        if final:
            expected = -(-self._total * self.up // self.down)
            count = max(0, expected - self._emitted)
        else:
            count = (end - start) // self.down * self.up
        piece = resampled[skip : skip + count].astype(np.float32, copy=False)
        self._emitted += piece.size
        return piece


class _YamnetStream:
    """Feed a resampled stream into YAMNet on its fixed 60s/1s chunk grid.

    Only one window (about 61s of float audio) is buffered at a time, and the
    session is resolved once per analysis instead of once per window.
    """

    def __init__(self, threads: int = 4):
        self.session = _yamnet_session(threads)
        self.indices = _yamnet_indices()
        self.ready = (
            self.session is not None
            and self.indices is not None
            and any(self.indices.values())
        )
        self.active = self.ready
        self.input_name = self.session.get_inputs()[0].name if self.ready else ""
        self._buffer = np.empty(0, dtype=np.float32)
        self._buffer_start = 0
        self._received = 0
        self._window = 0
        self._last_end = 0
        self._times: list[np.ndarray] = []
        self._laugh: list[np.ndarray] = []
        self._cheer: list[np.ndarray] = []
        self._shout: list[np.ndarray] = []

    def empty(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        blank = np.array([])
        return blank, blank, blank, blank

    def push(self, piece: np.ndarray) -> None:
        if not self.active or piece.size == 0:
            return
        piece = np.asarray(piece, dtype=np.float32)
        self._buffer = (
            np.concatenate((self._buffer, piece))
            if self._buffer.size
            else piece
        )
        self._received += piece.size
        self._drain(final=False)

    def finish(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        if not self.active:
            return self.empty()
        self._drain(final=True)
        if not self._times:
            return self.empty()
        return tuple(
            np.concatenate(parts).astype(np.float32)
            for parts in (self._times, self._laugh, self._cheer, self._shout)
        )

    def _drain(self, *, final: bool) -> None:
        while self.active:
            if final and self._last_end >= self._received:
                break
            start = self._window * _YAMNET_STEP
            if start >= self._received:
                break
            stop = start + _YAMNET_CHUNK + _YAMNET_OVERLAP
            if not final and self._received < stop:
                break
            chunk = self._buffer[
                start - self._buffer_start : stop - self._buffer_start
            ]
            self._window += 1
            self._last_end = start + chunk.size
            if chunk.size < _YAMNET_MIN:
                continue
            self._run(start, np.ascontiguousarray(chunk))
            if self._last_end >= self._received:
                break
        keep = min(self._window * _YAMNET_STEP, self._received)
        if keep > self._buffer_start:
            self._buffer = self._buffer[keep - self._buffer_start :]
            self._buffer_start = keep

    def _run(self, start: int, chunk: np.ndarray) -> None:
        try:
            scores = self.session.run(None, {self.input_name: chunk})[0]
        except Exception:
            _mark_yamnet_failed()
            self.active = False
            self._times.clear()
            self._laugh.clear()
            self._cheer.clear()
            self._shout.clear()
            return
        if getattr(scores, "ndim", 0) != 2:
            return
        count = scores.shape[0]
        self._times.append(
            (start / float(_YAMNET_RATE)) + (np.arange(count) * 0.48) + 0.48
        )
        self._laugh.append(self._peak(scores, self.indices["laugh"]))
        self._cheer.append(self._peak(scores, self.indices["cheer"]))
        self._shout.append(self._peak(scores, self.indices["shout"]))

    @staticmethod
    def _peak(scores: np.ndarray, classes: list[int]) -> np.ndarray:
        if not classes:
            return np.zeros(scores.shape[0], dtype=np.float32)
        return scores[:, classes].max(axis=1)


def _yamnet_track(
    samples: np.ndarray,
    sample_rate: int,
    threads: int = 4,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    stream = _YamnetStream(threads)
    empty = stream.empty()
    if not stream.ready or samples.size == 0:
        return empty
    resampler = _StreamResampler(sample_rate)
    for start in range(0, samples.size, _WAV_BLOCK):
        block = np.asarray(samples[start : start + _WAV_BLOCK], dtype=np.float32)
        for piece in resampler.push(block):
            stream.push(piece)
    for piece in resampler.finish():
        stream.push(piece)
    return stream.finish()


def analyze_signals(
    wav: Path | None,
    jerk: ScoreTrack | None,
    *,
    threads: int = 4,
) -> SignalAnalysis:
    acoustic = AcousticSignals()
    if wav is not None and wav.is_file():
        try:
            sample_rate, data = _wav_source(wav)
            if sample_rate > 0 and int(data.shape[0]) > 0:
                rms_tracker = _RmsTracker(sample_rate)
                pitch_tracker = _PitchTracker(sample_rate)
                yamnet = _YamnetStream(threads)
                resampler = _StreamResampler(sample_rate)
                for block in _wav_blocks(data):
                    rms_tracker.push(block)
                    pitch_tracker.push(block)
                    if not yamnet.active:
                        continue
                    for piece in resampler.push(block):
                        yamnet.push(piece)
                if yamnet.active:
                    for piece in resampler.finish():
                        yamnet.push(piece)
                y_times, laugh, cheer, shout = yamnet.finish()
                times, rms = rms_tracker.finish()
                pitch_times, pitch = pitch_tracker.finish()
                acoustic = AcousticSignals(
                    times=times,
                    rms_db=rms,
                    pitch_times=pitch_times,
                    pitch_hz=pitch,
                )
                if rms.size:
                    acoustic.p95_db = float(np.percentile(rms, 95))
                voiced = pitch[pitch > 0]
                if voiced.size:
                    acoustic.pitch_median = float(np.median(voiced))
                if y_times.size:
                    acoustic.yamnet = True
                    acoustic.yamnet_times = y_times
                    acoustic.laugh = laugh
                    acoustic.cheer = cheer
                    acoustic.shout = shout
        except Exception:
            acoustic = AcousticSignals()
    if jerk is None:
        jerk = ScoreTrack(np.array([]), np.array([]))
    return SignalAnalysis(acoustic=acoustic, jerk=jerk)


def _max_in(times: np.ndarray, values: np.ndarray, start: float, end: float) -> float:
    if times.size == 0 or values.size == 0:
        return 0.0
    mask = (times >= start) & (times <= end)
    if not np.any(mask):
        return 0.0
    return float(values[mask].max(initial=0.0))


def _pct_in(times: np.ndarray, values: np.ndarray, start: float, end: float, q: float) -> float:
    if times.size == 0 or values.size == 0:
        return 0.0
    mask = (times >= start) & (times <= end)
    if not np.any(mask):
        return 0.0
    return float(np.percentile(values[mask], q))


def _peak_time(times: np.ndarray, values: np.ndarray, start: float, end: float) -> float:
    if times.size == 0 or values.size == 0:
        return (start + end) / 2.0
    mask = (times >= start) & (times <= end)
    if not np.any(mask):
        return (start + end) / 2.0
    indices = np.flatnonzero(mask)
    best = indices[int(np.argmax(values[mask]))]
    return float(times[best])


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def _line_signal(analysis: SignalAnalysis, line, wps_median: float) -> LineSignal:
    acoustic = analysis.acoustic
    start, end = float(line.start), float(line.end)
    span = max(0.4, end - start)
    words = _words(str(getattr(line, "text", "")))
    wps = words / span
    loud_db = _pct_in(acoustic.times, acoustic.rms_db, start, end, 90)
    loud = max(0.0, min(1.0, (loud_db - (acoustic.p95_db - 6.0)) / 12.0))
    fast_floor = max(4.5, wps_median * 1.5)
    fast = max(0.0, min(1.0, 0.55 + (wps - fast_floor) / 2.0))
    pitch_mask = (acoustic.pitch_times >= start) & (acoustic.pitch_times <= end)
    pitch_values = acoustic.pitch_hz[pitch_mask] if pitch_mask.any() else np.array([])
    voiced = pitch_values[pitch_values > 0] if pitch_values.size else np.array([])
    pitch_ratio = 1.0
    if voiced.size and acoustic.pitch_median > 0:
        pitch_ratio = float(np.percentile(voiced, 85) / acoustic.pitch_median)
        pitch_ratio = min(2.0, max(1.0, pitch_ratio))
    pitch = max(0.0, min(1.0, (pitch_ratio - 1.1) / 0.6))
    laugh = _max_in(acoustic.yamnet_times, acoustic.laugh, start - 0.2, end + 0.2)
    cheer = _max_in(acoustic.yamnet_times, acoustic.cheer, start - 0.2, end + 0.2)
    shout = _max_in(acoustic.yamnet_times, acoustic.shout, start - 0.2, end + 0.2)
    jerk = _max_in(analysis.jerk.times, analysis.jerk.scores, start - 0.5, end + 0.5)
    signal = LineSignal(
        loud=loud,
        fast=fast,
        pitch=pitch,
        wps=wps,
        pitch_ratio=pitch_ratio,
        laugh=laugh,
        cheer=cheer,
        shout=shout,
        jerk=jerk,
    )
    signal.tags = "; ".join(
        part
        for part in (
            f"LAUGH {laugh:.2f}" if laugh >= LAUGH_TAG else "",
            f"JERK {jerk:.2f}" if jerk >= JERK_TAG else "",
            f"FAST {wps:.1f}wps" if fast >= FAST_TAG else "",
            f"PITCH +{(pitch_ratio - 1) * 100:.0f}%" if pitch >= PITCH_TAG and loud >= 0.45 else "",
            f"LOUD {loud:.2f}" if loud >= LOUD_TAG else "",
        )
        if part
    )
    return signal


def tag_transcript(lines: list, analysis: SignalAnalysis) -> None:
    if not lines:
        analysis.acoustic.wps_median = 2.5
        return
    rates = []
    for line in lines:
        span = max(0.4, float(line.end) - float(line.start))
        rates.append(_words(str(getattr(line, "text", ""))) / span)
    rates = [rate for rate in rates if rate > 0]
    if rates:
        analysis.acoustic.wps_median = max(2.0, float(np.median(rates)))
    for line in lines:
        signal = _line_signal(analysis, line, analysis.acoustic.wps_median)
        line.tags = signal.tags


def window_signal(
    analysis: SignalAnalysis,
    start: float,
    end: float,
    lines: list,
) -> WindowSignal:
    acoustic = analysis.acoustic
    window_lines = [
        line for line in lines
        if float(line.end) > start and float(line.start) < end
    ]
    metrics = [
        (line, _line_signal(analysis, line, acoustic.wps_median))
        for line in window_lines
    ]
    quote_line = None
    quote_metrics = None
    best_score = -1.0
    excited = [
        (line, signal)
        for line, signal in metrics
        if EXCITEMENT_RE.search(str(getattr(line, "text", "")))
        and not (
            CALLOUT_RE.search(str(getattr(line, "text", "")))
            and not EXCITEMENT_RE.search(str(getattr(line, "text", "")))
        )
    ]
    for line, signal in (excited or metrics):
        score = (
            0.30 * signal.loud
            + 0.20 * signal.fast
            + 0.20 * signal.pitch
            + 0.50 * signal.laugh
            + 0.20 * signal.cheer
            + 0.15 * signal.shout
            + 0.10 * signal.jerk
        )
        text = str(getattr(line, "text", ""))
        if EXCITEMENT_RE.search(text):
            score += 0.55
        if CALLOUT_RE.search(text) and not EXCITEMENT_RE.search(text):
            score -= 0.35
        if score > best_score:
            best_score = score
            quote_line = line
            quote_metrics = signal
    loud_db = _pct_in(acoustic.times, acoustic.rms_db, start, end, 90)
    loud = max(0.0, min(1.0, (loud_db - (acoustic.p95_db - 6.0)) / 12.0))
    wps = max((signal.wps for _, signal in metrics), default=0.0)
    fast = max((signal.fast for _, signal in metrics), default=0.0)
    pitch_ratio = max((signal.pitch_ratio for _, signal in metrics), default=1.0)
    pitch = max((signal.pitch for _, signal in metrics), default=0.0)
    laugh = _max_in(acoustic.yamnet_times, acoustic.laugh, start, end)
    cheer = _max_in(acoustic.yamnet_times, acoustic.cheer, start, end)
    shout = _max_in(acoustic.yamnet_times, acoustic.shout, start, end)
    jerk = _max_in(analysis.jerk.times, analysis.jerk.scores, start, end)
    quote = str(getattr(quote_line, "text", "")).strip() if quote_line else ""
    quote_start = float(quote_line.start) if quote_line else 0.0
    quote_end = float(quote_line.end) if quote_line else 0.0
    if quote:
        peak = (quote_start + quote_end) / 2.0
    elif laugh >= LAUGH_TAG:
        peak = _peak_time(acoustic.yamnet_times, acoustic.laugh, start, end)
    elif jerk >= JERK_TAG:
        peak = _peak_time(analysis.jerk.times, analysis.jerk.scores, start, end)
    else:
        peak = _peak_time(acoustic.times, acoustic.rms_db, start, end)
    return WindowSignal(
        start=start,
        end=end,
        loud=loud,
        fast=fast,
        pitch=pitch,
        wps=wps,
        pitch_ratio=pitch_ratio,
        laugh=laugh,
        cheer=cheer,
        shout=shout,
        jerk=jerk,
        quote=quote,
        quote_start=quote_start,
        quote_end=quote_end,
        peak_time=peak,
    )
