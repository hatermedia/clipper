from __future__ import annotations

from pathlib import Path

import pytest

from clipper.config import ClipperError, DetectionSettings
from clipper.pipeline import scan_inputs


def touch(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_scan_filters_and_sorts(tmp_path) -> None:
    touch(tmp_path / "b.mp4")
    touch(tmp_path / "A.MKV")
    touch(tmp_path / "notes.txt")
    touch(tmp_path / "sub" / "c.mov")
    files = scan_inputs(tmp_path)
    assert [item.name for item in files] == ["A.MKV", "b.mp4"]


def test_scan_recursive(tmp_path) -> None:
    touch(tmp_path / "a.mp4")
    touch(tmp_path / "sub" / "b.avi")
    files = scan_inputs(tmp_path, recursive=True)
    assert {item.name for item in files} == {"a.mp4", "b.avi"}


def test_scan_excludes_output_folder(tmp_path) -> None:
    touch(tmp_path / "raw.mp4")
    output = tmp_path / "trimmed"
    touch(output / "old_clip.mp4")
    files = scan_inputs(tmp_path, recursive=True, exclude=output)
    assert [item.name for item in files] == ["raw.mp4"]


def test_scan_single_file(tmp_path) -> None:
    video = touch(tmp_path / "one.mp4")
    assert scan_inputs(video) == [video.resolve()]


def test_scan_rejects_missing_folder(tmp_path) -> None:
    with pytest.raises(ClipperError):
        scan_inputs(tmp_path / "nope")


def test_batch_stops_after_the_first_vram_failure(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.gpu import VramError
    from clipper.models import FileAnalysis, MediaInfo
    from clipper.pipeline import analyze_target

    for name in ("a.mp4", "b.mp4", "c.mp4"):
        touch(tmp_path / name)

    calls: list[str] = []
    done: list[FileAnalysis] = []

    def fake_analyze_file(path, settings, bins, preview_dir=None, progress=None):
        calls.append(path.name)
        raise VramError("Insufficient free VRAM to safely initialise MiniCPM-o 4.5.")

    monkeypatch.setattr(
        "clipper.pipeline.find_ffmpeg", lambda: object()
    )
    monkeypatch.setattr("clipper.pipeline.configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr("clipper.pipeline.analyze_file", fake_analyze_file)

    summary = analyze_target(
        tmp_path,
        DetectionSettings(ai=True),
        on_file_done=done.append,
    )

    assert calls == ["a.mp4"]
    assert len(summary.files) == 1
    assert "Scan stopped after 1/3 file" in (summary.files[0].error or "")
    assert len(done) == 1


def _patch_analyze_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the probe/proxy/detector work so director errors can be tested."""

    import numpy as np

    from clipper.detect.audio import ScoreTrack
    from clipper.models import MediaInfo

    monkeypatch.setattr(
        "clipper.pipeline.probe_media",
        lambda path, bins: MediaInfo(path=str(path), duration=30.0, has_audio=False),
    )
    monkeypatch.setattr(
        "clipper.pipeline.make_proxy",
        lambda path, output, **kwargs: Path(output),
    )
    monkeypatch.setattr(
        "clipper.pipeline.analyze_visual_tracks",
        lambda *args, **kwargs: (
            ScoreTrack(np.array([]), np.array([])),
            ScoreTrack(np.array([]), np.array([])),
        ),
    )


def test_ai_director_failure_becomes_file_error_not_empty_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.detect.ai import AIError
    from clipper.pipeline import analyze_file

    source = touch(tmp_path / "recording.mp4")
    _patch_analyze_file(monkeypatch)

    def broken_director(*args, **kwargs):
        raise AIError("model is not downloaded")

    monkeypatch.setattr("clipper.detect.story.direct_clip", broken_director)

    analysis = analyze_file(
        source,
        DetectionSettings(ai=True),
        bins=object(),  # type: ignore[arg-type]
    )

    assert analysis.error is not None
    assert "AI director failed" in analysis.error
    assert "model is not downloaded" in analysis.error
    assert analysis.clips == []
    assert not any("AI director failed" in item for item in analysis.warnings)


def test_ai_director_genuine_empty_scan_stays_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.pipeline import analyze_file

    source = touch(tmp_path / "recording.mp4")
    _patch_analyze_file(monkeypatch)

    monkeypatch.setattr(
        "clipper.detect.story.direct_clip",
        lambda *args, **kwargs: (
            [],
            ["AI director found no story beats in this clip."],
        ),
    )

    analysis = analyze_file(
        source,
        DetectionSettings(ai=True),
        bins=object(),  # type: ignore[arg-type]
    )

    assert analysis.error is None
    assert analysis.clips == []
    assert analysis.warnings[-1] == "AI director found no story beats in this clip."


def test_ai_director_cancelled_and_vram_errors_propagate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.config import Cancelled
    from clipper.gpu import VramError
    from clipper.pipeline import analyze_file

    source = touch(tmp_path / "recording.mp4")
    _patch_analyze_file(monkeypatch)

    def cancelled(*args, **kwargs):
        raise Cancelled("stop now")

    monkeypatch.setattr("clipper.detect.story.direct_clip", cancelled)
    with pytest.raises(Cancelled):
        analyze_file(
            source,
            DetectionSettings(ai=True),
            bins=object(),  # type: ignore[arg-type]
        )

    def out_of_vram(*args, **kwargs):
        raise VramError("not enough VRAM")

    monkeypatch.setattr("clipper.detect.story.direct_clip", out_of_vram)
    with pytest.raises(VramError):
        analyze_file(
            source,
            DetectionSettings(ai=True),
            bins=object(),  # type: ignore[arg-type]
        )


def test_analyze_target_cancelled_stops_the_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.config import Cancelled
    from clipper.pipeline import analyze_target

    for name in ("a.mp4", "b.mp4"):
        touch(tmp_path / name)

    calls: list[str] = []

    def fake_analyze_file(path, settings, bins, preview_dir=None, progress=None):
        calls.append(path.name)
        raise Cancelled("stop")

    monkeypatch.setattr("clipper.pipeline.find_ffmpeg", lambda: object())
    monkeypatch.setattr("clipper.pipeline.configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr("clipper.pipeline.analyze_file", fake_analyze_file)

    with pytest.raises(Cancelled):
        analyze_target(tmp_path, DetectionSettings())
    assert calls == ["a.mp4"]


def test_analyze_target_validate_input_rejects_before_processing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.models import FileAnalysis, MediaInfo
    from clipper.pipeline import analyze_target

    files = [touch(tmp_path / "a.mp4"), touch(tmp_path / "bad.mp4"), touch(tmp_path / "c.mp4")]
    opened: list[str] = []
    done: list[FileAnalysis] = []

    def fake_analyze_file(path, settings, bins, preview_dir=None, progress=None):
        opened.append(path.name)
        return FileAnalysis(
            path=str(path),
            name=path.name,
            info=MediaInfo(path=str(path), duration=5.0),
        )

    def validate(path: Path) -> Path:
        if path.name == "bad.mp4":
            raise ClipperError("outside the allowed folders")
        return path

    monkeypatch.setattr("clipper.pipeline.find_ffmpeg", lambda: object())
    monkeypatch.setattr("clipper.pipeline.configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr("clipper.pipeline.analyze_file", fake_analyze_file)
    monkeypatch.setattr("clipper.pipeline.scan_inputs", lambda *args, **kwargs: files)

    summary = analyze_target(
        tmp_path,
        DetectionSettings(),
        validate_input=validate,
        on_file_done=done.append,
    )

    assert opened == ["a.mp4", "c.mp4"]
    rejected = summary.files[1]
    assert rejected.name == "bad.mp4"
    assert rejected.error == "Rejected input: outside the allowed folders"
    assert rejected.path == str(files[1])  # recorded as scanned; never resolved/read
    assert [item.name for item in done] == ["a.mp4", "bad.mp4", "c.mp4"]


def test_analyze_target_validate_input_can_canonicalize_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.models import FileAnalysis, MediaInfo
    from clipper.pipeline import analyze_target

    source = touch(tmp_path / "a.mp4")
    received: list[str] = []

    def fake_analyze_file(path, settings, bins, preview_dir=None, progress=None):
        received.append(path.name)
        return FileAnalysis(
            path=str(path),
            name=path.name,
            info=MediaInfo(path=str(path), duration=5.0),
        )

    monkeypatch.setattr("clipper.pipeline.find_ffmpeg", lambda: object())
    monkeypatch.setattr("clipper.pipeline.configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr("clipper.pipeline.analyze_file", fake_analyze_file)
    monkeypatch.setattr("clipper.pipeline.scan_inputs", lambda *args, **kwargs: [source])

    analyze_target(
        tmp_path,
        DetectionSettings(),
        validate_input=lambda path: path.with_name("checked_" + path.name),
    )

    assert received == ["checked_a.mp4"]


def test_analyze_target_without_validator_processes_scanned_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.models import FileAnalysis, MediaInfo
    from clipper.pipeline import analyze_target

    source = touch(tmp_path / "a.mp4")
    received: list[str] = []

    def fake_analyze_file(path, settings, bins, preview_dir=None, progress=None):
        received.append(path.name)
        return FileAnalysis(
            path=str(path),
            name=path.name,
            info=MediaInfo(path=str(path), duration=5.0),
        )

    monkeypatch.setattr("clipper.pipeline.find_ffmpeg", lambda: object())
    monkeypatch.setattr("clipper.pipeline.configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr("clipper.pipeline.analyze_file", fake_analyze_file)
    monkeypatch.setattr("clipper.pipeline.scan_inputs", lambda *args, **kwargs: [source])

    analyze_target(tmp_path, DetectionSettings())
    assert received == ["a.mp4"]


def test_analyze_target_validate_input_cancelled_aborts_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.config import Cancelled
    from clipper.pipeline import analyze_target

    source = touch(tmp_path / "a.mp4")
    monkeypatch.setattr("clipper.pipeline.find_ffmpeg", lambda: object())
    monkeypatch.setattr("clipper.pipeline.configure_cpu_limits", lambda _threads: None)
    monkeypatch.setattr("clipper.pipeline.scan_inputs", lambda *args, **kwargs: [source])

    def validator(path: Path) -> Path:
        raise Cancelled("user stopped")

    with pytest.raises(Cancelled):
        analyze_target(
            tmp_path,
            DetectionSettings(),
            validate_input=validator,
        )


def test_previews_are_deterministic_and_keep_clip_indexing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipper.ffmpeg import FFmpegError
    from clipper.models import ClipWindow, clip_key
    from clipper.pipeline import analyze_file

    source = touch(tmp_path / "recording.mp4")
    _patch_analyze_file(monkeypatch)
    clips = [
        ClipWindow(start=1.0, end=2.0, peak=1.5, score=0.8),
        ClipWindow(start=5.0, end=6.0, peak=1.5, score=0.7),  # same peak, new clip
        ClipWindow(start=9.0, end=10.0, peak=9.5, score=0.6),
    ]
    monkeypatch.setattr(
        "clipper.detect.story.direct_clip",
        lambda *args, **kwargs: (clips, ["kept"]),
    )

    written: list[Path] = []

    def fake_thumbnail(path, peak, output, bins=None, crop=None):
        written.append(Path(output))
        if peak == 9.5:
            raise FFmpegError("could not read frame")
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_bytes(b"jpeg")
        return Path(output)

    monkeypatch.setattr("clipper.pipeline.make_thumbnail", fake_thumbnail)
    preview_dir = tmp_path / "previews"

    first = analyze_file(
        source,
        DetectionSettings(ai=True, preview=True),
        bins=object(),  # type: ignore[arg-type]
        preview_dir=preview_dir,
    )
    second = analyze_file(
        source,
        DetectionSettings(ai=True, preview=True),
        bins=object(),  # type: ignore[arg-type]
        preview_dir=preview_dir,
    )

    assert len(first.previews) == len(clips) == 3
    assert first.previews[2] == ""  # missing preview keeps its clip's slot
    assert first.previews[:2] and all(first.previews[:2])
    assert first.previews[0] != first.previews[1]  # same peak, different clip identity
    assert [Path(item).name if item else "" for item in first.previews] == [
        Path(item).name if item else "" for item in second.previews
    ]
    assert clip_key(str(source), 1.0, 2.0) in Path(first.previews[0]).name
    assert any("Preview failed for clip 3" in item for item in first.warnings)
    assert not any(item == "" for item in second.previews[:2])
