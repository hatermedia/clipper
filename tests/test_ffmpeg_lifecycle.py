from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from clipper import ffmpeg
from clipper.config import Cancelled, FFmpegBinaries
from clipper.models import ClipWindow, MediaInfo


def _wait_for_active(count: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ffmpeg.active_process_count() == count:
            return True
        time.sleep(0.01)
    return False


def test_terminate_active_processes_stops_child_and_clears_registry() -> None:
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            ffmpeg._run([sys.executable, "-c", "import time; time.sleep(30)"])
        except BaseException as exc:  # pragma: no cover - diagnostic path
            errors.append(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert _wait_for_active(1), "child process was not registered"
        ffmpeg.terminate_active_processes()
        thread.join(5.0)
        assert not thread.is_alive()
        assert not errors
        assert ffmpeg.active_process_count() == 0
    finally:
        ffmpeg.terminate_active_processes()


def test_timeout_kills_child_and_does_not_leak() -> None:
    with pytest.raises(ffmpeg.FFmpegError, match="timed out"):
        ffmpeg._run(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=0.2,
        )
    assert ffmpeg.active_process_count() == 0


def test_cancel_terminates_owned_child_and_raises_cancelled() -> None:
    stop = threading.Event()
    errors: list[BaseException] = []

    def cancel() -> bool:
        return stop.is_set()

    def worker() -> None:
        try:
            ffmpeg._run(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cancel=cancel,
            )
        except BaseException as exc:  # pragma: no cover - diagnostic path
            errors.append(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert _wait_for_active(1), "child process was not registered"
        stop.set()
        thread.join(5.0)
        assert not thread.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], Cancelled)
        assert ffmpeg.active_process_count() == 0
    finally:
        ffmpeg.terminate_active_processes()


def test_cancel_is_not_reported_as_a_codec_failure(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    target = tmp_path / "clip.mp4"

    def cancelled_run(cmd, timeout=None, *, cwd=None, cancel=None):
        raise Cancelled("cancelled by user")

    monkeypatch.setattr(ffmpeg, "_run", cancelled_run)
    monkeypatch.setattr(ffmpeg, "probe_media", _video_info)
    with pytest.raises(Cancelled):
        ffmpeg.render_clip(
            source,
            ClipWindow(start=0.0, end=1.0, peak=0.5, score=0.9),
            target,
            bins=FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
        )
    assert not target.exists()
    assert not list(tmp_path.glob(".*.part.*"))


def test_atomic_publish_never_replaces_an_existing_output(tmp_path: Path) -> None:
    target = tmp_path / "clip.mp4"
    target.write_bytes(b"original")
    staging = tmp_path / "staging.mp4"
    staging.write_bytes(b"new")

    with pytest.raises(FileExistsError):
        ffmpeg.atomic_publish(staging, target)

    assert target.read_bytes() == b"original"
    assert staging.read_bytes() == b"new"  # caller still owns the temp


def test_publish_unique_uses_the_collision_suffix(tmp_path: Path) -> None:
    target = tmp_path / "clip.mp4"
    target.write_bytes(b"original")
    staging = tmp_path / "staging.mp4"
    staging.write_bytes(b"new")

    published = ffmpeg.publish_unique(staging, target)

    assert published.name == "clip_2.mp4"
    assert published.read_bytes() == b"new"
    assert target.read_bytes() == b"original"


def test_concurrent_publishers_keep_both_outputs(tmp_path: Path) -> None:
    base = tmp_path / "clip.mp4"
    temps = []
    for index in range(2):
        temp = tmp_path / f"staging{index}.mp4"
        temp.write_bytes(f"video-{index}".encode())
        temps.append(temp)

    barrier = threading.Barrier(2)
    published: list[Path] = []
    errors: list[BaseException] = []

    def worker(temp: Path) -> None:
        try:
            barrier.wait(timeout=5)
            published.append(ffmpeg.publish_unique(temp, base))
        except BaseException as exc:  # pragma: no cover - diagnostic path
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(temp,)) for temp in temps]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5.0)

    assert not errors
    assert sorted(path.name for path in published) == ["clip.mp4", "clip_2.mp4"]
    assert {path.read_bytes() for path in published} == {b"video-0", b"video-1"}
    assert base.read_bytes() in {b"video-0", b"video-1"}


def _video_info(path, *args, **kwargs):
    return MediaInfo(str(path), 1.0, video_start=0.0)


