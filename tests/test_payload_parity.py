"""Tests for the same-build payload manifest and install parity gate.

Runs the real ``packaging/check_payload_parity.py`` script against disposable
trees. It also exercises the parity comparison directly so failure classes are
distinguishable (missing vs corrupted vs unexpected extra).
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "check_payload_parity.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_payload_parity", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["check_payload_parity"] = module
    spec.loader.exec_module(module)
    return module


parity = _load()


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture()
def dist(tmp_path: Path) -> Path:
    root = tmp_path / "desktop-dist" / "Clipper"
    _write(root, "Clipper.exe", b"EXE" * 200)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/clipper/core.pyd", b"CORE" * 100)
    _write(root, "bin/ffmpeg.exe", b"FFMPEG" * 50)
    _write(root, "licenses/MIT.txt", b"MIT license\n")
    _write(root, "README.txt", b"Clipper 9.9.9 - Windows x64\n")
    _write(root, "BUILD_INFO.txt", b"Clipper 9.9.9\n")
    return root


@pytest.fixture()
def installed(tmp_path: Path, dist: Path) -> Path:
    """An installed tree equal to the payload plus NSIS-generated files."""

    target = tmp_path / "install"
    for path in dist.rglob("*"):
        if path.is_file():
            relative = path.relative_to(dist).as_posix()
            _write(target, relative, path.read_bytes())
    _write(target, "Uninstall.exe", b"NSIS-UNINSTALLER")
    return target


# --------------------------------------------------------------------------- #
# Manifest generation
# --------------------------------------------------------------------------- #
def test_manifest_covers_every_payload_file(dist: Path) -> None:
    manifest = parity.build_release_manifest(dist, "9.9.9")
    paths = {entry["path"] for entry in manifest["files"]}
    assert "Clipper.exe" in paths
    assert "_internal/clipper/core.pyd" in paths
    assert "bin/ffmpeg.exe" in paths
    assert manifest["version"] == "9.9.9"


def test_manifest_excludes_installer_generated_files(tmp_path: Path, dist: Path) -> None:
    # Even if Uninstall.exe somehow exists in the staging tree, it is excluded:
    # no release payload ships it, and a compact plan must never mention it.
    _write(dist, "Uninstall.exe", b"SHOULD-NOT-BE-LISTED")
    manifest = parity.build_release_manifest(dist, "9.9.9")
    paths = {entry["path"] for entry in manifest["files"]}
    assert "Uninstall.exe" not in paths


def test_manifest_is_deterministic(dist: Path) -> None:
    first = parity.build_release_manifest(dist, "9.9.9")
    second = parity.build_release_manifest(dist, "9.9.9")
    from clipper.update_manifest import canonical_manifest_bytes

    assert canonical_manifest_bytes(first) == canonical_manifest_bytes(second)


def test_manifest_refuses_empty_tree(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(parity.ParityError):
        parity.build_release_manifest(empty, "9.9.9")


def test_manifest_refuses_missing_tree(tmp_path: Path) -> None:
    with pytest.raises(parity.ParityError):
        parity.build_release_manifest(tmp_path / "nope", "9.9.9")


# --------------------------------------------------------------------------- #
# Parity checks
# --------------------------------------------------------------------------- #
def test_parity_passes_for_exact_install(dist: Path, installed: Path) -> None:
    manifest = parity.build_release_manifest(dist, "9.9.9")
    report = parity.check_parity(manifest, installed)
    assert report["ok"] is True, report
    assert report["missing"] == []
    assert report["corrupted"] == []
    # The generated uninstaller is allowed and reported separately.
    assert report["installer_generated_extras"] == ["Uninstall.exe"]
    assert report["unexpected_extras"] == []


def test_parity_flags_missing_file(dist: Path, installed: Path) -> None:
    (installed / "_internal/clipper/core.pyd").unlink()
    manifest = parity.build_release_manifest(dist, "9.9.9")
    report = parity.check_parity(manifest, installed)
    assert report["ok"] is False
    assert report["missing"] == ["_internal/clipper/core.pyd"]


def test_parity_flags_corrupted_file(dist: Path, installed: Path) -> None:
    _write(installed, "Clipper.exe", b"DIFFERENT" * 200)
    manifest = parity.build_release_manifest(dist, "9.9.9")
    report = parity.check_parity(manifest, installed)
    assert report["ok"] is False
    assert report["corrupted"] == ["Clipper.exe"]


def test_parity_flags_same_size_different_bytes(dist: Path, installed: Path) -> None:
    original = (installed / "Clipper.exe").read_bytes()
    _write(installed, "Clipper.exe", b"Z" * len(original))
    manifest = parity.build_release_manifest(dist, "9.9.9")
    report = parity.check_parity(manifest, installed)
    assert report["ok"] is False
    assert "Clipper.exe" in report["corrupted"]


def test_parity_flags_unexpected_extra(dist: Path, installed: Path) -> None:
    _write(installed, "_internal/rogue.dll", b"unknown")
    manifest = parity.build_release_manifest(dist, "9.9.9")
    report = parity.check_parity(manifest, installed)
    assert report["ok"] is False
    assert report["unexpected_extras"] == ["_internal/rogue.dll"]


def test_parity_allows_user_files_outside_the_payload_contract(
    dist: Path, installed: Path
) -> None:
    """A user file at the root is an extra, so it fails strict parity.

    Parcel parity is a *release gate*, not a client check: it must run on a
    clean install. This pins that intent so a later change cannot quietly make
    the gate tolerant of drift.
    """

    _write(installed, "notes.txt", b"user note")
    manifest = parity.build_release_manifest(dist, "9.9.9")
    report = parity.check_parity(manifest, installed)
    assert report["ok"] is False
    assert "notes.txt" in report["unexpected_extras"]


# --------------------------------------------------------------------------- #
# CLI behaviour
# --------------------------------------------------------------------------- #
def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )


def test_cli_writes_manifest_and_verifies(tmp_path: Path, dist: Path, installed: Path) -> None:
    out = tmp_path / "manifest.json"
    proc = _run(["manifest", "--dist", str(dist), "--version", "9.9.9", "--out", str(out)])
    assert proc.returncode == 0, proc.stderr
    assert out.is_file()
    payload = json.loads(proc.stdout)
    assert payload["excluded_installer_generated"] == ["Uninstall.exe"]

    verify = _run(["verify", "--manifest", str(out), "--installed", str(installed)])
    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert json.loads(verify.stdout)["ok"] is True


def test_cli_verify_fails_on_drift(tmp_path: Path, dist: Path, installed: Path) -> None:
    out = tmp_path / "manifest.json"
    _run(["manifest", "--dist", str(dist), "--version", "9.9.9", "--out", str(out)])
    _write(installed, "Clipper.exe", b"TAMPERED")
    verify = _run(["verify", "--manifest", str(out), "--installed", str(installed)])
    assert verify.returncode == 1
    assert json.loads(verify.stdout)["ok"] is False


def test_cli_verify_rejects_hand_edited_manifest(
    tmp_path: Path, dist: Path, installed: Path
) -> None:
    out = tmp_path / "manifest.json"
    _run(["manifest", "--dist", str(dist), "--version", "9.9.9", "--out", str(out)])

    # A human edits a recorded hash to match a changed file; canonical-form
    # check must catch that the bytes no longer match the generated form.
    value = json.loads(out.read_text(encoding="utf-8"))
    value["files"][0]["sha256"] = "0" * 64
    out.write_text(json.dumps(value, indent=2), encoding="utf-8")

    verify = _run(["verify", "--manifest", str(out), "--installed", str(installed)])
    assert verify.returncode == 2
    assert "canonical form" in verify.stderr


def test_cli_verify_reports_missing_installed_dir(tmp_path: Path, dist: Path) -> None:
    out = tmp_path / "manifest.json"
    _run(["manifest", "--dist", str(dist), "--version", "9.9.9", "--out", str(out)])
    verify = _run(["verify", "--manifest", str(out), "--installed", str(tmp_path / "nope")])
    assert verify.returncode == 1


def test_manifest_matches_what_the_compactor_would_consume(
    tmp_path: Path, dist: Path
) -> None:
    """The manifest the release gate writes is the same shape the updater reads."""

    from clipper.update_manifest import load_manifest, write_manifest

    manifest = parity.build_release_manifest(dist, "9.9.9")
    out = tmp_path / "m.json"
    write_manifest(out, manifest)
    reloaded = load_manifest(out)
    assert reloaded["file_count"] == manifest["file_count"]
    assert reloaded["files"] == manifest["files"]
