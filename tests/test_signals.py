from __future__ import annotations

import tracemalloc
import types
from pathlib import Path

import numpy as np
import pytest
from scipy.io import wavfile

from clipper.detect import signals
from clipper.detect.signals import WindowSignal


def make_signal(**kwargs) -> WindowSignal:
    base = dict(start=0.0, end=10.0)
    base.update(kwargs)
    return WindowSignal(**base)


def test_laugh_and_jerk_qualify_without_words() -> None:
    signal = make_signal(laugh=0.84, jerk=0.92, peak_time=4.0)
    assert signal.agreement()
    assert signal.reason() == "[laugh 0.84, jerk 0.92]"


def test_loud_and_jerk_do_not_qualify_alone() -> None:
    signal = make_signal(loud=0.95, jerk=0.95, peak_time=4.0)
    assert not signal.agreement()


def test_three_signals_and_jerk_qualify_for_flat_quote() -> None:
    signal = make_signal(
        jerk=0.90,
        loud=0.80,
        pitch=0.90,
        pitch_ratio=1.8,
        quote="because there's no one here",
    )
    assert signal.agreement()


def test_tactical_callout_is_rejected() -> None:
    signal = make_signal(
        laugh=0.80,
        jerk=0.90,
        quote="enemy remaining, reloading B site",
    )
    assert not signal.agreement()


def test_laugh_and_fast_without_jerk_or_loud_is_rejected() -> None:
    signal = make_signal(laugh=0.80, fast=0.90, wps=7.0, quote="")
    assert not signal.agreement()


def test_one_word_quote_needs_laughter() -> None:
    flat = make_signal(jerk=0.90, fast=0.90, wps=6.0, quote="Yeah.")
    assert not flat.agreement()
    laugh = make_signal(jerk=0.90, laugh=0.80, quote="Stop.")
    assert laugh.agreement()
    assert laugh.reason() == "[laugh 0.80, jerk 0.90]"


# ---------------------------------------------------------------------------
# Streaming acoustic tracks


def _write_tone(path: Path, sample_rate: int, seconds: float) -> Path:
    rng = np.random.default_rng(7)
    count = int(round(sample_rate * seconds))
    time = np.arange(count) / sample_rate
    wave = 0.35 * np.sin(2 * np.pi * 190 * time)
    wave += 0.02 * rng.standard_normal(count)
    wave[sample_rate // 3 : sample_rate // 3 + sample_rate // 5] = 0.0
    pcm = np.clip(wave * 32767.0, -32768, 32767).astype(np.int16)
    wavfile.write(str(path), sample_rate, pcm)
    return path


def _pcm_float(path: Path) -> tuple[int, np.ndarray]:
    sample_rate, data = wavfile.read(str(path), mmap=True)
    return int(sample_rate), np.asarray(data, dtype=np.float32) / 32768.0


def _reference_rms(
    samples: np.ndarray, sample_rate: int, hop: float = 0.05
) -> tuple[np.ndarray, np.ndarray]:
    frame = max(1, int(round(sample_rate * hop)))
    total = samples.size // frame
    if total <= 0:
        return np.array([]), np.array([])
    blocks = samples[: total * frame].reshape(total, frame)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1) + 1e-12)
    db = (20.0 * np.log10(rms + 1e-9)).astype(np.float32)
    return (np.arange(total) + 0.5) * hop, db


def _reference_pitch(
    samples: np.ndarray,
    sample_rate: int,
    frame: float = 0.04,
    hop: float = 0.02,
) -> tuple[np.ndarray, np.ndarray]:
    size = max(32, int(round(sample_rate * frame)))
    step = max(1, int(round(sample_rate * hop)))
    if samples.size < size:
        return np.array([]), np.array([])
    count = 1 + (samples.size - size) // step
    window = np.hanning(size).astype(np.float32)
    fft_size = 1
    while fft_size < size * 2:
        fft_size *= 2
    low_lag = max(2, int(sample_rate / 600.0))
    high_lag = min(size - 1, int(sample_rate / 80.0))
    values = np.zeros(count, dtype=np.float32)
    for index in range(count):
        chunk = samples[index * step : index * step + size]
        chunk = chunk - float(chunk.mean())
        if float(np.sqrt(np.mean(chunk * chunk))) < 0.004:
            continue
        chunk = chunk * window
        spectrum = np.fft.rfft(chunk, fft_size)
        corr = np.fft.irfft(spectrum * np.conj(spectrum))[:size]
        if corr[0] <= 1e-9:
            continue
        corr /= corr[0]
        lag = low_lag + int(np.argmax(corr[low_lag:high_lag]))
        if corr[lag] >= 0.25:
            values[index] = sample_rate / lag
    return (np.arange(count) * hop) + frame / 2.0, values