@pytest.mark.parametrize(
    ("precise", "has_audio", "duration", "message"),
    [
        (False, False, 1.0, "audio"),
        (True, False, 1.0, "audio"),
        (True, True, 2.0, "duration"),
        (False, True, 0.0, "duration"),
    ],
)
def test_invalid_render_is_discarded_before_publication(
    tmp_path: Path, monkeypatch, precise, has_audio, duration, message,
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"original")
    info = MediaInfo(str(source), 3.0, has_audio=True, video_start=0.0)
    target = tmp_path / "clip.mp4"

    def fake_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"incomplete")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def probe(path, *args, **kwargs):
        assert path != source and path != target
        return MediaInfo(str(path), duration, has_audio=has_audio, video_start=0.0)

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    monkeypatch.setattr(ffmpeg, "probe_media", probe)
    with pytest.raises(ffmpeg.FFmpegError, match=message):
        ffmpeg.render_clip(
            source, ClipWindow(0, 1, 0.5, 1), target, reencode=precise, source_info=info,
            bins=FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
        )
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize("during_render", [False, True])
def test_replaced_source_cannot_publish_a_cut(
    tmp_path: Path, monkeypatch, during_render: bool,
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"original" if during_render else b"replacement")
    info = MediaInfo(str(source), 1.0, size_bytes=8, video_start=0.0 if during_render else None)

    def fake_run(cmd, **kwargs):
        assert during_render
        source.write_bytes(b"replacement")
        Path(cmd[-1]).write_bytes(b"cut")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    monkeypatch.setattr(ffmpeg, "probe_media", _video_info)
    with pytest.raises(ffmpeg.FFmpegError, match="changed since the scan"):
        ffmpeg.render_clip(
            source, ClipWindow(0, 1, 0.5, 1), tmp_path / "clip.mp4", source_info=info,
            bins=FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
        )
    assert list(tmp_path.iterdir()) == [source]


def test_render_failure_does_not_delete_another_jobs_output(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    target = tmp_path / "clip.mp4"
    target.write_bytes(b"previous-job-output")

    def failing_run(cmd, timeout=None, *, cwd=None, cancel=None):
        Path(cmd[-1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(cmd, 1, "", "encoder exploded")

    monkeypatch.setattr(ffmpeg, "_run", failing_run)
    monkeypatch.setattr(ffmpeg, "probe_media", _video_info)
    with pytest.raises(ffmpeg.FFmpegError):
        ffmpeg.render_clip(
            source,
            ClipWindow(start=0.0, end=1.0, peak=0.5, score=0.9),
            target,
            bins=FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
        )

    assert target.read_bytes() == b"previous-job-output"
    assert not list(tmp_path.glob(".*.part.*"))


def test_render_success_publishes_without_clobbering(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    target = tmp_path / "clip.mp4"
    target.write_bytes(b"previous-job-output")

    def successful_run(cmd, timeout=None, *, cwd=None, cancel=None):
        Path(cmd[-1]).write_bytes(b"fresh-render")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ffmpeg, "_run", successful_run)
    monkeypatch.setattr(ffmpeg, "probe_media", _video_info)
    published, used_reencode = ffmpeg.render_clip(
        source,
        ClipWindow(start=0.0, end=1.0, peak=0.5, score=0.9),
        target,
        bins=FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
    )

    assert published.name == "clip_2.mp4"
    assert published.read_bytes() == b"fresh-render"
    assert target.read_bytes() == b"previous-job-output"
    assert used_reencode is False


def test_thumbnail_failure_preserves_previous_file_and_cleans_partial(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    target = tmp_path / "thumb.jpg"
    target.write_bytes(b"old-jpeg")

    def failing_checked(cmd, timeout=None):
        Path(cmd[-1]).write_bytes(b"partial")
        raise ffmpeg.FFmpegError("thumbnail extraction failed")

    monkeypatch.setattr(ffmpeg, "_checked", failing_checked)
    with pytest.raises(ffmpeg.FFmpegError):
        ffmpeg.make_thumbnail(
            source,
            1.0,
            target,
            bins=FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
        )

    assert target.read_bytes() == b"old-jpeg"
    assert not list(tmp_path.glob(".*.part.*"))


def test_thumbnail_success_still_overwrites_intentionally(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    target = tmp_path / "thumb.jpg"
    target.write_bytes(b"old-jpeg")

    def successful_checked(cmd, timeout=None):
        Path(cmd[-1]).write_bytes(b"new-jpeg")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ffmpeg, "_checked", successful_checked)
    ffmpeg.make_thumbnail(
        source,
        1.0,
        target,
        bins=FFmpegBinaries(Path("ffmpeg"), Path("ffprobe")),
    )

    assert target.read_bytes() == b"new-jpeg"
    assert not list(tmp_path.glob(".*.part.*"))
