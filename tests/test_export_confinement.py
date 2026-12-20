"""Export output allocation must treat any directory entry as occupied.

A dangling symlink (POSIX) or directory junction (Windows) whose target is
missing reads as free to ``Path.exists`` because that call follows the final
component. Allocating a render there is wrong twice over: the publish is
guaranteed to lose, and re-resolving the whole path would make the later
``mkdir``/publish act on a folder nobody validated. These tests pin the
entry-based behavior with same-directory temp structures only.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from clipper import ffmpeg, pipeline
from clipper.config import ClipperError, FFmpegBinaries
from clipper.models import AnalysisSummary, ClipWindow, FileAnalysis, MediaInfo

BINS = FFmpegBinaries(Path("ffmpeg"), Path("ffprobe"))


def _dangling_link(link: Path, missing_target: Path) -> None:
    """Create an entry at *link* whose target does not exist.

    Windows refuses symlinks for standard users, but a directory junction
    needs no privilege and is exactly the dangling case that matters there.
    """

    try:
        link.symlink_to(missing_target, target_is_directory=True)
        return
    except (OSError, NotImplementedError) as exc:
        reason = str(exc)
    if os.name == "nt":
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(missing_target)],
            capture_output=True,
            text=True,
        )
        if created.returncode == 0:
            return
    pytest.skip(f"links unavailable here: {reason}")


def _folder_link(link: Path, target: Path) -> None:
    """Create a link to an existing folder, or skip when the host refuses."""

    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except (OSError, NotImplementedError) as exc:
        reason = str(exc)
    if os.name == "nt":
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if created.returncode == 0:
            return
    pytest.skip(f"links unavailable here: {reason}")


def _summary(source: Path, count: int = 1) -> AnalysisSummary:
    clips = []
    for index in range(count):
        start = 0.2 + index * 0.7
        clip = ClipWindow(start=start, end=start + 0.6, peak=start + 0.3, score=0.8)
        clips.append(clip)
    return AnalysisSummary(
        files=[
            FileAnalysis(
                path=str(source.resolve()),
                name=source.name,
                info=MediaInfo(path=str(source), duration=1.0),
                clips=clips,
            )
        ],
        input_path=str(source.parent),
    )


def _stub_render(monkeypatch, payload: bytes = b"render") -> None:
    def fake_run(cmd, timeout=None, *, cwd=None, cancel=None):
        Path(cmd[-1]).write_bytes(payload)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    monkeypatch.setattr(
        ffmpeg, "probe_media", lambda path, *a, **kw: MediaInfo(str(path), 1.0, video_start=0.0)
    )


def test_publish_unique_skips_a_directory_with_the_output_name(tmp_path: Path) -> None:
    """Any directory entry is occupied, not only regular files."""

    staging = tmp_path / "staging.mp4"
    staging.write_bytes(b"new")
    occupied = tmp_path / "clip.mp4"
    occupied.mkdir()

    published = ffmpeg.publish_unique(staging, occupied)

    assert published == tmp_path / "clip_2.mp4"
    assert published.read_bytes() == b"new"
    assert occupied.is_dir()


def test_unique_path_treats_a_dangling_entry_as_occupied(
    tmp_path: Path,
) -> None:
    occupied = tmp_path / "clip.mp4"
    assert not occupied.exists()  # the buggy assumption, for the record
    _dangling_link(occupied, tmp_path / "missing-target")
    assert os.path.lexists(occupied)

    assert pipeline._unique_path(occupied).name == "clip_2.mp4"
    (tmp_path / "clip_2.mp4").write_bytes(b"taken")
    assert pipeline._unique_path(occupied).name == "clip_3.mp4"


def test_render_clip_never_publishes_through_a_dangling_entry(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    outside = tmp_path / "outside"
    occupied = tmp_path / "clip.mp4"
    _dangling_link(occupied, outside)
    _stub_render(monkeypatch)

    published, _ = ffmpeg.render_clip(
        source, ClipWindow(start=0.0, end=1.0, peak=0.5, score=0.9), occupied, bins=BINS
    )

    assert published == tmp_path / "clip_2.mp4"
    assert published.read_bytes() == b"render"
    assert os.path.lexists(occupied)
    assert not outside.exists()  # never created or written through
    assert not list(tmp_path.glob(".*.part.*"))


def test_publish_unique_skips_a_dangling_entry(tmp_path: Path) -> None:
    staging = tmp_path / "staging.mp4"
    staging.write_bytes(b"new")
    outside = tmp_path / "outside"
    occupied = tmp_path / "clip.mp4"
    _dangling_link(occupied, outside)

    published = ffmpeg.publish_unique(staging, occupied)

    assert published == tmp_path / "clip_2.mp4"
    assert published.read_bytes() == b"new"
    assert not outside.exists()


def test_atomic_publish_reports_an_occupied_dangling_name(tmp_path: Path) -> None:
    staging = tmp_path / "staging.mp4"
    staging.write_bytes(b"new")
    occupied = tmp_path / "clip.mp4"
    _dangling_link(occupied, tmp_path / "outside")

    with pytest.raises(FileExistsError):
        ffmpeg.atomic_publish(staging, occupied)
    assert staging.read_bytes() == b"new"  # caller still owns the temp
    assert not (tmp_path / "outside").exists()


def test_export_analysis_refuses_a_dangling_destination_folder(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    missing = tmp_path / "missing-out"
    destination = tmp_path / "out"
    _dangling_link(destination, missing)
    monkeypatch.setattr(pipeline, "find_ffmpeg", lambda: BINS)
    monkeypatch.setattr(pipeline, "configure_cpu_limits", lambda _threads: None)

    with pytest.raises(ClipperError, match="usable folder"):
        pipeline.export_analysis(_summary(source), output_dir=destination)
    assert not missing.exists()


def test_export_into_a_folder_still_publishes_normally(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    output = tmp_path / "out"
    output.mkdir()
    _stub_render(monkeypatch, b"normal")
    monkeypatch.setattr(pipeline, "find_ffmpeg", lambda: BINS)
    monkeypatch.setattr(pipeline, "configure_cpu_limits", lambda _threads: None)

    result = pipeline.export_analysis(
        _summary(source), output_dir=output, filename_template="clip", reframe_mode="none"
    )

    assert not result.errors
    assert [path.name for path in result.outputs] == ["clip.mp4"]
    assert result.outputs[0].read_bytes() == b"normal"


def test_export_suffix_fallback_survives_dangling_collisions(
    tmp_path: Path, monkeypatch
) -> None:
    """Two clips plus a dangling first name still land on the next suffix."""

    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    output = tmp_path / "out"
    output.mkdir()
    _dangling_link(output / "same.mp4", tmp_path / "missing")
    _stub_render(monkeypatch, b"clip")
    monkeypatch.setattr(pipeline, "find_ffmpeg", lambda: BINS)
    monkeypatch.setattr(pipeline, "configure_cpu_limits", lambda _threads: None)

    result = pipeline.export_analysis(
        _summary(source, 2),
        output_dir=output,
        export_preset="lossless",
        filename_template="same",
        reframe_mode="none",
    )

    assert not result.errors
    assert sorted(path.name for path in result.outputs) == ["same_2.mp4", "same_3.mp4"]
    assert not (tmp_path / "missing").exists()


def test_output_entry_keeps_the_basename_and_validates_only_the_folder(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "folder"
    _folder_link(link, outside)

    # The parent is trusted and canonicalized; the final name is not followed.
    assert ffmpeg.output_entry(link / "clip.mp4") == outside / "clip.mp4"
    assert ffmpeg.output_entry(tmp_path / "clip.mp4") == tmp_path / "clip.mp4"
    assert ffmpeg.output_entry("clip.mp4") == Path.cwd() / "clip.mp4"


def test_entry_exists_distinguishes_occupied_from_openable(
    tmp_path: Path,
) -> None:
    assert not ffmpeg.entry_exists(tmp_path / "nope.mp4")
    (tmp_path / "real.mp4").write_bytes(b"x")
    assert ffmpeg.entry_exists(tmp_path / "real.mp4")
    dangling = tmp_path / "dangling.mp4"
    _dangling_link(dangling, tmp_path / "missing")
    assert not dangling.exists()
    assert ffmpeg.entry_exists(dangling)


def test_web_export_refuses_a_dangling_output_folder(
    tmp_path: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    from clipper.pipeline import ExportResult
    from clipper.web import app as web_app
    from clipper.web.app import app

    client = TestClient(app, base_url="http://127.0.0.1:8765")
    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = root / "out"
    missing = root / "outside"
    _dangling_link(out, missing)
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))

    called: list[int] = []

    def fake_export(*args, **kwargs):
        called.append(1)
        return ExportResult()

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(_summary(video))

    response = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    )
    assert response.status_code == 400
    assert "folder" in response.text.lower()
    assert not missing.exists()
    assert called == []


def test_configured_output_dir_ignores_a_dangling_link(
    tmp_path: Path, monkeypatch
) -> None:
    from clipper.web import app as web_app

    root = tmp_path / "root"
    root.mkdir()
    out = root / "out"
    missing = root / "outside"
    _dangling_link(out, missing)
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    monkeypatch.setenv("CLIPPER_OUTPUT_DIR", str(out))

    assert web_app.configured_output_dir() is None
    assert not missing.exists()


def test_web_export_publishes_clips_inside_the_confined_folder(
    tmp_path: Path, monkeypatch
) -> None:
    """The desktop/CLI caller contract is unchanged for a genuine folder."""

    from fastapi.testclient import TestClient

    from clipper.pipeline import ExportResult
    from clipper.web import app as web_app
    from clipper.web.app import app

    client = TestClient(app, base_url="http://127.0.0.1:8765")
    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = root / "out"
    out.mkdir()
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))

    published = out / "clip.mp4"
    published.write_bytes(b"x")

    def fake_export(summary, output_dir, **kwargs):
        assert Path(output_dir) == out.resolve()
        return ExportResult(outputs=[published], clips_total=1)

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(_summary(video))

    job_id = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    ).json()["job_id"]

    import time

    deadline = time.time() + 5.0
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"done", "error", "cancelled"}:
            break
        time.sleep(0.02)
    assert job["status"] == "done"
    assert job["result"]["output"] == str(out.resolve())
    assert job["result"]["export"]["outputs"] == [str(published)]
