from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from clipper.config import DetectionSettings
from clipper.detect import story
from clipper.detect.ears import AudioChunk, AudioReading
from clipper.detect.hud import HudLine, HudReading
from clipper.detect.signals import WindowSignal
from clipper.detect.story import (
    StoryWindow,
    TranscriptLine,
    _apply_audio_reading,
    _clean_model_text,
    _same_model,
    _segments_from_windows,
)
from clipper.models import ClipWindow


def make_window(
    start: float,
    end: float,
    kind: str,
    score: float,
    summary: str = "",
    evidence: str = "",
    signals: WindowSignal | None = None,
) -> StoryWindow:
    return StoryWindow(
        start=start,
        end=end,
        transcript="",
        audio_label="high",
        visual={
            "interesting": score >= 0.55,
            "score": score,
            "kind": kind,
            "summary": summary or kind,
            "evidence": evidence,
        },
        signals=signals,
    )


def test_director_reviews_every_window_of_the_full_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reviewed: list[tuple[float, float]] = []

    from clipper.gpu import GpuMemory

    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: GpuMemory(
            index=0,
            name="RTX 4090",
            uuid="GPU-0",
            total_mb=24564,
            used_mb=4096,
            free_mb=20468,
        ),
    )
    monkeypatch.setattr(story, "configure_runtime", lambda *args, **kwargs: "ollama")
    monkeypatch.setattr(story, "stop_runtime", lambda: None)
    monkeypatch.setattr(story, "model_available", lambda _model: True)
    monkeypatch.setattr(story, "transcribe_audio", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        story,
        "analyze_signals",
        lambda *args, **kwargs: types.SimpleNamespace(
            acoustic=types.SimpleNamespace(yamnet=True)
        ),
    )
    monkeypatch.setattr(story, "tag_transcript", lambda *args, **kwargs: None)
    monkeypatch.setattr(story, "window_signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(story, "_segments_from_windows", lambda *args, **kwargs: [])

    def review(_video, window, _model, _bins, _game, _runtime=None):
        reviewed.append((window.start, window.end))
        return {
            "interesting": False,
            "score": 0.0,
            "kind": "filler",
            "summary": "",
            "evidence": "",
        }

    monkeypatch.setattr(story, "_review_window", review)
    clips, warnings = story.direct_clip(
        tmp_path / "clip.mp4",
        60.0,
        DetectionSettings(ai=True, ai_mode="director"),
        None,
        None,
        None,
    )
    assert clips == []
    assert warnings
    assert reviewed[0][0] == pytest.approx(0.0)
    assert reviewed[-1][1] == pytest.approx(60.0)
    assert len(reviewed) >= 4
    assert all(end - start >= 1.0 for start, end in reviewed)
    assert all(
        reviewed[index + 1][0] < reviewed[index][1]
        for index in range(len(reviewed) - 1)
    )


def test_social_prompt_ignores_game_hud() -> None:
    prompt = story._window_prompt(make_window(0, 15, "filler", 0.0), "Social")
    assert "social/desktop" in prompt.lower()
    assert "ignore the gameplay category" in prompt.lower()
    assert "jokes, trolling" in prompt.lower()


def test_long_funny_exchange_is_kept() -> None:
    windows = [
        make_window(0, 15, "filler", 0.1),
        make_window(15, 30, "funny", 0.8),
        make_window(30, 45, "banter", 0.8),
        make_window(45, 60, "filler", 0.1),
    ]
    lines = [
        TranscriptLine(16, 28, "bro that was fucking hilarious"),
        TranscriptLine(30, 44, "you cannot say that"),
    ]
    clips = _segments_from_windows(
        windows,
        lines,
        60,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert len(clips) == 1
    assert clips[0].start <= 16
    assert clips[0].end >= 44
    assert clips[0].duration > 20
    assert "you cannot say that" in clips[0].reason


def test_tactical_callouts_are_not_sold_as_funny() -> None:
    windows = [
        make_window(0, 15, "funny", 0.8),
        make_window(15, 30, "funny", 0.8),
    ]
    lines = [
        TranscriptLine(1, 4, "Enemy remaining."),
        TranscriptLine(16, 20, "I should have my place B."),
    ]
    clips = _segments_from_windows(
        windows,
        lines,
        30,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert clips == []


def test_gameplay_windows_survive_without_transcript() -> None:
    windows = [
        make_window(30, 45, "clutch", 0.9, "clutch defuse", "at 38s the WON banner appears"),
        make_window(45, 60, "filler", 0.1),
    ]
    clips = _segments_from_windows(
        windows,
        [],
        60,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert len(clips) == 1
    assert clips[0].start == 30
    assert clips[0].end == 45
    assert "WON banner" in clips[0].reason


def test_vague_gameplay_claims_are_rejected() -> None:
    windows = [
        make_window(0, 15, "multikill", 0.9, "Player executes a quick multikill"),
        make_window(30, 45, "clutch", 0.9, "Player clutches the round"),
    ]
    clips = _segments_from_windows(
        windows,
        [],
        60,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert clips == []


def test_hud_text_verifies_a_gameplay_event() -> None:
    windows = [make_window(0, 15, "round", 0.9, "Player wins the round")]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(
            lines=[
                HudLine(12.0, "WON"),
                HudLine(12.1, "ENEMY TEAM ELIMINATED"),
            ],
            available=True,
        )

    clips = _segments_from_windows(
        windows,
        [],
        15,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert len(clips) == 1
    assert "WON" in clips[0].reason
    assert "ENEMY TEAM ELIMINATED" in clips[0].reason


def test_hud_promotes_generic_gameplay_to_a_round() -> None:
    windows = [
        make_window(
            0,
            15,
            "gameplay",
            0.8,
            "Player wins the round",
            "88.8s - WON, SPIKE DEFUSED",
        )
    ]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(
            lines=[HudLine(12.0, "WON"), HudLine(12.1, "ENEMY TEAM ELIMINATED")],
            available=True,
        )

    clips = _segments_from_windows(
        windows,
        [],
        15,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert len(clips) == 1
    assert clips[0].reason.startswith("AI round (HUD):")
    assert "WON" in clips[0].reason


def test_hud_rejects_a_hallucinated_banner() -> None:
    windows = [
        make_window(
            0,
            15,
            "round",
            0.9,
            "Player wins the round",
            "The WON banner appears at 12s",
        )
    ]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(
            lines=[HudLine(4.0, "SPIKE"), HudLine(8.0, "MARSHAL")],
            available=True,
        )

    clips = _segments_from_windows(
        windows,
        [],
        15,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert clips == []


def test_chat_cue_keeps_banter_without_voice() -> None:
    windows = [make_window(0, 15, "banter", 0.8, "Team joking in chat")]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(lines=[HudLine(6.0, "(Team) Tea: lol")], available=True)

    clips = _segments_from_windows(
        windows,
        [],
        15,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert len(clips) == 1
    assert "lol" in clips[0].reason


def test_long_banter_is_capped_around_the_payoff() -> None:
    windows = [make_window(start, start + 15, "banter", 0.8) for start in range(0, 90, 15)]
    lines = [
        TranscriptLine(start + 2, start + 8, "bro that was hilarious")
        for start in range(0, 90, 15)
    ]
    clips = _segments_from_windows(
        windows,
        lines,
        90,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert len(clips) == 1
    assert clips[0].duration <= 45.1
    assert clips[0].duration >= 20
    assert "hilarious" in clips[0].reason


def test_hype_accepts_laugh_and_jerk_without_words() -> None:
    signal = WindowSignal(
        start=0,
        end=15,
        laugh=0.84,
        jerk=0.92,
        peak_time=7.0,
    )
    windows = [make_window(0, 15, "hype", 0.8, signals=signal)]
    clips = _segments_from_windows(
        windows,
        [],
        15,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert len(clips) == 1
    assert clips[0].reason == "AI hype: [laugh 0.84, jerk 0.92]"


def test_hype_rejects_one_signal() -> None:
    signal = WindowSignal(start=0, end=15, laugh=0.84, peak_time=7.0)
    windows = [make_window(0, 15, "hype", 0.8, signals=signal)]
    clips = _segments_from_windows(
        windows,
        [],
        15,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert clips == []


def test_signal_strong_funny_becomes_hype() -> None:
    signal = WindowSignal(
        start=0,
        end=15,
        laugh=0.80,
        jerk=0.90,
        quote="lets go go go run run",
        quote_start=6.0,
        quote_end=8.0,
        peak_time=7.0,
    )
    windows = [make_window(0, 15, "funny", 0.8, signals=signal)]
    clips = _segments_from_windows(
        windows,
        [],
        15,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert len(clips) == 1
    assert clips[0].reason.startswith("AI hype:")
    assert "run run" in clips[0].reason
    assert "laugh" in clips[0].reason

def test_transcribe_uses_bundled_model_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled = tmp_path / "base.en"
    bundled.mkdir()
    (bundled / "model.bin").write_bytes(b"model")
    captured: dict[str, object] = {}

    class FakeWhisperModel:
        def __init__(self, model, **kwargs) -> None:
            captured["model"] = model
            captured.update(kwargs)

        def transcribe(self, *args, **kwargs):
            return [], None

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = FakeWhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(story, "BUNDLED_WHISPER", bundled)

    assert story.transcribe_audio(tmp_path / "audio.wav") == []
    assert captured["model"] == str(bundled)
    assert captured["local_files_only"] is True


def test_transcribe_falls_back_to_named_model_without_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    class FakeWhisperModel:
        def __init__(self, model, **kwargs) -> None:
            captured["model"] = model
            captured.update(kwargs)

        def transcribe(self, *args, **kwargs):
            return [], None

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = FakeWhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(story, "BUNDLED_WHISPER", tmp_path / "missing")

    assert story.transcribe_audio(tmp_path / "audio.wav") == []
    assert captured["model"] == "base.en"
    assert captured["local_files_only"] is False

def make_reading(
    start: float,
    end: float,
    *,
    score: float = 0.8,
    tone: str = "sarcastic",
    laughter: bool = True,
    trusted: bool = True,
    speech: str = "you fucking idiot",
) -> AudioReading:
    chunk = AudioChunk(
        start=start,
        end=end,
        speech=speech,
        tone=tone,
        laughter=laughter,
        shouting=False,
        sound="speech",
        proof=speech,
        score=score,
        trusted=trusted,
        overlap=1.0,
    )
    return AudioReading(
        chunks=(chunk,),
        score=score,
        peak=(start + end) / 2.0,
        reason=f'{"laughter + " if laughter else ""}"{speech}"',
        transcript=speech,
        trusted=trusted,
        laughter=laughter,
        tone=tone,
    )


def test_social_clip_tightens_around_the_heard_payoff() -> None:
    clip = ClipWindow(
        start=0.0,
        end=46.0,
        peak=23.0,
        score=0.8,
        reason='AI banter: "yeah bro no"',
    )
    reading = make_reading(38.0, 43.0)
    lines = [
        TranscriptLine(37.0, 39.0, "Yeah bro, no."),
        TranscriptLine(39.0, 43.0, "You fucking idiot!"),
    ]
    adjusted = _apply_audio_reading(
        clip, reading, lines, 60.0, "Social", 3.0
    )
    assert adjusted.start >= 8.0
    assert adjusted.end <= 46.0
    assert adjusted.duration <= 26.01
    assert adjusted.score > clip.score
    assert "heard" in adjusted.reason.lower()
    assert "idiot" in adjusted.reason.lower()


def test_gameplay_clip_extends_to_include_the_reaction() -> None:
    clip = ClipWindow(
        start=20.0,
        end=31.0,
        peak=25.0,
        score=0.85,
        reason="AI goal (HUD): GOAL",
    )
    reading = make_reading(28.0, 33.0, tone="excited", laughter=False)
    adjusted = _apply_audio_reading(
        clip, reading, [], 60.0, "Rocket League", 3.0
    )
    assert adjusted.start == clip.start
    assert adjusted.end > clip.end
    assert adjusted.end <= 50.0
    assert adjusted.score > clip.score


def test_low_affect_never_deletes_a_hud_verified_clip() -> None:
    clip = ClipWindow(
        start=10.0,
        end=30.0,
        peak=20.0,
        score=0.9,
        reason="AI goal (HUD): LOVELY SCORED",
    )
    reading = make_reading(
        10.0, 15.0, score=0.05, tone="neutral", laughter=False
    )
    adjusted = _apply_audio_reading(
        clip, reading, [], 60.0, "Rocket League", 3.0
    )
    assert adjusted.start == clip.start
    assert adjusted.end == clip.end
    assert adjusted.score == clip.score


def test_hallucinated_reading_does_not_change_a_social_clip() -> None:
    clip = ClipWindow(
        start=10.0,
        end=30.0,
        peak=20.0,
        score=0.75,
        reason='AI banter: "real quote"',
    )
    reading = make_reading(
        10.0, 15.0, score=0.0, trusted=False, speech="fake words"
    )
    adjusted = _apply_audio_reading(
        clip, reading, [], 60.0, "Social", 3.0
    )
    assert adjusted == clip

def test_refine_does_not_erase_scan_confidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    full = tmp_path / "full.jpg"
    hud = tmp_path / "hud.jpg"
    full.write_bytes(b"full")
    hud.write_bytes(b"hud")
    clip = ClipWindow(
        start=10.0,
        end=30.0,
        peak=20.0,
        score=0.9,
        reason='AI banter: "real quote"',
    )
    monkeypatch.setattr(story, "_cache_key", lambda *args, **kwargs: tmp_path / "none.json")
    monkeypatch.setattr(
        story, "_contact_sheet", lambda *args, **kwargs: (full, hud)
    )
    monkeypatch.setattr(
        story,
        "_ollama_chat",
        lambda *args, **kwargs: {
            "keep": True,
            "start": 12.0,
            "end": 28.0,
            "score": 0.0,
            "summary": "a generic summary",
            "evidence": "the quote",
        },
    )
    result = story._refine_clip(
        video,
        clip,
        [],
        40.0,
        "model",
        story.FFmpegBinaries(ffmpeg=Path("ffmpeg"), ffprobe=Path("ffprobe")),
        "Social",
        3.0,
    )
    assert result is not None
    assert result.score >= clip.score
    assert "real quote" in result.reason
    assert result.start == 12.0
    assert result.end == 28.0


def test_review_cache_follows_the_prompt_and_recovers_damaged_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"test")
    monkeypatch.setattr(story, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(story, "_contact_sheet", lambda *_args: (video, video))
    prompts: list[str] = []

    def review(_model, prompt, **kwargs):
        assert kwargs["runtime"] == "llamacpp"
        prompts.append(prompt)
        return {"interesting": "false", "score": "nan"}

    monkeypatch.setattr(story, "_ollama_chat", review)
    window = make_window(0, 5, "round", 0.8)

    def result():
        return story._review_window(video, window, "model", None, "game", "llamacpp")

    initial = result()
    assert initial["interesting"] is False and initial["score"] == 0.0
    assert initial == result() and len(prompts) == 1
    key, = tmp_path.glob("*.json")
    key.write_bytes(b"[]")
    assert result() == initial and len(prompts) == 2
    window.transcript = "changed input"
    assert result() == initial and len(prompts) == 3
    window.audio_label = "low"
    assert result() == initial and len(prompts) == 4
    assert all("changed input" not in p.name for p in tmp_path.iterdir())


def test_final_review_cache_follows_reason_and_does_not_promote_invalid_confidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"test")
    monkeypatch.setattr(story, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(story, "_contact_sheet", lambda *_args: (video, video))
    replies = iter([
        {"keep": "true", "start": "nan", "end": "-inf", "score": "nan"},
        {"keep": "false", "summary": "No event"},
        {"keep": ["false"]},
    ])
    monkeypatch.setattr(story, "_ollama_chat", lambda *_a, **_kw: next(replies))
    clip = ClipWindow(start=10, end=30, peak=20, score=0.75, reason="First reading")

    def result():
        return story._refine_clip(video, clip, [], 60, "model", None, "game", 3)

    first = result()
    assert (first.start, first.end, first.score) == (10, 30, 0.75)
    assert result() == first
    clip.reason = "Updated reading"
    assert result() is None
    clip.reason = "Third reading"
    with pytest.raises(story.AIError, match="keep decision"):
        result()


@pytest.mark.parametrize("score", ["NaN", "Infinity", float("inf"), True, 10**400])
def test_invalid_vision_score_cannot_pass_the_selection_threshold(score) -> None:
    window = make_window(0, 5, "round", 0.9, evidence="VICTORY")
    window.visual["score"] = score
    assert story._window_result(window.visual)["score"] == 0.0
    assert not _segments_from_windows([window], [], 5, DetectionSettings())


def test_ai_review_rejects_a_sheet_when_every_frame_failed(tmp_path, monkeypatch) -> None:
    def unreadable(*args, **kwargs):
        raise story.FFmpegError("undecodable")

    monkeypatch.setattr(story, "make_thumbnail", unreadable)
    with pytest.raises(story.FFmpegError, match="No readable video frames"):
        story._contact_sheet(tmp_path / "missing.mp4", 0, 10, tmp_path / "sheet.jpg", None)
    assert not (tmp_path / "sheet.jpg").exists()


def test_director_skips_the_audio_intro_when_sampling_vision(tmp_path, monkeypatch) -> None:
    _stub_director(monkeypatch)
    windows = []

    def review(_video, window, *_args):
        windows.append((window.start, window.end))
        return {"interesting": False, "score": 0.0}

    monkeypatch.setattr(story, "_review_window", review)
    story.direct_clip(
        tmp_path / "clip.mp4", 40.0, DetectionSettings(ai=True, ai_ears=False),
        None, None, None, video_start=3.25,
    )
    assert windows[0][0] == 3.25
    assert windows[-1][1] == 40.0

def test_social_laughter_without_words_still_counts() -> None:
    clip = ClipWindow(
        start=0.0,
        end=40.0,
        peak=20.0,
        score=0.7,
        reason="AI reaction: signal agreement",
    )
    reading = make_reading(
        28.0,
        33.0,
        score=0.4,
        tone="playful",
        laughter=True,
        speech="",
    )
    adjusted = _apply_audio_reading(
        clip, reading, [], 60.0, "Social", 3.0
    )
    assert adjusted.duration < clip.duration
    assert adjusted.score > clip.score
    assert adjusted.end <= 40.0

def test_same_model_resolves_aliases() -> None:
    assert _same_model("lfm3-omni", "lfm3-omni-2b")
    assert not _same_model("minicpm-o-4.5", "lfm3-omni-2b")
    assert not _same_model("qwen2.5vl:7b", "lfm3-omni-2b")

def test_vram_guard_serialises_default_10gb_pair(monkeypatch) -> None:
    from clipper.detect.llama_runtime import (
        GEMMA_4_12B,
        LFM3_OMNI_2B,
        MINICPM_O_4_5,
    )
    from clipper.gpu import GpuMemory

    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: GpuMemory(
            index=0,
            name="RTX 3080",
            uuid="GPU-0",
            total_mb=10240,
            used_mb=0,
            free_mb=10240,
        ),
    )
    assert story._vram_requires_serial(MINICPM_O_4_5, LFM3_OMNI_2B)
    assert story._vram_requires_serial(GEMMA_4_12B, LFM3_OMNI_2B)
    assert not story._vram_requires_serial(LFM3_OMNI_2B, LFM3_OMNI_2B)


def test_vram_guard_allows_both_models_on_16gb(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5
    from clipper.gpu import GpuMemory

    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: GpuMemory(
            index=0,
            name="RTX 4080",
            uuid="GPU-0",
            total_mb=16384,
            used_mb=1024,
            free_mb=15360,
        ),
    )
    assert not story._vram_requires_serial(MINICPM_O_4_5, LFM3_OMNI_2B)


def test_vram_guard_is_conservative_without_telemetry(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5

    monkeypatch.setattr(story, "query_nvidia_memory", lambda: None)
    assert story._vram_requires_serial(MINICPM_O_4_5, LFM3_OMNI_2B)


def test_missing_vram_check_skips_an_already_resident_model(monkeypatch) -> None:
    from clipper.detect.llama_runtime import MINICPM_O_4_5

    monkeypatch.setattr(story, "active_server", lambda _model_id: object())
    monkeypatch.setattr(
        story,
        "check_vram",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("resident model must not be re-checked")
        ),
    )
    assert story._missing_vram_check(MINICPM_O_4_5, None) is None


def test_serial_plan_treats_resident_servers_as_no_extra_allocation(
    monkeypatch,
) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=False)
    monkeypatch.setattr(story, "active_server", lambda _model_id: object())
    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: (_ for _ in ()).throw(
            AssertionError("resident pair needs no new headroom")
        ),
    )
    plan = story._serial_plan(
        settings, False, MINICPM_O_4_5, LFM3_OMNI_2B
    )
    assert plan.serial is False
    assert plan.reason == "resident"


def test_preflight_credits_the_resident_model_in_serial_swap(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5

    monkeypatch.setattr(
        story,
        "active_server",
        lambda model_id: object() if model_id == MINICPM_O_4_5.id else None,
    )
    assert story._preflight_adjustments(True, MINICPM_O_4_5, LFM3_OMNI_2B) == (
        0,
        6600,
    )
    assert story._preflight_adjustments(False, MINICPM_O_4_5, LFM3_OMNI_2B) == (
        0,
        0,
    )


def test_preflight_adjustments_credit_a_resident_ears_model(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5

    monkeypatch.setattr(
        story,
        "active_server",
        lambda model_id: object() if model_id == LFM3_OMNI_2B.id else None,
    )
    assert story._preflight_adjustments(True, MINICPM_O_4_5, LFM3_OMNI_2B) == (
        3000,
        0,
    )


def test_missing_vram_check_accepts_a_serial_swap_credit(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B
    from clipper.gpu import GpuMemory

    monkeypatch.setattr(story, "active_server", lambda _model_id: None)
    snap = GpuMemory(
        index=0,
        name="RTX 3080",
        uuid="GPU-0",
        total_mb=10240,
        used_mb=7440,
        free_mb=2800,
    )
    assert story._missing_vram_check(LFM3_OMNI_2B, snap) is not None
    assert story._missing_vram_check(LFM3_OMNI_2B, snap, adjust_mb=6600) is None


def test_missing_vram_check_still_fails_when_the_card_is_too_small(
    monkeypatch,
) -> None:
    from clipper.detect.llama_runtime import MINICPM_O_4_5
    from clipper.gpu import GpuMemory

    monkeypatch.setattr(story, "active_server", lambda _model_id: None)
    snap = GpuMemory(
        index=0,
        name="RTX 3050",
        uuid="GPU-0",
        total_mb=4096,
        used_mb=3596,
        free_mb=500,
    )
    assert story._missing_vram_check(MINICPM_O_4_5, snap, adjust_mb=6600) is not None


def test_serial_plan_low_power_forces_serial(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5
    from clipper.gpu import GpuMemory

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=True)
    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: GpuMemory(
            index=0,
            name="RTX 4090",
            uuid="GPU-0",
            total_mb=24564,
            used_mb=1024,
            free_mb=23540,
        ),
    )
    plan = story._serial_plan(
        settings, False, MINICPM_O_4_5, LFM3_OMNI_2B
    )
    assert plan.serial is True
    assert plan.reason == "low_power"


def test_serial_plan_serialises_when_game_consumes_vram(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5
    from clipper.gpu import GpuMemory

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=False)
    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: GpuMemory(
            index=0,
            name="RTX 3080",
            uuid="GPU-0",
            total_mb=10240,
            used_mb=3500,
            free_mb=6740,
        ),
    )
    plan = story._serial_plan(
        settings, False, MINICPM_O_4_5, LFM3_OMNI_2B
    )
    assert plan.serial is True
    assert plan.reason == "insufficient"
    assert plan.check is not None
    assert plan.check.free_mb == 6740


def test_serial_plan_allows_concurrent_on_24gb(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5
    from clipper.gpu import GpuMemory

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=False)
    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: GpuMemory(
            index=0,
            name="RTX 4090",
            uuid="GPU-0",
            total_mb=24564,
            used_mb=4096,
            free_mb=20468,
        ),
    )
    plan = story._serial_plan(
        settings, False, MINICPM_O_4_5, LFM3_OMNI_2B
    )
    assert plan.serial is False
    assert plan.reason == "available"
    assert settings.low_power is False


def test_serial_plan_is_conservative_without_telemetry(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=False)
    monkeypatch.setattr(story, "query_nvidia_memory", lambda: None)
    plan = story._serial_plan(
        settings, False, MINICPM_O_4_5, LFM3_OMNI_2B
    )
    assert plan.serial is True
    assert plan.reason == "telemetry_unavailable"


def test_serial_plan_does_not_serialise_same_model(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=True)
    monkeypatch.setattr(story, "query_nvidia_memory", lambda: None)
    plan = story._serial_plan(settings, True, LFM3_OMNI_2B, LFM3_OMNI_2B)
    assert plan.serial is False
    assert plan.reason == "not_needed"


def test_configure_with_serial_fallback_retries_vision_only(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B, MINICPM_O_4_5
    from clipper.gpu import VramError

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=False)
    calls: list[bool] = []

    def fake_configure(_settings, *, main=True, ears=True):
        calls.append(ears)
        if len(calls) == 1:
            raise VramError("not enough free VRAM")
        return "llamacpp"

    monkeypatch.setattr(story, "configure_runtime", fake_configure)
    messages: list[str] = []
    runtime, serial, warning = story._configure_with_serial_fallback(
        settings, False, lambda _fraction, message: messages.append(message)
    )
    assert runtime == "llamacpp"
    assert serial is True
    assert calls == [True, False]
    assert "sequential inference" in messages[0]
    assert "not enough free VRAM" in warning


def test_configure_with_serial_fallback_reports_failure(monkeypatch) -> None:
    from clipper.gpu import VramError

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=False)

    def fake_configure(_settings, *, main=True, ears=True):
        raise VramError("still not enough free VRAM")

    monkeypatch.setattr(story, "configure_runtime", fake_configure)
    with pytest.raises(VramError, match="still not enough"):
        story._configure_with_serial_fallback(settings, True, None)


def test_serial_plan_low_power_without_bundled_main(monkeypatch) -> None:
    from clipper.detect.llama_runtime import LFM3_OMNI_2B

    settings = DetectionSettings(ai=True, ai_ears=True, low_power=True)
    monkeypatch.setattr(story, "query_nvidia_memory", lambda: None)
    plan = story._serial_plan(settings, False, None, LFM3_OMNI_2B)
    assert plan.serial is True
    assert plan.reason == "low_power"


def test_refine_placeholders_are_discarded() -> None:
    assert _clean_model_text("one short sentence") == ""
    assert _clean_model_text("The concrete proof or the contradiction.") == ""
    assert _clean_model_text("Real proof from the HUD") == "Real proof from the HUD"


def _stub_director(monkeypatch: pytest.MonkeyPatch) -> None:
    from clipper.gpu import GpuMemory

    monkeypatch.setattr(
        story,
        "query_nvidia_memory",
        lambda: GpuMemory(
            index=0,
            name="RTX 4090",
            uuid="GPU-0",
            total_mb=24564,
            used_mb=4096,
            free_mb=20468,
        ),
    )
    monkeypatch.setattr(story, "configure_runtime", lambda *args, **kwargs: "ollama")
    monkeypatch.setattr(story, "stop_runtime", lambda: None)
    monkeypatch.setattr(story, "model_available", lambda _model: True)
    monkeypatch.setattr(story, "transcribe_audio", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        story,
        "analyze_signals",
        lambda *args, **kwargs: types.SimpleNamespace(
            acoustic=types.SimpleNamespace(yamnet=True)
        ),
    )
    monkeypatch.setattr(story, "tag_transcript", lambda *args, **kwargs: None)
    monkeypatch.setattr(story, "window_signal", lambda *args, **kwargs: None)


def test_total_vision_failure_raises_instead_of_empty_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.detect.ai import AIError

    _stub_director(monkeypatch)
    monkeypatch.setattr(story, "_segments_from_windows", lambda *args, **kwargs: [])

    def broken(*_args, **_kwargs):
        raise AIError("Local vision request timed out")

    monkeypatch.setattr(story, "_review_window", broken)
    with pytest.raises(AIError, match="Local vision request timed out"):
        story.direct_clip(
            tmp_path / "clip.mp4",
            60.0,
            DetectionSettings(ai=True, ai_mode="director"),
            None,
            None,
            None,
        )


def test_partial_vision_failure_keeps_the_surviving_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_director(monkeypatch)
    monkeypatch.setattr(story, "_segments_from_windows", lambda *args, **kwargs: [])

    def review(_video, window, _model, _bins, _game, _runtime=None):
        if window.start < 20:
            raise story.FFmpegError("contact sheet failed")
        return {
            "interesting": False,
            "score": 0.0,
            "kind": "filler",
            "summary": "",
            "evidence": "",
        }

    monkeypatch.setattr(story, "_review_window", review)
    clips, warnings = story.direct_clip(
        tmp_path / "clip.mp4",
        60.0,
        DetectionSettings(ai=True, ai_mode="director"),
        None,
        None,
        None,
    )
    assert clips == []
    assert any(
        "skipped" in item and "contact sheet failed" in item for item in warnings
    )
    assert any("no story beats" in item for item in warnings)


def test_valid_filler_reviews_stay_a_genuine_no_highlights_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_director(monkeypatch)
    monkeypatch.setattr(story, "_segments_from_windows", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        story,
        "_review_window",
        lambda *_args, **_kwargs: {
            "interesting": False,
            "score": 0.0,
            "kind": "filler",
            "summary": "",
            "evidence": "",
        },
    )
    clips, warnings = story.direct_clip(
        tmp_path / "clip.mp4",
        60.0,
        DetectionSettings(ai=True, ai_mode="director"),
        None,
        None,
        None,
    )
    assert clips == []
    assert any("no story beats" in item for item in warnings)
    assert not any("unreadable" in item for item in warnings)


def test_vram_error_during_review_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.gpu import VramError

    _stub_director(monkeypatch)

    def broken(*_args, **_kwargs):
        raise VramError("card is full")

    monkeypatch.setattr(story, "_review_window", broken)
    with pytest.raises(VramError, match="card is full"):
        story.direct_clip(
            tmp_path / "clip.mp4",
            60.0,
            DetectionSettings(ai=True, ai_mode="director"),
            None,
            None,
            None,
        )


def test_cancellation_during_review_is_never_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.config import Cancelled

    _stub_director(monkeypatch)

    def broken(*_args, **_kwargs):
        raise Cancelled("cancelled")

    monkeypatch.setattr(story, "_review_window", broken)
    with pytest.raises(Cancelled):
        story.direct_clip(
            tmp_path / "clip.mp4",
            60.0,
            DetectionSettings(ai=True, ai_mode="director"),
            None,
            None,
            None,
        )


def test_late_hud_event_survives_the_gameplay_thirty_second_cap() -> None:
    windows = [
        make_window(0, 30, "round", 0.8, "Early round banner"),
        make_window(30, 60, "round", 0.95, "Late round banner"),
        make_window(60, 90, "round", 0.8, "Next round"),
    ]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(lines=[HudLine(88.0, "WON")], available=True)

    clips = _segments_from_windows(
        windows,
        [],
        120.0,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert len(clips) == 1
    clip = clips[0]
    assert clip.start <= 88.0 <= clip.end
    assert clip.duration <= 30.01
    assert clip.start <= clip.peak <= clip.end
    assert abs(clip.peak - 88.0) <= 1.0


def test_gameplay_peak_is_clamped_inside_the_final_span() -> None:
    windows = [make_window(100, 130, "clutch", 0.9, "killfeed shows three kills")]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(lines=[HudLine(129.5, "ACE")], available=True)

    clips = _segments_from_windows(
        windows,
        [],
        130.0,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert len(clips) == 1
    clip = clips[0]
    assert 0.0 <= clip.start <= clip.peak <= clip.end <= 130.0
    assert clip.duration <= 30.01


def test_out_of_range_and_malformed_hud_timestamps_are_repaired() -> None:
    from clipper.detect.story import _evidence_times

    times = _evidence_times(
        [
            HudLine(float("nan"), "WON"),
            HudLine(-40.0, "WON"),
            HudLine(1e9, "WON"),
            HudLine("not-a-time", "WON"),  # type: ignore[arg-type]
        ],
        0.0,
        90.0,
    )
    assert times == [0.0, 90.0]

    windows = [
        make_window(0, 30, "round", 0.8, "Round banner"),
        make_window(30, 60, "round", 0.95, "Round banner"),
        make_window(60, 90, "round", 0.8, "Round banner"),
    ]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(
            lines=[HudLine(float("nan"), "WON"), HudLine(1e9, "WON")],
            available=True,
        )

    clips = _segments_from_windows(
        windows,
        [],
        90.0,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert len(clips) == 1
    clip = clips[0]
    assert 0.0 <= clip.start <= clip.peak <= clip.end <= 90.0
    assert clip.duration <= 30.01


def test_review_window_cap_samples_the_whole_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_director(monkeypatch)
    monkeypatch.setattr(story, "_segments_from_windows", lambda *args, **kwargs: [])
    reviewed: list[tuple[float, float]] = []

    def review(_video, window, _model, _bins, _game, _runtime=None):
        reviewed.append((window.start, window.end))
        return {
            "interesting": False,
            "score": 0.0,
            "kind": "filler",
            "summary": "",
            "evidence": "",
        }

    monkeypatch.setattr(story, "_review_window", review)
    clips, warnings = story.direct_clip(
        tmp_path / "clip.mp4",
        1200.0,
        DetectionSettings(ai=True, ai_mode="director", ai_max_candidates=5),
        None,
        None,
        None,
    )
    assert clips == []
    assert len(reviewed) == 5
    assert reviewed[0][0] == pytest.approx(0.0)
    assert reviewed[-1][1] == pytest.approx(1200.0)
    assert any("ai_max_candidates" in item for item in warnings)


def test_review_window_selection_is_stable_and_keeps_defaults() -> None:
    windows = [(float(index), float(index + 15)) for index in range(0, 90)]
    assert story._select_review_windows(windows, 0) == windows
    assert story._select_review_windows(windows, len(windows) + 1) == windows
    picked = story._select_review_windows(windows, 3)
    assert len(picked) == 3
    assert picked[0] == windows[0]
    assert picked[-1] == windows[-1]
    assert story._select_review_windows(windows, 1) == [windows[len(windows) // 2]]


def test_merge_gap_setting_joins_nearby_gameplay_clips() -> None:
    windows = [
        make_window(
            0, 15, "clutch", 0.9, "first fight", "killfeed shows three kills"
        ),
        make_window(
            25, 40, "clutch", 0.9, "second fight", "killfeed shows three kills"
        ),
    ]
    tight = _segments_from_windows(
        windows,
        [],
        60,
        DetectionSettings(ai=True, ai_mode="director", merge_gap=1.0),
    )
    wide = _segments_from_windows(
        windows,
        [],
        60,
        DetectionSettings(ai=True, ai_mode="director", merge_gap=15.0),
    )
    assert len(tight) == 2
    assert len(wide) == 1


def test_cache_key_follows_the_actual_server_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.detect import ai

    monkeypatch.setattr(story, "_cache_dir", lambda: tmp_path)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr(ai, "_EXTERNAL_MODEL", "server:local-vision")
    monkeypatch.setattr(ai, "_EXTERNAL_URL", "http://127.0.0.1:1234")

    first = story._cache_key(video, "refine:0.00-15.00:valorant", "server:local-vision")
    again = story._cache_key(video, "window:0.00-15.00:valorant", "server:local-vision")
    repeat = story._cache_key(
        video, "refine:0.00-15.00:valorant", "server:local-vision"
    )
    monkeypatch.setattr(ai, "_EXTERNAL_URL", "http://127.0.0.1:9999")
    other = story._cache_key(video, "refine:0.00-15.00:valorant", "server:local-vision")

    assert first == repeat
    assert first != other
    assert again != other
    for key in (first, again, other):
        assert key.suffix == ".json"
        assert "127.0.0.1" not in key.name
        assert "1234" not in key.name
        assert "9999" not in key.name


def test_overlapping_windows_keep_a_late_event_inside_the_cap() -> None:
    windows = [
        make_window(0, 15, "round", 0.7, "mid round"),
        make_window(10, 25, "round", 0.8, "mid round"),
        make_window(20, 35, "round", 0.95, "round ends late"),
    ]

    def reader(_start: float, _end: float) -> HudReading:
        return HudReading(lines=[HudLine(34.0, "WON")], available=True)

    clips = _segments_from_windows(
        windows,
        [],
        35.0,
        DetectionSettings(ai=True, ai_mode="director"),
        hud_reader=reader,
    )
    assert len(clips) == 1
    clip = clips[0]
    assert clip.start <= 34.0 <= clip.end
    assert clip.duration <= 30.01
    assert clip.start <= clip.peak <= clip.end
    assert "WON" in clip.reason


def test_total_ffmpeg_failure_also_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.detect.ai import AIError

    _stub_director(monkeypatch)

    def broken(*_args, **_kwargs):
        raise story.FFmpegError("ffmpeg exited with code 1")

    monkeypatch.setattr(story, "_review_window", broken)
    with pytest.raises(AIError, match="ffmpeg exited with code 1"):
        story.direct_clip(
            tmp_path / "clip.mp4",
            60.0,
            DetectionSettings(ai=True, ai_mode="director"),
            None,
            None,
            None,
        )


def test_cache_keys_separate_ollama_from_the_bundled_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.detect import ai

    monkeypatch.setattr(story, "_cache_dir", lambda: tmp_path)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr(ai, "_EXTERNAL_MODEL", "")
    monkeypatch.setattr(ai, "_EXTERNAL_URL", "")

    bundled = story._cache_key(video, "window:0-15", "lfm3-omni-2b", "llamacpp")
    ollama = story._cache_key(video, "window:0-15", "lfm3-omni-2b", "ollama")
    repeat = story._cache_key(video, "window:0-15", "lfm3-omni-2b", "llamacpp")
    assert bundled == repeat
    assert bundled != ollama


def test_malformed_hud_times_never_reach_the_clip_evidence() -> None:
    from clipper.detect.story import _clip_evidence

    window = make_window(0, 15, "round", 0.9, "round ends")
    payload = _clip_evidence(
        window,
        "round",
        [window],
        [],
        [],
        [HudLine(float("nan"), "WON"), HudLine(9.0, "WON")],
        None,
        window.signals,
        DetectionSettings(ai=True, ai_mode="director"),
    )
    assert [item["time"] for item in payload["hud"]] == [9.0]


def test_two_hour_source_keeps_default_window_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default ai_max_candidates must not sample away hours of a long source."""

    duration = 7200.0
    _stub_director(monkeypatch)
    reviewed: list[tuple[float, float]] = []

    def review(_video, window, _model, _bins, _game, _runtime=None):
        reviewed.append((window.start, window.end))
        return {
            "interesting": True,
            "score": 0.9,
            "kind": "round",
            "summary": "round ends",
            "evidence": "WON banner is visible",
        }

    monkeypatch.setattr(story, "_review_window", review)

    def read_hud_window(
        _video: Path, start: float, end: float, _bins: object
    ) -> HudReading:
        # Only the window that actually contains the late banner verifies it.
        lines = [HudLine(7100.0, "WON")] if start <= 7100.0 <= end else []
        return HudReading(lines=lines, available=True)

    monkeypatch.setattr(story, "read_hud", read_hud_window)
    monkeypatch.setattr(story, "_refine_clip", lambda _video, clip, *a, **k: clip)

    settings = DetectionSettings(ai=True, ai_mode="director")
    assert settings.ai_max_candidates == 60
    clips, _warnings = story.direct_clip(
        tmp_path / "clip.mp4",
        duration,
        settings,
        None,
        None,
        None,
    )

    # The previous adaptive window size is preserved for long sources: no
    # artificial MAX_SEGMENT_SECONDS shrink of the review window.
    assert story._window_size(duration) == pytest.approx(240.0)

    assert 0 < len(reviewed) <= settings.ai_max_candidates
    assert reviewed[0][0] == pytest.approx(0.0)
    assert reviewed[-1][1] == pytest.approx(duration)
    # Continuous overlapping coverage: the next window starts before the
    # previous one ends, so no part of the timeline goes unreviewed.
    for (_, previous_end), (next_start, _) in zip(reviewed, reviewed[1:]):
        assert next_start < previous_end
    covered = sum(end - start for start, end in reviewed)
    assert covered > duration  # overlaps prove no gap, not just endpoints
    # Every point of the source sits inside at least one reviewed window.
    for probe in (0.0, 1.0, duration / 4, duration / 2, 7100.0, duration):
        assert any(start <= probe <= end for start, end in reviewed), probe

    # Late evidence still survives, anchored inside the emitted 30-second cap.
    assert len(clips) == 1
    clip = clips[0]
    assert clip.duration <= 30.01
    assert clip.start <= 7100.0 <= clip.end
    assert clip.start <= clip.peak <= clip.end
