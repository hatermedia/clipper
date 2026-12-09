"""Regression tests for canonical release checksum assembly.

Synthetic fixtures only. No installer, launcher, model, or release build runs.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "release_checksums.py"

PINNED = {
    "ffmpeg-abc123.tar.gz": b"ffmpeg-source-bytes",
    "x264-def456.tar.gz": b"x264-source-bytes",
    "x265-ghi789.tar.gz": b"x265-source-bytes",
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _layout(tmp_path: Path) -> dict:
    packaging = tmp_path / "packaging"
    packaging.mkdir()
    release = tmp_path / "release"
    source_dir = release / "ffmpeg-source"
    source_dir.mkdir(parents=True)

    manifest_lines = ["FFmpeg corresponding-source manifest", ""]
    for name, data in PINNED.items():
        (source_dir / name).write_bytes(data)
        manifest_lines += [
            "Staged file:",
            f"release\\ffmpeg-source\\{name}",
            "SHA-256:",
            _sha(data),
            "",
        ]
    manifest = packaging / "FFMPEG_SOURCE_MANIFEST.txt"
    manifest.write_text("\n".join(manifest_lines), encoding="utf-8")

    artifacts = {}
    for name in (
        "ClipperSetup-1.2.3.exe",
        "clipper-1.2.3-windows-x64-native.zip",
        "ClipperManifest-1.2.3.json",
    ):
        path = release / name
        path.write_bytes(name.encode("ascii"))
        artifacts[name] = path
    return {
        "release": release,
        "source_dir": source_dir,
        "manifest": manifest,
        "artifacts": artifacts,
        "version": "1.2.3",
    }


def _run(layout: dict, *extra: str) -> subprocess.CompletedProcess[str]:
    args = [
        sys.executable,
        str(SCRIPT),
        "build",
        "--release-dir", str(layout["release"]),
        "--version", layout["version"],
        "--source-manifest", str(layout["manifest"]),
    ]
    for name in layout["artifacts"]:
        args += ["--artifact", str(layout["release"] / name)]
    args += list(extra)
    return subprocess.run(args, capture_output=True, text=True, cwd=str(ROOT))


def test_build_emits_canonical_bare_names_and_manifest(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    (layout["release"] / "SHA256SUMS.txt").write_text(
        "\n".join(
            [
                f"{_sha(PINNED['ffmpeg-abc123.tar.gz'])}  ffmpeg-source/ffmpeg-abc123.tar.gz",
                f"{_sha(PINNED['x264-def456.tar.gz'])}  x264-def456.tar.gz",
                f"{_sha(PINNED['x265-ghi789.tar.gz'])}  x265-ghi789.tar.gz",
                "0" * 64 + "  FFMPEG_SOURCE_MANIFEST.txt",
                "0" * 64 + "  ClipperSetup-0.9.9.exe",
            ]
        )
        + "\n",
        encoding="ascii",
    )
    # A stale signature must not survive the rewrite.
    (layout["release"] / "SHA256SUMS.txt.sig").write_text("deadbeef\n", encoding="ascii")
    (layout["release"] / "SHA256SUMS-1.2.3.txt.sig").write_text("deadbeef\n", encoding="ascii")

    proc = _run(layout)
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["source_manifest_copied"] is True
    assert sorted(report["removed_signatures"]) == [
        "SHA256SUMS-1.2.3.txt.sig",
        "SHA256SUMS.txt.sig",
    ]

    versioned = layout["release"] / "SHA256SUMS-1.2.3.txt"
    generic = layout["release"] / "SHA256SUMS.txt"
    assert versioned.read_bytes() == generic.read_bytes()
    text = versioned.read_text(encoding="ascii")
    assert "ffmpeg-source/" not in text
    assert "ClipperSetup-0.9.9.exe" not in text
    lines = [line for line in text.splitlines() if line]
    names = [line.split("  ", 1)[1] for line in lines]
    assert names[:4] == [
        "ffmpeg-abc123.tar.gz",
        "x264-def456.tar.gz",
        "x265-ghi789.tar.gz",
        "FFMPEG_SOURCE_MANIFEST.txt",
    ]
    assert names[4:] == [
        "ClipperSetup-1.2.3.exe",
        "clipper-1.2.3-windows-x64-native.zip",
        "ClipperManifest-1.2.3.json",
    ]
    assert len({name.casefold() for name in names}) == len(names)
    assert (layout["release"] / "FFMPEG_SOURCE_MANIFEST.txt").read_bytes() == layout[
        "manifest"
    ].read_bytes()
    for line in lines:
        digest, name = line.split("  ", 1)
        path = layout["release"] / "ffmpeg-source" / name
        if not path.is_file():
            path = layout["release"] / name
        assert _sha(path.read_bytes()) == digest, name
    assert not (layout["release"] / "SHA256SUMS.txt.sig").exists()


def test_build_works_without_a_preseeded_checksum_file(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    proc = _run(layout)
    assert proc.returncode == 0, proc.stderr
    assert (layout["release"] / "SHA256SUMS.txt").is_file()
    assert (layout["release"] / "SHA256SUMS-1.2.3.txt").is_file()


def test_duplicate_basename_is_rejected(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    (layout["release"] / "SHA256SUMS.txt").write_text(
        "\n".join(
            [
                f"{_sha(PINNED['ffmpeg-abc123.tar.gz'])}  ffmpeg-source/ffmpeg-abc123.tar.gz",
                f"{_sha(PINNED['ffmpeg-abc123.tar.gz'])}  ffmpeg-abc123.tar.gz",
            ]
        )
        + "\n",
        encoding="ascii",
    )
    proc = _run(layout)
    assert proc.returncode == 1
    assert "duplicate checksum basename" in proc.stderr


def test_unknown_or_unsafe_checksum_entry_is_rejected(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    for bad in ("../escape.tar.gz", "x265-old.tar.gz", "C:\\windows\\evil.exe"):
        (layout["release"] / "SHA256SUMS.txt").write_text(
            f"{'0' * 64}  {bad}\n", encoding="ascii"
        )
        proc = _run(layout)
        assert proc.returncode == 1, bad
        assert "unsafe checksum entry" in proc.stderr or "unknown or stale" in proc.stderr


def test_stale_or_unpinned_tarball_in_source_dir_is_rejected(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    (layout["source_dir"] / "x265-old.tar.gz").write_bytes(b"stale")
    proc = _run(layout)
    assert proc.returncode == 1
    assert "unpinned/stale file" in proc.stderr


def test_pinned_source_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    (layout["source_dir"] / "x264-def456.tar.gz").write_bytes(b"tampered")
    proc = _run(layout)
    assert proc.returncode == 1
    assert "does not match the source manifest" in proc.stderr


def test_partial_or_disagreeing_checksum_files_are_rejected(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    (layout["release"] / "SHA256SUMS.txt").write_text(
        f"{_sha(PINNED['ffmpeg-abc123.tar.gz'])}  ffmpeg-abc123.tar.gz\n",
        encoding="ascii",
    )
    (layout["release"] / "SHA256SUMS-1.2.3.txt").write_text(
        f"{_sha(PINNED['x264-def456.tar.gz'])}  x264-def456.tar.gz\n",
        encoding="ascii",
    )
    proc = _run(layout)
    assert proc.returncode == 1
    assert "disagree about" in proc.stderr


def test_missing_source_folder_is_refused(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    import shutil

    shutil.rmtree(layout["source_dir"])
    proc = _run(layout)
    assert proc.returncode == 1
    assert "GPL source folder is missing" in proc.stderr
