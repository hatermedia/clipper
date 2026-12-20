"""Decode actual generated media to check framing, stream choice and timing."""

from __future__ import annotations

import json
import subprocess
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from clipper import ffmpeg
from clipper.config import FFmpegBinaries, FFmpegNotFound, find_ffmpeg
from clipper.detect import story
from clipper.models import ClipWindow
from clipper.reframe import center_plan, plan_reframe


@pytest.fixture(scope="module")
def bins() -> FFmpegBinaries:
    try:
        return find_ffmpeg()
    except FFmpegNotFound:
        pytest.skip("ffmpeg is not available")


def run(bins: FFmpegBinaries, *args: str | Path) -> bytes:
    return subprocess.run(
        [bins.ffmpeg, "-nostdin", "-v", "error", "-threads", "2", *args],
        check=True, stdout=subprocess.PIPE, timeout=30,
    ).stdout


def probe(bins: FFmpegBinaries, path: Path) -> dict:
    return json.loads(subprocess.run(
        [
            bins.ffprobe, "-v", "error", "-show_streams", "-show_chapters",
            "-show_format", "-of", "json", path,
        ],
        check=True, stdout=subprocess.PIPE, timeout=30,
    ).stdout)


@pytest.mark.parametrize("rotated", [False, True])
def test_picture_geometry_across_preview_scan_and_export(
    rotated: bool, bins: FFmpegBinaries, tmp_path: Path,
) -> None:
    # The 720x576 recording displays at 16:9. The central gray band occupies
    # a square on screen, so only the full-frame view should have white edges.
    source = tmp_path / "wide.mp4"
    run(
        bins, "-f", "lavfi", "-i", "color=white:size=720x576:rate=12:duration=2",
        "-vf", "drawbox=x=156:y=0:w=408:h=576:color=gray:t=fill,setsar=64/45",
        "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", source,
    )
    if rotated:
        portrait = tmp_path / "portrait.mp4"
        try:
            run(bins, "-display_rotation", "90", "-i", source, "-c", "copy", portrait)
        except subprocess.CalledProcessError:
            # Older FFmpeg builds set the matrix via the rotate metadata tag.
            run(bins, "-y", "-i", source, "-c", "copy", "-metadata:s:v:0", "rotate=90", portrait)
        source = portrait

    info = ffmpeg.probe_media(source, bins)
    assert (info.width, info.height) == ((576, 720) if rotated else (720, 576))
    size = (180, 320) if rotated else (320, 180)
    thumb = ffmpeg.make_thumbnail(source, 0, tmp_path / "frame.jpg", width=size[0], bins=bins)
    proxy = ffmpeg.make_proxy(source, tmp_path / "proxy.mp4", width=size[0], bins=bins, threads=2)
    for path in (proxy, thumb):
        stream = probe(bins, path)["streams"][0]
        assert (stream["width"], stream["height"]) == size
        assert stream.get("sample_aspect_ratio", "1:1") == "1:1"

    full, hud = story._contact_sheet(source, 0.0, 1.5, tmp_path / "full.jpg", bins)
    for path, height in ((full, 360), (hud, 96)):
        grid = story.cv2.imread(str(path))
        assert grid.shape == (3 * height, 3 * 640, 3)
        line = grid[height // 2, :640, 0]
        # Count the picture inside the bars. The separate HUD image contains
        # 88% of the original width and 26% of the height, before padding.
        expected_width = ((202, 183) if rotated else (640, 581))[path == hud]
        visible = np.flatnonzero(line > 50)
        assert len(visible) == pytest.approx(expected_width, abs=3)
        assert (visible[0] + visible[-1]) / 2 == pytest.approx(319.5, abs=1)
        assert int(line[320]) > 115

    action = plan_reframe(source, 0, 1, 320, 320)
    for plan in (action, center_plan(source, 320, 320)):
        assert (plan.crop_width, plan.crop_height) == ((576, 404) if rotated else (404, 576))

    for mode in ("pad", "crop", "action"):
        w, h = size if mode == "pad" else (320, 320)
        target, encoded = ffmpeg.render_clip(
            source, ClipWindow(0.0, 1.0, 0.5, 1.0), tmp_path / f"{mode}.mp4",
            bins=bins, threads=2, target_width=w, target_height=h,
            fit="pad" if mode == "pad" else "crop",
            reframe_plan=action if mode == "action" else None,
        )
        assert encoded
        stream = probe(bins, target)["streams"][0]
        assert (stream["width"], stream["height"]) == (w, h)
        assert stream["sample_aspect_ratio"] == "1:1"
        pixels = run(
            bins, "-i", target, "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-",
        )
        frame = np.frombuffer(pixels, np.uint8).reshape((h, w))
        line = frame[:, w // 2] if rotated else frame[h // 2, :]
        expected = 255 if mode == "pad" else 128
        assert abs(int(line[10]) - expected) < 12
        assert abs(int(line[-11]) - expected) < 12
        assert abs(int(line[len(line) // 2]) - 128) < 12


def test_first_audio_track_keeps_its_delay_and_private_tags_stay_out_of_exports(
    bins: FFmpegBinaries, tmp_path: Path,
) -> None:
    source = tmp_path / "two tracks.mkv"
    metadata = tmp_path / "chapters.txt"
    metadata.write_text(
        ";FFMETADATA1\ntitle=private-title\ncomment=private-comment\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2500\ntitle=private-chapter\n",
        encoding="utf-8",
    )
    run(
        bins, "-f", "lavfi", "-i", "color=blue:s=320x180:r=24:d=3",
        "-itsoffset", "1", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=3",
        "-f", "ffmetadata", "-i", metadata,
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map_chapters", "3",
        "-map_metadata", "3", "-metadata:s:a:0", "title=private-audio",
        "-metadata:s:v:0", "handler_name=private-video",
        "-ac:a:1", "2", "-disposition:a:0", "0", "-disposition:a:1", "default",
        "-c:v", "libx264", "-threads", "2", "-c:a", "pcm_s16le", source,
    )
    original = probe(bins, source)
    assert original["chapters"] and "private-audio" in json.dumps(original)
    assert original["streams"][2]["disposition"]["default"]
    wav = ffmpeg.extract_audio(source, tmp_path / "analysis.wav", bins, duration=3.0)
    with wave.open(str(wav), "rb") as f:
        assert f.getframerate() == 16000 and f.getnchannels() == 1
        analysis = np.frombuffer(f.readframes(f.getnframes()), "<i2")

    def check_tone(samples: np.ndarray, delay: float) -> None:
        # The default stereo track is 880 Hz with no silence. The selected
        # first track is 440 Hz and starts one second into the recording.
        onset = int(delay * 16000)
        assert np.max(np.abs(samples[:onset - 1600])) < 100
        tone = samples[onset + 1600:onset + 9600]
        assert len(tone) == 8000 and np.max(tone) > 1000
        assert np.count_nonzero((tone[:-1] < 0) & (tone[1:] >= 0)) == pytest.approx(220, abs=2)

    check_tone(analysis, 1.0)
    for precise, suffix in ((False, ".mkv"), (True, ".mp4")):
        deadline = time.monotonic() + 30
        path, encoded = ffmpeg.render_clip(
            source, ClipWindow(0.25, 2.5, 1.3, 1.0), tmp_path / f"cut{suffix}",
            reencode=precise, bins=bins, threads=2,
            cancel=lambda: time.monotonic() >= deadline,
        )
        assert encoded == precise
        output = probe(bins, path)
        assert not output["chapters"] and "private-" not in json.dumps(output)
        assert [s["codec_type"] for s in output["streams"]] == ["video", "audio"]
        assert output["streams"][1]["channels"] == 1
        if precise:
            pcm = run(bins, "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-")
            check_tone(np.frombuffer(pcm, "<i2"), 0.75)


def test_delayed_picture_keeps_opening_sound_and_the_actual_end_of_the_cut(
    bins: FFmpegBinaries, tmp_path: Path,
) -> None:
    # Audio plays before the first picture. A second beep and a white frame
    # occur together at recording time 2 s. Neither belongs in the short cut.
    source = tmp_path / "late picture.mp4"
    run(
        bins, "-itsoffset", "1", "-f", "lavfi", "-i",
        "color=blue:s=320x180:r=20:d=3,drawbox=color=white:t=fill:enable='between(t,1,1.48)'",
        "-f", "lavfi", "-i",
        "aevalsrc='if(between(t,0.5,0.75)+between(t,2,2.5),0.35*sin(2*PI*440*t),0)':s=48000:d=4",
        "-c:v", "libx264", "-threads", "2", "-g", "20", "-c:a", "aac",
        "-aac_coder", "twoloop", "-fps_mode", "passthrough", source,
    )
    info = ffmpeg.probe_media(source, bins)
    assert info.video_start == pytest.approx(1)
    proxy = ffmpeg.make_proxy(
        source, tmp_path / "proxy.mp4", fps=4, bins=bins, threads=2, video_start=info.video_start
    )
    pixels = run(bins, "-i", proxy, "-vf", "scale=8:8,format=gray", "-f", "rawvideo", "-")
    centers = np.frombuffer(pixels, np.uint8).reshape((-1, 8, 8))[:, 4, 4]
    assert np.all(centers[:4] < 10)
    assert np.all(centers[4:8] > 15) and np.all(centers[4:8] < 100)
    assert centers[8] > 150
    # The flash at 2 s must not steer a crop ending at 1.8 s. Frame numbers
    # start at the first picture, one second into this recording.
    plan = plan_reframe(source, 0.4, 1.8, 320, 320, video_start=info.video_start)
    assert plan.reason == "center crop"
    assert plan.samples[1].time == pytest.approx(0.85, abs=0.05)
    assert all(0 <= sample.time < 1.4 for sample in plan.samples)
    for mode in ("copy", "pad", "crop"):
        for end in (1.8, 3.25):
            size = 0 if mode == "copy" else 320
            deadline = time.monotonic() + 30
            path, encoded = ffmpeg.render_clip(
                source, ClipWindow(0.4, end, 1.3, 1.0), tmp_path / f"{mode}-{end}.mp4",
                bins=bins, threads=2, target_width=size, target_height=size, fit=mode,
                cancel=lambda: time.monotonic() >= deadline,
            )
            assert encoded == (mode != "copy")
            video = run(
                bins, "-i", path, "-map", "0:V:0", "-vf",
                "fps=20:start_time=0,scale=8:8,format=gray", "-f", "rawvideo", "-",
            )
            frames = np.frombuffer(video, np.uint8).reshape((-1, 8, 8))
            centers = frames[:, 4, 4]
            audio = run(
                bins, "-i", path, "-map", "0:a:0", "-af", "aresample=async=1000:first_pts=0",
                "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
            )
            samples = np.frombuffer(audio, "<i2")
            beeps = np.flatnonzero(np.abs(samples) > 3500) / 16000
            assert beeps.size and beeps[0] == pytest.approx(0.1, abs=0.04), mode
            if encoded:
                assert centers[0] < 10 and centers[16] > 15
            flashes = np.flatnonzero(centers > 150) / 20
            if end < 2:
                assert not flashes.size and beeps[-1] < 0.4
            else:
                assert flashes[0] == pytest.approx(1.6, abs=0.06)
                assert beeps[beeps > 1][0] == pytest.approx(flashes[0], abs=0.06)
    assert type(info).from_dict(info.to_dict()).video_start == pytest.approx(1)
    with pytest.raises(ffmpeg.FFmpegError, match="first video frame"):
        ffmpeg.render_clip(
            source, ClipWindow(0, 0.7, 0.5, 1), tmp_path / "audio-only.mp4", bins=bins,
        )
    assert not (tmp_path / "audio-only.mp4").exists()
