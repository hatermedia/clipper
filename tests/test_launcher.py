"""Tests for the separately stable launcher that closes the outage window.

These build the real launcher from source with the .NET Framework compiler and
run it as a separate process against disposable journal/install trees. They prove
the property the installed app cannot provide: recovery from a process that lives
outside the replaceable install directory.

Skipped on non-Windows hosts, where there is no launcher to build.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from clipper import update_activate, update_manifest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_SRC = ROOT / "packaging" / "launcher" / "ClipperLauncher.cs"
LAUNCHER_BUILD = ROOT / "packaging" / "launcher" / "build_launcher.ps1"

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="the launcher is a Windows PE"
)


@pytest.fixture(scope="session")
def launcher(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("launcher-bin")
    proc = subprocess.run(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(LAUNCHER_BUILD), "-OutputDir", str(out), "-Quiet",
        ],
        capture_output=True,
        text=True,
    )
    exe = out / "ClipperLauncher.exe"
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert exe.is_file()
    return exe


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _install(root: Path, tag: str) -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 20)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/core.pyd", tag.encode() * 10)
    return root


def _interrupted(tmp_path: Path) -> dict:
    # Mirror the real layout closely enough for the launcher's invariants:
    # the install folder is named Clipper and is not inside the state root.
    programs = tmp_path / "Programs"
    install = _install(programs / "Clipper", "old")
    staged = _install(tmp_path / "staged", "new")
    state = tmp_path / "state"
    state.mkdir()
    manifest = update_manifest.build_manifest(staged, "9.9.9")
    backup = state / "backup-9.9.9"
    os.replace(install, backup)
    update_activate._write_journal(
        update_activate.ActivationJournal(
            root=state,
            version="9.9.9",
            base_version="9.9.8",
            target_manifest_sha256=update_manifest.manifest_digest(manifest),
            install_dir=install,
            staging_dir=staged,
            backup_dir=backup,
            state=update_activate.STATE_SWAPPED,
        )
    )
    return {"install": install, "staged": staged, "state": state, "backup": backup}


def _run(exe: Path, state: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(exe), "--state-root", str(state)], capture_output=True, text=True
    )


def test_launcher_builds_to_a_small_out_of_tree_binary(launcher: Path) -> None:
    assert launcher.is_file()
    # A compact single PE; it must not be a script that can be edited in place.
    assert launcher.stat().st_size < 200_000
    assert launcher.suffix.lower() == ".exe"
    assert b"MZ" == launcher.read_bytes()[:2]


def test_launcher_restores_install_after_interruption(launcher: Path, tmp_path: Path) -> None:
    state = _interrupted(tmp_path)
    # Confirm the danger window first: no executable at the install path.
    assert not (state["install"] / "Clipper.exe").is_file()
    assert (state["backup"] / "Clipper.exe").is_file()

    proc = _run(launcher, state["state"])
    assert proc.returncode == 3, proc.stderr
    assert (state["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    assert not update_activate.journal_path(state["state"]).exists()
    assert not state["backup"].exists()


def test_launcher_is_idempotent(launcher: Path, tmp_path: Path) -> None:
    state = _interrupted(tmp_path)
    assert _run(launcher, state["state"]).returncode == 3
    assert _run(launcher, state["state"]).returncode == 0


def test_launcher_commits_a_complete_new_tree(launcher: Path, tmp_path: Path) -> None:
    state = _interrupted(tmp_path)
    os.replace(state["staged"], state["install"])
    proc = _run(launcher, state["state"])
    assert proc.returncode == 4, proc.stderr
    assert (state["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    assert not state["backup"].exists()


def test_launcher_clears_a_finished_journal(launcher: Path, tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    update_activate._write_journal(
        update_activate.ActivationJournal(
            root=state_dir,
            version="9.9.9",
            base_version="9.9.8",
            target_manifest_sha256="0" * 64,
            install_dir=tmp_path / "Clipper",
            staging_dir=tmp_path / "staged",
            backup_dir=state_dir / "backup-9.9.9",
            state=update_activate.STATE_COMMITTED,
        )
    )
    assert _run(launcher, state_dir).returncode == 0
    assert not update_activate.journal_path(state_dir).exists()


def test_launcher_does_nothing_without_a_journal(launcher: Path, tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    assert _run(launcher, state_dir).returncode == 0


def test_launcher_refuses_a_backup_outside_the_state_root(
    launcher: Path, tmp_path: Path
) -> None:
    """A tampered journal cannot point the backup at an arbitrary folder."""

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    programs = tmp_path / "Programs"
    install = _install(programs / "Clipper", "old")
    outside_backup = tmp_path / "elsewhere" / "backup-9.9.9"
    outside_backup.parent.mkdir(parents=True, exist_ok=True)
    os.replace(install, outside_backup)
    journal = {
        "schema": 1,
        "version": "9.9.9",
        "base_version": "9.9.8",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(install),
        "staging_dir": str(tmp_path / "s"),
        "backup_dir": str(outside_backup),
        "state": "swapped",
    }
    update_activate.journal_path(state_dir).write_text(json.dumps(journal), encoding="utf-8")

    proc = _run(launcher, state_dir)
    assert proc.returncode == 6
    # The real backup content was not moved into place.
    assert not install.is_dir()
    assert (outside_backup / "Clipper.exe").is_file()


def test_launcher_refuses_an_install_not_named_clipper(
    launcher: Path, tmp_path: Path
) -> None:
    """The install target must be a Clipper program folder, not an arbitrary path."""

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    wrong = tmp_path / "Programs" / "SomethingElse"
    _install(wrong, "x")
    backup = state_dir / "backup-9.9.9"
    _install(backup, "y")
    journal = {
        "schema": 1,
        "version": "9.9.9",
        "base_version": "9.9.8",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(wrong),
        "staging_dir": str(tmp_path / "s"),
        "backup_dir": str(backup),
        "state": "swapped",
    }
    update_activate.journal_path(state_dir).write_text(json.dumps(journal), encoding="utf-8")

    proc = _run(launcher, state_dir)
    assert proc.returncode == 6
    assert (wrong / "Clipper.exe").read_bytes() == b"x-EXE" * 20


def test_launcher_refuses_malformed_journal(launcher: Path, tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    update_activate.journal_path(state_dir).write_text("{not json", encoding="utf-8")
    assert _run(launcher, state_dir).returncode == 6


def test_launcher_requires_state_root(launcher: Path) -> None:
    proc = subprocess.run([str(launcher)], capture_output=True, text=True)
    assert proc.returncode == 7


def test_launcher_does_not_write_the_registry() -> None:
    """The launcher is not allowed to touch HKCU: recovery is filesystem only."""

    source = LAUNCHER_SRC.read_text(encoding="utf-8")
    assert "Microsoft.Win32" not in source
    assert "Registry" not in source
    assert "HKEY" not in source


def test_launcher_is_not_installed_or_wired_up() -> None:
    """It must stay a demonstrator until the release path adopts it deliberately."""

    nsi = (ROOT / "packaging" / "clipper.nsi").read_text(encoding="utf-8")
    assert "ClipperLauncher" not in nsi
    installer = (ROOT / "packaging" / "build_installer.ps1").read_text(encoding="utf-8")
    assert "ClipperLauncher" not in installer
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "ClipperLauncher" not in workflow


def test_launcher_depends_only_on_the_framework() -> None:
    """No third-party DLL next to the exe means no local DLL search surface."""

    source = LAUNCHER_SRC.read_text(encoding="utf-8")
    # Only the in-box System.Web.Extensions (JavaScriptSerializer) is referenced.
    assert "System.Web.Script.Serialization" in source
    for banned in ("DllImport", "LoadLibrary", "Assembly.Load"):
        assert banned not in source, banned
