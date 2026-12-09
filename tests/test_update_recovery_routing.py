"""Tests that pin activation-recovery intent and its structural limit.

The point of these tests is not that recovery works (the activation tests cover
that). It is that recovery is only sound when invoked from outside the install
directory, and that nothing in the shipped launchers pretends otherwise.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import pytest

from clipper import signing, update, update_activate, update_manifest

ROOT = Path(__file__).resolve().parents[1]
requires_windows = pytest.mark.skipif(
    os.name != "nt", reason="activation is Windows-only by design"
)


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _install(root: Path, tag: str) -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 40)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/core.pyd", f"{tag}".encode() * 30)
    return root


def _enter_window(tmp_path: Path, secret: bytes) -> dict:
    """Reproduce the exact state after the install->backup rename, before swap."""

    install = _install(tmp_path / "install", "old")
    staged = _install(tmp_path / "staged", "new")
    state = tmp_path / "state"
    state.mkdir()
    manifest = update_manifest.build_manifest(staged, "9.9.9")
    base_manifest = update_manifest.build_manifest(install, "9.9.8")
    base_bytes = update_manifest.canonical_manifest_bytes(base_manifest)
    (state / "ClipperManifest-9.9.8.json").write_bytes(base_bytes)
    envelope = {
        "schema": 1,
        "kind": "clipper-update-payload",
        "base_version": "9.9.8",
        "target_version": "9.9.9",
        "base_manifest_sha256": update_manifest.manifest_digest(base_manifest),
        "target_manifest_sha256": update_manifest.manifest_digest(manifest),
        "target_manifest": manifest,
    }
    envelope_bytes = update_manifest.canonical_manifest_bytes(envelope)
    (state / "ClipperPayload-9.9.9.json").write_bytes(envelope_bytes)
    sums = (
        f"{hashlib.sha256(envelope_bytes).hexdigest()}  ClipperPayload-9.9.9.json\n"
        f"{hashlib.sha256(base_bytes).hexdigest()}  ClipperManifest-9.9.8.json\n"
    ).encode()
    (state / "SHA256SUMS-9.9.9.txt").write_bytes(sums)
    (state / "SHA256SUMS-9.9.9.txt.sig").write_bytes(signing.sign(secret, sums))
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


@pytest.fixture()
def recovery_key(monkeypatch):
    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (public,))
    return secret


@requires_windows
def test_no_executable_is_reachable_during_the_swap_window(tmp_path: Path, recovery_key) -> None:
    """This is the concrete reason recovery cannot depend on Clipper.exe."""

    state = _enter_window(tmp_path, recovery_key)
    assert not state["install"].is_dir()
    assert not (state["install"] / "Clipper.exe").is_file()
    # The executable exists, but only inside the backup directory.
    assert (state["backup"] / "Clipper.exe").is_file()


@requires_windows
def test_recovery_is_possible_from_the_state_root(tmp_path: Path, recovery_key) -> None:
    state = _enter_window(tmp_path, recovery_key)
    assert update_activate.recovery_needed(state["state"]) is True
    assert update_activate.recover_interrupted_activation(state["state"]) == "rolled_back"
    assert (state["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 40
    assert update_activate.recovery_needed(state["state"]) is False


def test_desktop_main_does_not_call_recovery() -> None:
    """Recovery must not be wired to a launcher that cannot run in the window.

    Wiring it into the app would cover only the benign interruptions and imply a
    safety guarantee that does not hold when the install directory is empty. If
    this test starts failing, the recovery design has changed and the activation
    documentation must change with it.
    """

    desktop_source = (ROOT / "src" / "clipper" / "desktop.py").read_text(encoding="utf-8")
    assert "recover_pending_activation" not in desktop_source
    assert "recover_interrupted_activation" not in desktop_source


def test_only_the_activation_module_owns_journal_writes() -> None:
    """The journal is written only by the activation module.

    Rather than pattern-matching call sites (fragile, and it produced false
    positives on unrelated write calls), this asserts the positive fact: the
    activation module is the only one that writes ``activation.json``, and the
    recovery paths treat it as read-only input.
    """

    activation = (ROOT / "src" / "clipper" / "update_activate.py").read_text(encoding="utf-8")
    assert "activation.json" in activation
    # The writer lives in the activation module and writes through _write_journal.
    assert "_write_journal" in activation

    for name in ("update.py", "update_recovery.py", "cli.py"):
        text = (ROOT / "src" / "clipper" / name).read_text(encoding="utf-8")
        # No journal write: the module must not call a write on the journal path.
        for line in text.splitlines():
            if "activation.json" in line and any(
                verb in line for verb in ("write_text(", "write_bytes(", ".unlink(")
            ):
                raise AssertionError(f"{name} writes the journal: {line.strip()}")


def test_recovery_module_never_writes_or_deletes() -> None:
    source = (ROOT / "src" / "clipper" / "update_recovery.py").read_text(encoding="utf-8")
    assert "activation.json" in source  # it reads the journal
    for banned in ("write_bytes(", "write_text(", "unlink(", "os.remove", "rmtree"):
        assert banned not in source, banned
    # The only mutation is the restore rename.
    assert "os.replace(" in source


def test_recovery_entry_point_is_documented_as_unwired() -> None:
    """The public wrapper must say it has no caller, so future work is explicit."""

    source = (ROOT / "src" / "clipper" / "update.py").read_text(encoding="utf-8")
    start = source.index("def recover_pending_activation()")
    # Take the whole function up to the next top-level definition.
    remainder = source[start + len("def recover_pending_activation()"):]
    match = re.search(r"\n(?:def |class |@)", remainder)
    end = start + len("def recover_pending_activation()") + (match.start() if match else len(remainder))
    body = source[start:end]
    assert "NOT wired" in body
    assert "supervisor" in body.lower()


def test_activation_support_gate_is_platform_bound() -> None:
    assert update_activate.activation_supported() == (os.name == "nt")


@requires_windows
def test_interrupted_window_without_journal_is_not_silently_recovered(tmp_path: Path) -> None:
    """With no journal, an empty install is not guessed at."""

    install = _install(tmp_path / "install", "old")
    os.replace(install, tmp_path / "backup")
    state = tmp_path / "state"
    state.mkdir()
    assert update_activate.recovery_needed(state) is False
    assert update_activate.recover_interrupted_activation(state) == "none"
    # Nothing was recreated from guesswork.
    assert not install.exists()
