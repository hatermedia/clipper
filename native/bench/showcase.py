"""Stage the website walkthrough from generated footage in a new folder.

From the repository root on Windows, with Pillow and FFmpeg available:

    cargo build --locked --bins --features capture
    python native/bench/showcase.py D:/staging/clipper-demo

Review every staged image and the video before using them. Never publish the
work directory: scan records contain local paths. This script takes no input
footage and never writes to the site or the installed profile.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def stage(folder: Path, binaries: Path) -> None:
    cli = binaries / "clipper.exe"
    desktop = binaries / "clipper-desktop.exe"
    require(cli.is_file() and desktop.is_file(), "Build the capture binaries first")
    folder.mkdir(parents=True)
    work = folder / "work"
    profile = work / "profile"
    profile.mkdir(parents=True)
    env = os.environ.copy()
    env.pop("CLIPPER_SHARED_HOME", None)
    env["CLIPPER_NATIVE_HOME"] = str(profile)

    def run(*args: str | Path) -> bytes:
        result = subprocess.run(
            args, env=env, check=True, timeout=600, cwd=work, stdout=subprocess.PIPE
        )
        return result.stdout

    def command(*args: str | Path) -> dict:
        return json.loads(run(cli, "--quiet", *args))

    require(b"--capture-dir" in run(desktop, "--help"), "Use --features capture")
    recording = work / "Summit Run.mp4"
    run(sys.executable, Path(__file__).with_name("road.py").resolve(), recording)
    scan = command("scan", recording, "--before", "3", "--after", "3")
    require(len(scan["clips"]) == 7, "Review the new scan before changing the walkthrough")
    pick = scan["clips"][2]
    require(pick["peak"] == 14.25, "Expected the second checkpoint")
    key = scan["id"]
    edited = command(
        "edit", key, "--revision", str(scan["revision"]), "--clip", "1", "--keep", "false"
    )
    command(
        "edit", key, "--revision", str(edited["revision"]), "--clip", "3",
        "--note", "Second gate. Keep the chime in the cut.", "--tags", "ridge, checkpoint",
    )
    preferences = {
        "schema": 1,
        "viewer_fraction": 0.62,
        "detection": scan["settings"],
        "export": {"format": "vertical", "hardware": "cpu", "audio_track": 1},
    }
    (profile / "preferences.json").write_text(json.dumps(preferences), encoding="utf-8")
    images = work / "images"
    run(
        desktop, "--scan-id", key, "--capture-dir", images,
        "--width", "1120", "--height", "736", "--scale", "1.25",
        "--views", "next,next,trim,tighten,save-trim,export-current",
    )
    require(not (images / "capture-error.txt").exists(), "Capture failed, inspect work/images")
    saved = command("library", key)["clips"][2]
    require((saved["start"], saved["end"]) == (12.75, 15.75), "Unexpected trim")
    result = command(
        "export", key, "--clip", "3", "--output", work / "out", "--format", "vertical",
        "--hardware", "cpu", "--audio-track", "1",
    )
    require(
        len(result["outputs"]) == 1 and not result["errors"] and not result["warnings"]
        and not result["cancelled"] and not result.get("history_error"),
        "Check export results before using this sample",
    )
    video = result["outputs"][0]["path"]
    info = command("probe", video)
    require(
        (info["width"], info["height"], info["audio_tracks"]) == (1080, 1920, 1)
        and abs(info["duration"] - 3) < 0.05,
        "Unexpected video or audio format",
    )
    media = folder / "media"
    media.mkdir()
    for source, name in [
        ("02-next", "review"), ("04-tighten", "trim"), ("06-export-current", "framing")
    ]:
        shutil.copyfile(images / f"{source}.png", media / f"preview-{name}.png")
    shutil.copyfile(video, media / "checkpoint.mp4")
    run(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n", "-i", video,
        "-map_metadata", "-1", "-frames:v", "1", "-vf", "scale=540:960",
        "-q:v", "2", "-update", "1", media / "checkpoint.jpg",
    )
    print("Review the three screenshots, poster and three-second export in media/.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--binaries", type=Path, default=Path("target/debug"))
    args = parser.parse_args()
    stage(args.output.resolve(), args.binaries.resolve())