@pytest.mark.parametrize("sample_rate", [16000, 22050, 44100, 48000])
def test_analyze_signals_matches_whole_file_features(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sample_rate: int
) -> None:
    monkeypatch.setattr(signals, "_WAV_BLOCK", 4096)
    monkeypatch.setattr(signals, "_yamnet_session", lambda threads=4: None)
    monkeypatch.setattr(signals, "_yamnet_indices", lambda: None)
    path = _write_tone(tmp_path / f"tone_{sample_rate}.wav", sample_rate, 2.0)

    analysis = signals.analyze_signals(path, None)

    rate, samples = _pcm_float(path)
    times, db = _reference_rms(samples, rate)
    pitch_times, pitch = _reference_pitch(samples, rate)
    assert np.array_equal(analysis.acoustic.times, times)
    assert np.array_equal(analysis.acoustic.rms_db, db)
    np.testing.assert_allclose(analysis.acoustic.pitch_hz, pitch, atol=1e-6)
    assert np.array_equal(analysis.acoustic.pitch_times, pitch_times)
    assert analysis.acoustic.p95_db == pytest.approx(float(np.percentile(db, 95)))
    voiced = pitch[pitch > 0]
    assert analysis.acoustic.pitch_median == pytest.approx(
        float(np.median(voiced))
    )
    assert analysis.acoustic.yamnet is False


def test_tracks_are_independent_of_stream_split_points() -> None:
    sample_rate = 16000
    count = 24000
    time = np.arange(count) / sample_rate
    samples = (
        0.3 * np.sin(2 * np.pi * 210 * time)
        + 0.01 * np.sin(2 * np.pi * 3100 * time)
    ).astype(np.float32)

    rms_whole = signals._RmsTracker(sample_rate)
    rms_whole.push(samples)
    pitch_whole = signals._PitchTracker(sample_rate)
    pitch_whole.push(samples)
    expected_times, expected_db = rms_whole.finish()
    expected_pitch_times, expected_pitch = pitch_whole.finish()

    for cut in (1, 399, 640, 641, 800, 12345, count - 1):
        rms = signals._RmsTracker(sample_rate)
        rms.push(samples[:cut])
        rms.push(samples[cut:])
        pitch = signals._PitchTracker(sample_rate)
        pitch.push(samples[:cut])
        pitch.push(samples[cut:])
        times, db = rms.finish()
        pitch_times, pitch_hz = pitch.finish()
        assert np.array_equal(times, expected_times)
        assert np.array_equal(db, expected_db)
        assert np.array_equal(pitch_times, expected_pitch_times)
        np.testing.assert_allclose(pitch_hz, expected_pitch, atol=1e-6)


@pytest.mark.parametrize(
    ("samples", "rms_frames", "pitch_frames"),
    [(0, 0, 0), (1, 0, 0), (639, 0, 0), (640, 0, 1), (800, 1, 1), (16000, 20, 49)],
)
def test_analyze_signals_handles_short_and_empty_wav(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    samples: int,
    rms_frames: int,
    pitch_frames: int,
) -> None:
    monkeypatch.setattr(signals, "_yamnet_session", lambda threads=4: None)
    monkeypatch.setattr(signals, "_yamnet_indices", lambda: None)
    path = tmp_path / f"short_{samples}.wav"
    wavfile.write(str(path), 16000, np.zeros(samples, dtype=np.int16))

    analysis = signals.analyze_signals(path, None)

    assert analysis.acoustic.times.size == rms_frames
    assert analysis.acoustic.rms_db.size == rms_frames
    assert analysis.acoustic.pitch_times.size == pitch_frames
    assert analysis.acoustic.pitch_hz.size == pitch_frames
    assert analysis.acoustic.yamnet is False
    if rms_frames == 0:
        assert analysis.acoustic.p95_db == 0.0


