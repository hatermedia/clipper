from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from clipper.config import Cancelled, FFmpegBinaries, FFmpegNotFound, find_ffmpeg
from clipper.models import AnalysisSummary, ClipWindow, FileAnalysis, MediaInfo, clip_key
from clipper import ffmpeg as ffmpeg_module
from clipper.pipeline import ExportCancelled, export_analysis
from clipper.presets import LOSSLESS, ExportPreset, preset_for


def make_source(path: Path) -> None:
    bins = find_ffmpeg()
    subprocess.run(
        [
            str(bins.ffmpeg),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=30:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )


def summary_for(source: Path) -> AnalysisSummary:
    clip = ClipWindow(start=0.4, end=2.4, peak=1.2, score=0.8, reason="test")
    clip.id = clip_key(str(source), clip.start, clip.end)
    return AnalysisSummary(
        files=[
            FileAnalysis(
                path=str(source),
                name=source.name,
                info=MediaInfo(
                    path=str(source),
                    duration=3.0,
                    width=320,
                    height=180,
                    fps=30.0,
                    has_audio=True,
                ),
                clips=[clip],
            )
        ],
        input_path=str(source.parent),
        created_at="2026-11-28T12:00:00+00:00",
    )


def probe_size(path: Path) -> tuple[int, int]:
    bins = find_ffmpeg()
    proc = subprocess.run(
        [
            str(bins.ffprobe),
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stream = json.loads(proc.stdout)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def test_export_lossless_and_vertical_preset(tmp_path: Path) -> None:
    try:
        find_ffmpeg()
    except FFmpegNotFound:
        pytest.skip("ffmpeg is not available")
    source = tmp_path / "source.mp4"
    make_source(source)
    summary = summary_for(source)

    lossless = export_analysis(summary, tmp_path / "lossless", export_preset=LOSSLESS)
    assert not lossless.errors
    assert len(lossless.outputs) == 1
    assert lossless.reencoded == []
    assert lossless.items[0].preset == "lossless"
    assert lossless.items[0].clip_id == summary.files[0].clips[0].id
    assert lossless.outputs[0].suffix == ".mp4"

    vertical = ExportPreset(
        id="test_vertical",
        label="Test vertical",
        description="Test only.",
        width=180,
        height=320,
        fit="crop",
        codec="h264",
        quality=28,
        reframe="auto",
        suffix="_vertical",
    )
    result = export_analysis(
        summary,
        tmp_path / "vertical",
        export_preset=vertical,
        filename_template="{source}_{index:02d}_{preset}",
        reframe_mode="auto",
    )
    assert not result.errors
    assert len(result.outputs) == 1
    assert result.outputs[0].name.startswith("source_01_test_vertical")
    assert probe_size(result.outputs[0]) == (180, 320)
    assert result.items[0].preset == "test_vertical"
    assert result.items[0].path == str(result.outputs[0])

    center = export_analysis(
        summary,
        tmp_path / "center",
        export_preset=vertical,
        filename_template="center_{index:02d}",
        reframe_mode="center",
    )
    assert not center.errors
    assert probe_size(center.outputs[0]) == (180, 320)


def test_preset_labels_are_stable() -> None:
    assert preset_for("shorts").label == "YouTube Shorts"
    assert preset_for("reels").label == "Instagram Reels"
    assert preset_for("tiktok").label == "TikTok"


def test_failed_copy_reports_cpu_encode_and_checks_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from clipper import pipeline

    source = tmp_path / "source.mp4"
    source.write_bytes(b"original")
    summary = summary_for(source)
    calls = []
    probed = []
    bins = FFmpegBinaries(Path("ffmpeg"), Path("ffprobe"))
    monkeypatch.setattr(pipeline, "find_ffmpeg", lambda: bins)

    def fake_probe(path, *args, **kwargs):
        probed.append(Path(path))
        return MediaInfo(str(path), 3.0 if path == source else 2.0, has_audio=True, video_start=1.0)

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"partial" if len(calls) == 1 else b"encoded")
        return subprocess.CompletedProcess(cmd, int(len(calls) == 1), "", "")

    monkeypatch.setattr(ffmpeg_module, "probe_media", fake_probe)
    monkeypatch.setattr(ffmpeg_module, "_run", fake_run)
    result = export_analysis(summary, tmp_path / "out", export_preset=LOSSLESS)
    assert result.ok and len(calls) == 2
    assert "copy" in calls[0] and "libx264" in calls[1]
    assert all("-itsoffset" in cmd and "-ss" not in cmd for cmd in calls)
    assert "tpad=start_duration=0.600000" in calls[1][calls[1].index("-vf") + 1]
    assert probed == [source, Path(calls[1][-1])]
    assert summary.files[0].info.video_start is None
    assert result.reencoded == result.outputs == list((tmp_path / "out").iterdir())
    assert result.outputs[0].read_bytes() == b"encoded"
    assert result.to_dict()["warnings"] == [
        f"{result.outputs[0].name}: stream copy failed. Re-encoded on CPU."
    ]


def test_cancelling_tracking_never_falls_back_to_a_centered_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from clipper import pipeline

    summary = summary_for(tmp_path / "source.mp4")
    summary.files[0].info.video_start = 1.0
    monkeypatch.setattr(pipeline, "find_ffmpeg", lambda: object())
    monkeypatch.setattr(pipeline, "nvenc_available", lambda _: False)

    def cancel_tracking(*args, **kwargs):
        assert kwargs["video_start"] == 1.0
        raise Cancelled("cancelled during tracking")

    monkeypatch.setattr(pipeline, "plan_reframe", cancel_tracking)
    monkeypatch.setattr(pipeline, "render_clip", lambda *a, **kw: pytest.fail("unexpected render"))
    with pytest.raises(ExportCancelled, match="cancelled during tracking") as caught:
        export_analysis(summary, tmp_path / "out", export_preset=preset_for("shorts"))
    assert not caught.value.result.outputs and not caught.value.result.warnings


def summary_with_clips(source: Path, count: int) -> AnalysisSummary:
    clips = []
    for index in range(count):
        start = 0.2 + index * 0.7
        clip = ClipWindow(
            start=start,
            end=start + 0.6,
            peak=start + 0.3,
            score=0.8,
            reason="test",
        )
        clip.id = clip_key(str(source), clip.start, clip.end)
        clips.append(clip)
    return AnalysisSummary(
        files=[
            FileAnalysis(
                path=str(source),
                name=source.name,
                info=MediaInfo(path=str(source), duration=3.0, has_audio=True),
                clips=clips,
            )
        ],
        input_path=str(source.parent),
        created_at="2026-11-28T12:00:00+00:00",
    )


def test_export_cancel_keeps_completed_clips_and_reports_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper import pipeline

    summary = summary_with_clips(tmp_path / "source.mp4", 3)
    attempts: list[str] = []

    monkeypatch.setattr(pipeline, "find_ffmpeg", lambda: object())
    monkeypatch.setattr(pipeline, "configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr(pipeline, "nvenc_available", lambda _bins: False)
    monkeypatch.setattr(pipeline, "plan_reframe", lambda *args, **kwargs: None)

    def fake_render(source, clip, target, **kwargs):
        attempts.append(str(clip.start))
        if len(attempts) == 2:
            raise Cancelled("cancelled by user")
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_bytes(b"completed-clip")
        return Path(target), False

    monkeypatch.setattr(pipeline, "render_clip", fake_render)

    with pytest.raises(ExportCancelled) as caught:
        export_analysis(
            summary,
            tmp_path / "out",
            export_preset=LOSSLESS,
            reframe_mode="none",
            cancel=lambda: False,
        )

    result = caught.value.result
    assert len(attempts) == 2  # the third clip is never started
    assert result.cancelled is True
    assert len(result.outputs) == 1
    assert result.outputs[0].read_bytes() == b"completed-clip"
    assert len(result.items) == 1
    assert result.to_dict()["cancelled"] is True
    assert caught.value is not None
    assert isinstance(caught.value, Cancelled)


def test_export_cancel_before_start_returns_empty_partial_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper import pipeline

    summary = summary_with_clips(tmp_path / "source.mp4", 2)
    monkeypatch.setattr(pipeline, "find_ffmpeg", lambda: object())
    monkeypatch.setattr(pipeline, "configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr(pipeline, "nvenc_available", lambda _bins: False)

    with pytest.raises(ExportCancelled) as caught:
        export_analysis(
            summary,
            tmp_path / "out",
            export_preset=LOSSLESS,
            cancel=lambda: True,
        )

    assert caught.value.result.cancelled is True
    assert caught.value.result.outputs == []


def test_export_same_destination_keeps_both_outputs_with_collision_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper import pipeline

    summary = summary_with_clips(tmp_path / "source.mp4", 2)
    counter = {"value": 0}

    monkeypatch.setattr(pipeline, "configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr(pipeline, "nvenc_available", lambda _bins: False)
    # Force both jobs to choose the same destination, as two concurrent jobs can.
    monkeypatch.setattr(pipeline, "_unique_path", lambda path: path)
    monkeypatch.setattr(
        pipeline,
        "find_ffmpeg",
        lambda: FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
    )

    def fake_run(cmd, timeout=None, *, cwd=None, cancel=None):
        payload = f"render-{counter['value']}".encode()
        counter["value"] += 1
        Path(cmd[-1]).write_bytes(payload)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ffmpeg_module, "_run", fake_run)
    monkeypatch.setattr(
        ffmpeg_module, "probe_media",
        lambda path, *a, **kw: MediaInfo(str(path), 3.0, has_audio=True, video_start=0.0),
    )

    result = export_analysis(
        summary,
        tmp_path / "out",
        export_preset=LOSSLESS,
        filename_template="same",
        reframe_mode="none",
    )

    assert not result.errors
    assert [path.name for path in sorted(result.outputs)] == [
        "same.mp4",
        "same_2.mp4",
    ]
    assert {path.read_bytes() for path in result.outputs} == {
        b"render-0",
        b"render-1",
    }
    assert all(path.suffix == ".mp4" for path in result.outputs)
    assert not list((tmp_path / "out").glob(".*.part.*"))
