"""Tests for the rollback-only recovery launcher.

The launcher is defensive by construction: it cannot commit, cannot delete
recursively, and cannot be steered by a mutable journal to touch anything outside
the provisioned transaction root.

These tests build the real launcher with the in-box .NET Framework compiler and
run it as a separate process against disposable fixtures under ``tmp_path``. The
regression tests encode the trust defects found in review (arbitrary recursive
delete, marker-only commit, redirected install target) and fail if they return.

Skipped on non-Windows hosts.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_BUILD = ROOT / "packaging" / "launcher" / "build_launcher.ps1"
LAUNCHER_SRC = ROOT / "packaging" / "launcher" / "ClipperLauncher.cs"

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the launcher is a Windows PE")


@pytest.fixture(scope="session")
def launcher(tmp_path_factory) -> Path:
    """Build once per test session from the current source.

    The build is keyed to the source file's mtime so a stale cached binary from an
    earlier edit can never be exercised by these tests.
    """

    out = tmp_path_factory.mktemp("launcher-bin")
    stamp = out / ".source-mtime"
    source_mtime = str(LAUNCHER_SRC.stat().st_mtime_ns)
    exe = out / "ClipperLauncher.exe"

    if exe.is_file() and stamp.is_file() and stamp.read_text() == source_mtime:
        return exe

    proc = subprocess.run(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(LAUNCHER_BUILD), "-OutputDir", str(out), "-Quiet",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert exe.is_file()
    stamp.write_text(source_mtime)
    return exe


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _payload(root: Path, tag: str, version: str = "0.9.9") -> Path:
    """A tree that satisfies the provenance check."""

    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 20)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\nCommit: {tag}\n".encode())
    return root


def _journal(root: Path, **fields) -> None:
    import json

    base = {
        "schema": 1,
        "version": "0.9.9",
        "base_version": "0.9.8",
        "target_manifest_sha256": "0" * 64,
        "install_dir": "",
        "staging_dir": "",
        "backup_dir": "",
        "state": "swapped",
        "started": 0,
        "updated": 0,
    }
    base.update(fields)
    _write(root, "activation.json", json.dumps(base).encode())


def _run(exe: Path, install: Path, txn: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(exe), "--install-dir", str(install), "--transaction-root", str(txn)],
        capture_output=True,
        text=True,
    )


def _layout(tmp_path: Path) -> dict:
    install = tmp_path / "Programs" / "Clipper"
    # The parent must exist: the launcher refuses a missing install parent
    # rather than creating directories on a guess.
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir(parents=True)
    return {"install": install, "txn": txn}


# --------------------------------------------------------------------------- #
# Rollback works
# --------------------------------------------------------------------------- #
def test_restores_backup_when_install_path_is_empty(launcher: Path, tmp_path: Path) -> None:
    at = _layout(tmp_path)
    backup = _payload(at["txn"] / "backup-9.9.9", "good", "0.9.8")
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(backup),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    assert proc.returncode == 3, proc.stderr
    assert (at["install"] / "Clipper.exe").read_bytes() == b"good-EXE" * 20
    assert not backup.exists()


def test_incomplete_install_is_quarantined_not_deleted(launcher: Path, tmp_path: Path) -> None:
    at = _layout(tmp_path)
    # A half-written live tree: reject-worthy but must be retained, not destroyed.
    _write(at["install"], "Clipper.exe", b"PARTIAL")
    backup = _payload(at["txn"] / "backup-9.9.9", "good", "0.9.8")
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(backup),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    assert proc.returncode == 3, proc.stderr
    assert (at["install"] / "Clipper.exe").read_bytes() == b"good-EXE" * 20
    # The partial tree was moved aside, never deleted. The quarantine name is
    # derived from the journal's own version token.
    retained = at["txn"] / "retained-0.9.9"
    assert retained.is_dir()
    assert (retained / "Clipper.exe").read_bytes() == b"PARTIAL"


def test_healthy_install_is_left_completely_alone(launcher: Path, tmp_path: Path) -> None:
    at = _layout(tmp_path)
    _payload(at["install"], "live", "0.9.9")
    backup = _payload(at["txn"] / "backup-9.9.9", "old", "0.9.8")
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(backup),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    assert proc.returncode == 0
    # No commit, no cleanup: both trees are untouched.
    assert (at["install"] / "Clipper.exe").read_bytes() == b"live-EXE" * 20
    assert backup.is_dir()


def test_is_idempotent_after_rollback(launcher: Path, tmp_path: Path) -> None:
    at = _layout(tmp_path)
    backup = _payload(at["txn"] / "backup-9.9.9", "good", "0.9.8")
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(backup),
        staging_dir=str(at["txn"] / "staged-abc"),
    )
    assert _run(launcher, at["install"], at["txn"]).returncode == 3
    assert _run(launcher, at["install"], at["txn"]).returncode == 0


def test_no_journal_is_a_no_op(launcher: Path, tmp_path: Path) -> None:
    at = _layout(tmp_path)
    _payload(at["install"], "live", "0.9.9")
    assert _run(launcher, at["install"], at["txn"]).returncode == 0


# --------------------------------------------------------------------------- #
# Trust defects from review must stay fixed
# --------------------------------------------------------------------------- #
def test_never_deletes_user_data_named_like_a_backup(
    launcher: Path, tmp_path: Path
) -> None:
    """Regression for F1: basename 'backup-*' must not authorize deletion."""

    at = _layout(tmp_path)
    _payload(at["install"], "live", "0.9.9")   # healthy: previously hit the commit path
    victim = at["txn"] / "backup-library"      # user data beside the journal
    _write(victim, "library.json", b'{"clips": []}')
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(victim),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    assert proc.returncode == 0
    assert victim.is_dir()
    assert (victim / "library.json").is_file()


def test_marker_files_alone_cannot_commit_or_discard_a_backup(
    launcher: Path, tmp_path: Path
) -> None:
    """Regression for F2: a junk tree with markers must not displace the backup."""

    at = _layout(tmp_path)
    _write(at["install"], "Clipper.exe", b"NOT-A-REAL-BUILD")
    _write(at["install"], "_internal/clipper/__init__.py", b"x")
    # Deliberately no BUILD_INFO: provenance is incomplete.
    backup = _payload(at["txn"] / "backup-9.9.9", "good", "0.9.8")
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(backup),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    # Rollback happens, but nothing is deleted and the backup is the thing kept.
    assert proc.returncode == 3
    assert (at["install"] / "Clipper.exe").read_bytes() == b"good-EXE" * 20
    # The junk tree is retained, not destroyed.
    assert (at["txn"] / "retained-0.9.9" / "Clipper.exe").read_bytes() == b"NOT-A-REAL-BUILD"


def test_journal_cannot_redirect_the_install_target(launcher: Path, tmp_path: Path) -> None:
    """Regression for F3: a journal naming another \\Clipper is refused."""

    at = _layout(tmp_path)
    elsewhere = tmp_path / "attacker" / "Clipper"
    elsewhere.mkdir(parents=True)
    backup = _payload(at["txn"] / "backup-9.9.9", "good", "0.9.8")
    _journal(
        at["txn"],
        install_dir=str(elsewhere),          # disagrees with the anchor
        backup_dir=str(backup),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    assert proc.returncode == 6
    assert not (elsewhere / "Clipper.exe").exists()
    assert backup.is_dir()


def test_backup_outside_transaction_root_is_refused(
    launcher: Path, tmp_path: Path
) -> None:
    at = _layout(tmp_path)
    outside = _payload(tmp_path / "elsewhere" / "backup-9.9.9", "good", "0.9.8")
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(outside),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    assert proc.returncode == 6
    assert outside.is_dir()
    assert not at["install"].exists()


def test_backup_without_provenance_is_refused(launcher: Path, tmp_path: Path) -> None:
    at = _layout(tmp_path)
    # Right name, right place, but no BUILD_INFO: not credible evidence.
    bogus = at["txn"] / "backup-9.9.9"
    _write(bogus, "Clipper.exe", b"junk")
    _journal(
        at["txn"],
        install_dir=str(at["install"]),
        backup_dir=str(bogus),
        staging_dir=str(at["txn"] / "staged-abc"),
    )

    proc = _run(launcher, at["install"], at["txn"])
    assert proc.returncode == 6
    assert not at["install"].exists()
    assert bogus.is_dir()


def test_unsafe_version_token_is_refused(launcher: Path, tmp_path: Path) -> None:
    at = _layout(tmp_path)
    backup = _payload(at["txn"] / "backup-9.9.9", "good", "0.9.8")
    _journal(
        at["txn"],
        version="../../escape",
        install_dir=str(at["install"]),
        backup_dir=str(backup),
        staging_dir=str(at["txn"] / "staged-abc"),
    )
    assert _run(launcher, at["install"], at["txn"]).returncode == 6


# --------------------------------------------------------------------------- #
# Argument surface
# --------------------------------------------------------------------------- #
def test_requires_both_anchors(launcher: Path, tmp_path: Path) -> None:
    assert subprocess.run([str(launcher)], capture_output=True).returncode == 7
    only_install = subprocess.run(
        [str(launcher), "--install-dir", str(tmp_path / "Clipper")], capture_output=True
    )
    assert only_install.returncode == 7


def test_install_folder_must_be_named_clipper(launcher: Path, tmp_path: Path) -> None:
    txn = tmp_path / "txn"
    txn.mkdir()
    wrong = tmp_path / "Programs" / "OtherApp"
    wrong.mkdir(parents=True)
    proc = subprocess.run(
        [str(launcher), "--install-dir", str(wrong), "--transaction-root", str(txn)],
        capture_output=True,
    )
    assert proc.returncode == 6


def test_nested_anchors_are_refused(launcher: Path, tmp_path: Path) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    nested = install / "txn"
    nested.mkdir()
    proc = subprocess.run(
        [str(launcher), "--install-dir", str(install), "--transaction-root", str(nested)],
        capture_output=True,
    )
    assert proc.returncode == 6


# --------------------------------------------------------------------------- #
# Source-level guarantees
# --------------------------------------------------------------------------- #
def test_launcher_has_no_recursive_delete() -> None:
    source = LAUNCHER_SRC.read_text(encoding="utf-8")
    assert "Delete(true)" not in source
    assert "Delete(, true)" not in source
    assert "Directory.Delete" not in source


def test_launcher_has_no_commit_path() -> None:
    source = LAUNCHER_SRC.read_text(encoding="utf-8")
    # No adoption of a new tree, and no journal mutation.
    assert "state == \"committed\"" not in source
    assert "STATE_COMMITTED" not in source
    assert "File.Delete" not in source
    assert "File.WriteAll" not in source
    assert "WriteAllText" not in source


def test_launcher_does_not_write_the_registry() -> None:
    source = LAUNCHER_SRC.read_text(encoding="utf-8")
    for banned in ("Microsoft.Win32", "Registry", "HKEY"):
        assert banned not in source


def test_launcher_refuses_reparse_points() -> None:
    source = LAUNCHER_SRC.read_text(encoding="utf-8")
    assert "FileAttributes.ReparsePoint" in source
    assert "HasReparse" in source


def test_launcher_is_not_wired_into_the_installer() -> None:
    nsi = (ROOT / "packaging" / "clipper.nsi").read_text(encoding="utf-8")
    assert "ClipperLauncher" not in nsi
    installer = (ROOT / "packaging" / "build_installer.ps1").read_text(encoding="utf-8")
    assert "ClipperLauncher" not in installer