class _FakeSession:
    def get_inputs(self) -> list[types.SimpleNamespace]:
        return [types.SimpleNamespace(name="input")]

    def run(self, _outputs, feed):
        chunk = np.asarray(feed["input"])
        count = max(1, chunk.size // 4)
        scores = np.zeros((count, 3), dtype=np.float32)
        scores[:, 0] = float(np.mean(chunk))
        scores[:, 1] = 0.25
        scores[:, 2] = 0.25
        return [scores]


def _reference_yamnet(
    samples: np.ndarray,
    sample_rate: int,
    chunk: int,
    overlap: int,
    step: int,
    minimum: int,
    session: _FakeSession,
) -> tuple[np.ndarray, np.ndarray]:
    if sample_rate != 16000:
        from scipy.signal import resample_poly

        samples = resample_poly(samples, 16000, sample_rate).astype(np.float32)
    times: list[np.ndarray] = []
    laughs: list[np.ndarray] = []
    for start in range(0, max(1, samples.size), step):
        piece = samples[start : start + chunk + overlap]
        if piece.size < minimum:
            continue
        scores = session.run(None, {"input": piece})[0]
        count = scores.shape[0]
        times.append((start / 16000.0) + (np.arange(count) * 0.48) + 0.48)
        laughs.append(scores[:, 0])
        if start + piece.size >= samples.size:
            break
    if not times:
        return np.array([]), np.array([])
    return (
        np.concatenate(times).astype(np.float32),
        np.concatenate(laughs).astype(np.float32),
    )


@pytest.mark.parametrize(
    ("sample_rate", "count", "chunk", "overlap", "step", "minimum"),
    [
        (16000, 3 * 3072 + 5120, 4096, 1024, 3072, 1024),
        (16000, 2 * 3072 + 5120 + 2000, 4096, 1024, 3072, 1024),
        (16000, 5119, 4096, 1024, 3072, 1024),
        (16000, 1000, 4096, 1024, 3072, 1024),
        (44100, 3 * 3072 + 5120, 4096, 1024, 3072, 1024),
    ],
)
def test_yamnet_stream_reproduces_chunk_grid_across_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    sample_rate: int,
    count: int,
    chunk: int,
    overlap: int,
    step: int,
    minimum: int,
) -> None:
    session = _FakeSession()
    monkeypatch.setattr(signals, "_yamnet_session", lambda threads=4: session)
    monkeypatch.setattr(
        signals,
        "_yamnet_indices",
        lambda: {"laugh": [0], "cheer": [1], "shout": [2]},
    )
    monkeypatch.setattr(signals, "_YAMNET_CHUNK", chunk)
    monkeypatch.setattr(signals, "_YAMNET_OVERLAP", overlap)
    monkeypatch.setattr(signals, "_YAMNET_STEP", step)
    monkeypatch.setattr(signals, "_YAMNET_MIN", minimum)
    time = np.arange(count) / sample_rate
    samples = (0.4 * np.sin(2 * np.pi * 233 * time)).astype(np.float32)

    old_times, old_laughs = _reference_yamnet(
        samples, sample_rate, chunk, overlap, step, minimum, session
    )
    new_times, new_laughs, new_cheer, new_shout = signals._yamnet_track(
        samples, sample_rate
    )

    assert np.array_equal(new_times, old_times)
    assert np.array_equal(new_laughs, old_laughs)
    assert new_cheer.size == old_laughs.size
    assert new_shout.size == old_laughs.size


def test_analyze_signals_initializes_yamnet_once_and_scores_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _FakeSession()
    calls = {"count": 0}

    def fake_session(threads: int = 4) -> _FakeSession:
        calls["count"] += 1
        return session

    monkeypatch.setattr(signals, "_yamnet_session", fake_session)
    monkeypatch.setattr(
        signals,
        "_yamnet_indices",
        lambda: {"laugh": [0], "cheer": [1], "shout": [2]},
    )
    path = _write_tone(tmp_path / "yamnet.wav", 16000, 2.0)

    analysis = signals.analyze_signals(path, None)

    assert calls["count"] == 1
    assert analysis.acoustic.yamnet is True
    assert analysis.acoustic.yamnet_times.size > 0
    assert analysis.acoustic.laugh.size == analysis.acoustic.yamnet_times.size


def test_analyze_signals_keeps_peak_memory_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signals, "_yamnet_session", lambda threads=4: None)
    monkeypatch.setattr(signals, "_yamnet_indices", lambda: None)
    sample_rate = 48000
    seconds = 60
    path = _write_tone(tmp_path / "long.wav", sample_rate, seconds)
    whole_file_float = seconds * sample_rate * 4

    tracemalloc.start()
    try:
        analysis = signals.analyze_signals(path, None)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert analysis.acoustic.rms_db.size > 0
    # A whole-file float copy alone would already exceed this bound.
    assert peak < whole_file_float * 0.75
