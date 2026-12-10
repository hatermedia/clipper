"""Tests for journaled compact-update activation.

Every test runs against disposable synthetic install trees in ``tmp_path``. No
real Clipper install, registry value, shortcut, or user file is touched. Registry
writes are recorded rather than performed, because the module's writer is a
best-effort no-op outside Windows and must never affect the host during tests.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from clipper import signing, update, update_activate, update_manifest

requires_windows = pytest.mark.skipif(
    os.name != "nt", reason="activation is Windows-only by design"
)


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _make_install(root: Path, exe: bytes = b"OLD-EXE" * 100, version: str = "9.9.8") -> Path:
    _write(root, "Clipper.exe", exe)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/clipper/core.pyd", b"OLD-CORE" * 40)
    _write(root, "_internal/keep.dll", b"KEEP" * 50)
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\nCommit: abc\n".encode())
    return root


def _make_target(root: Path, exe: bytes = b"NEW-EXE" * 120) -> Path:
    _write(root, "Clipper.exe", exe)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/clipper/core.pyd", b"NEW-CORE" * 60)
    _write(root, "_internal/keep.dll", b"KEEP" * 50)
    _write(root, "BUILD_INFO.txt", b"Clipper 9.9.9\nCommit: def\n")
    return root


@pytest.fixture()
def layout(tmp_path: Path) -> dict:
    install = _make_install(tmp_path / "install")
    # Installer-generated file that no payload ships.
    _write(install, "Uninstall.exe", b"NSIS-UNINSTALLER")
    # A user file that must survive activation.
    _write(install, "bin/my-notes.txt", b"user data")

    staged = _make_target(tmp_path / "staged")
    manifest = update_manifest.build_manifest(staged, "9.9.9")
    state = tmp_path / "state"
    state.mkdir()
    return {"install": install, "staged": staged, "manifest": manifest, "state": state}


def _no_registry(monkeypatch) -> list:
    recorded: list = []
    monkeypatch.setattr(
        update_activate,
        "_write_registry_version",
        lambda install_dir, version: recorded.append((str(install_dir), version)),
    )
    return recorded


@pytest.fixture()
def recovery_key(monkeypatch):
    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (public,))
    return secret, public


def _write_signed_chain(
    state: Path,
    secret: bytes,
    *,
    base_dir: Path,
    target_manifest: dict,
    version: str = "9.9.9",
    base_version: str = "9.9.8",
    omit: tuple[str, ...] = ("Uninstall.exe", "bin/my-notes.txt"),
) -> None:
    """Write the signed envelope/base/checksums chain recovery verifies.

    The base manifest describes release payload only; installer-generated files
    and user files are deliberately not declared, exactly as the build does.
    """

    base_manifest = update_manifest.build_manifest(base_dir, base_version)
    if omit:
        base_manifest["files"] = [
            entry for entry in base_manifest["files"] if entry["path"] not in omit
        ]
        base_manifest["file_count"] = len(base_manifest["files"])
        base_manifest["total_bytes"] = sum(
            entry["size"] for entry in base_manifest["files"]
        )
    base_bytes = update_manifest.canonical_manifest_bytes(base_manifest)
    (state / f"ClipperManifest-{base_version}.json").write_bytes(base_bytes)
    envelope = {
        "schema": 1,
        "kind": "clipper-update-payload",
        "base_version": base_version,
        "target_version": version,
        "base_manifest_sha256": update_manifest.manifest_digest(base_manifest),
        "target_manifest_sha256": update_manifest.manifest_digest(target_manifest),
        "target_manifest": target_manifest,
    }
    envelope_bytes = update_manifest.canonical_manifest_bytes(envelope)
    (state / f"ClipperPayload-{version}.json").write_bytes(envelope_bytes)
    sums = (
        f"{hashlib.sha256(envelope_bytes).hexdigest()}  ClipperPayload-{version}.json\n"
        f"{hashlib.sha256(base_bytes).hexdigest()}  ClipperManifest-{base_version}.json\n"
    ).encode()
    (state / f"SHA256SUMS-{version}.txt").write_bytes(sums)
    (state / f"SHA256SUMS-{version}.txt.sig").write_bytes(
        signing.sign(secret, sums)
    )


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
@requires_windows
def test_activate_swaps_in_the_target_tree(layout, monkeypatch) -> None:
    recorded = _no_registry(monkeypatch)
    journal = update_activate.activate(
        layout["install"],
        layout["staged"],
        layout["manifest"],
        version="9.9.9",
        base_version="9.9.8",
        state_root=layout["state"],
    )
    assert journal.state == update_activate.STATE_COMMITTED
    # New payload is live.
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"NEW-EXE" * 120
    assert (layout["install"] / "_internal/clipper/core.pyd").read_bytes() == b"NEW-CORE" * 60
    # Registry version was updated, not guessed.
    assert recorded == [(str(layout["install"]), "9.9.9")]
    # Journal is cleared on success.
    assert update_activate.read_journal(layout["state"]) is None


@requires_windows
def test_activate_carries_forward_uninstaller_and_user_files(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    update_activate.activate(
        layout["install"], layout["staged"], layout["manifest"],
        version="9.9.9", base_version="9.9.8", state_root=layout["state"],
    )
    # NSIS-generated uninstaller survives so the app can still be uninstalled.
    assert (layout["install"] / "Uninstall.exe").read_bytes() == b"NSIS-UNINSTALLER"
    # A user file under bin/ survives.
    assert (layout["install"] / "bin/my-notes.txt").read_bytes() == b"user data"


@requires_windows
def test_activate_drops_stale_internal_payload(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    _write(layout["install"], "_internal/stale_module.pyd", b"STALE")
    update_activate.activate(
        layout["install"], layout["staged"], layout["manifest"],
        version="9.9.9", base_version="9.9.8", state_root=layout["state"],
    )
    # Stale bundle content is payload, not user data: it must not linger.
    assert not (layout["install"] / "_internal/stale_module.pyd").exists()


@requires_windows
def test_activate_does_not_overwrite_payload_with_stale_extra(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    # An old build had a root file the target also ships; the target wins.
    _write(layout["install"], "_internal/keep.dll", b"OLD-VERSION")
    update_activate.activate(
        layout["install"], layout["staged"], layout["manifest"],
        version="9.9.9", base_version="9.9.8", state_root=layout["state"],
    )
    assert (layout["install"] / "_internal/keep.dll").read_bytes() == b"KEEP" * 50


# --------------------------------------------------------------------------- #
# Refusals before any mutation
# --------------------------------------------------------------------------- #
@requires_windows
def test_activate_refuses_unowned_folder(tmp_path, layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    stranger = tmp_path / "stranger"
    _write(stranger, "Clipper.exe", b"not really clipper")
    _write(stranger, "notes.txt", b"important")
    with pytest.raises(update_activate.ActivationBlocked):
        update_activate.activate(
            stranger, layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    # Nothing was touched.
    assert (stranger / "notes.txt").read_bytes() == b"important"


@requires_windows
def test_activate_refuses_when_staging_does_not_match_manifest(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    _write(layout["staged"], "Clipper.exe", b"TAMPERED")
    with pytest.raises(update_activate.ActivationError):
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    # The original install is intact.
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100


@requires_windows
def test_activate_refuses_cross_volume_staging(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    monkeypatch.setattr(update_activate, "_same_volume", lambda a, b: False)
    with pytest.raises(update_activate.ActivationBlocked):
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )


@requires_windows
def test_activate_refuses_missing_staging_tree(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    with pytest.raises(update_activate.ActivationError):
        update_activate.activate(
            layout["install"], layout["state"] / "nope", layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )


@requires_windows
def test_activate_refuses_second_in_flight_journal(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    # Forge a mid-flight journal as if a previous attempt crashed.
    forged = update_activate.ActivationJournal(
        root=layout["state"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256="0" * 64, install_dir=layout["install"],
        staging_dir=layout["staged"], backup_dir=layout["state"] / "backup-x",
        state=update_activate.STATE_SWAPPED,
    )
    update_activate._write_journal(forged)
    with pytest.raises(update_activate.ActivationBlocked):
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    # And the install was not touched.
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100


# --------------------------------------------------------------------------- #
# Interruption and rollback
# --------------------------------------------------------------------------- #
@requires_windows
def test_activate_rolls_back_when_swap_fails(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    real_replace = update_activate._replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        # Let the first rename (install -> backup) succeed, fail the second.
        if calls["n"] == 2:
            raise OSError("simulated failure moving the staged tree")
        return real_replace(src, dst)

    monkeypatch.setattr(update_activate, "_replace", flaky_replace)
    with pytest.raises(update_activate.ActivationError):
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    monkeypatch.setattr(update_activate, "_replace", real_replace)
    # The original install came back.
    assert layout["install"].is_dir()
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100
    journal = update_activate.read_journal(layout["state"])
    assert journal is None or journal.state == update_activate.STATE_ROLLED_BACK


@requires_windows
def test_activate_rolls_back_when_verification_fails_after_swap(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    original_verify = update_activate._verify_tree
    calls = {"n": 0}

    def failing_verify(root, manifest, progress=None):
        calls["n"] += 1
        if calls["n"] == 2:  # the post-swap verification
            raise update_activate.ActivationError("simulated post-swap corruption")
        return original_verify(root, manifest, progress)

    monkeypatch.setattr(update_activate, "_verify_tree", failing_verify)
    with pytest.raises(update_activate.ActivationError):
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    monkeypatch.setattr(update_activate, "_verify_tree", original_verify)
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100


@requires_windows
def test_recovery_restores_backup_when_install_is_missing(
    tmp_path, layout, monkeypatch, recovery_key
) -> None:
    _no_registry(monkeypatch)
    _write_signed_chain(
        layout["state"], recovery_key[0],
        base_dir=layout["install"], target_manifest=layout["manifest"],
    )
    # Simulate a crash between "install -> backup" and "staged -> install".
    backup = layout["state"] / "backup-9.9.9"
    os.replace(layout["install"], backup)
    journal = update_activate.ActivationJournal(
        root=layout["state"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256="0" * 64, install_dir=layout["install"],
        staging_dir=layout["staged"], backup_dir=backup,
        state=update_activate.STATE_SWAPPED,
    )
    update_activate._write_journal(journal)

    assert update_activate.recovery_needed(layout["state"]) is True
    outcome = update_activate.recover_interrupted_activation(layout["state"])
    assert outcome == "rolled_back"
    assert layout["install"].is_dir()
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100
    assert update_activate.recovery_needed(layout["state"]) is False


@requires_windows
def test_recovery_commits_when_target_is_already_live(
    tmp_path, layout, monkeypatch, recovery_key
) -> None:
    _no_registry(monkeypatch)
    _write_signed_chain(
        layout["state"], recovery_key[0],
        base_dir=layout["install"], target_manifest=layout["manifest"],
    )
    # Simulate a crash after the swap and verification, before commit.
    backup = layout["state"] / "backup-9.9.9"
    os.replace(layout["install"], backup)
    os.replace(layout["staged"], layout["install"])
    journal = update_activate.ActivationJournal(
        root=layout["state"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256=update_manifest.manifest_digest(layout["manifest"]),
        install_dir=layout["install"], staging_dir=layout["staged"],
        backup_dir=backup, state=update_activate.STATE_VERIFIED,
    )
    update_activate._write_journal(journal)

    outcome = update_activate.recover_interrupted_activation(layout["state"])
    assert outcome == "committed"
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"NEW-EXE" * 120
    assert not backup.exists()


@requires_windows
def test_recovery_restores_backup_for_a_prepared_journal(
    layout, monkeypatch, recovery_key
) -> None:
    """A ``prepared`` journal means nothing was swapped in, so restore wins."""

    _no_registry(monkeypatch)
    _write_signed_chain(
        layout["state"], recovery_key[0],
        base_dir=layout["install"], target_manifest=layout["manifest"],
    )
    backup = layout["state"] / "backup-9.9.9"
    os.replace(layout["install"], backup)
    journal = update_activate.ActivationJournal(
        root=layout["state"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256="0" * 64, install_dir=layout["install"],
        staging_dir=layout["staged"], backup_dir=backup,
        state=update_activate.STATE_PREPARED,
    )
    update_activate._write_journal(journal)
    outcome = update_activate.recover_interrupted_activation(layout["state"])
    assert outcome == "rolled_back"
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100


@requires_windows
def test_recovery_is_a_noop_without_a_journal(layout) -> None:
    assert update_activate.recovery_needed(layout["state"]) is False
    assert update_activate.recover_interrupted_activation(layout["state"]) == "none"


@requires_windows
def test_recovery_prefers_backup_for_an_incomplete_swapped_tree(
    layout, monkeypatch, recovery_key
) -> None:
    """A ``swapped`` journal with an incomplete live tree must roll back."""

    _no_registry(monkeypatch)
    _write_signed_chain(
        layout["state"], recovery_key[0],
        base_dir=layout["install"], target_manifest=layout["manifest"],
    )
    # Only a backup remains and the install is missing: restore it.
    backup = layout["state"] / "backup-9.9.9"
    os.replace(layout["install"], backup)
    journal = update_activate.ActivationJournal(
        root=layout["state"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256="0" * 64, install_dir=layout["install"],
        staging_dir=layout["staged"], backup_dir=backup,
        state=update_activate.STATE_SWAPPED,
    )
    update_activate._write_journal(journal)
    outcome = update_activate.recover_interrupted_activation(layout["state"])
    assert outcome == "rolled_back"
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100


@requires_windows
def test_recovery_rolls_back_a_half_swapped_tree(
    layout, monkeypatch, recovery_key
) -> None:
    """Both trees present but the live one incomplete: restore the backup."""

    _no_registry(monkeypatch)
    _write_signed_chain(
        layout["state"], recovery_key[0],
        base_dir=layout["install"], target_manifest=layout["manifest"],
    )
    backup = layout["state"] / "backup-9.9.9"
    os.replace(layout["install"], backup)
    # A live tree that exists but is structurally incomplete (no marker file).
    _write(layout["install"], "Clipper.exe", b"PARTIAL")
    journal = update_activate.ActivationJournal(
        root=layout["state"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256="0" * 64, install_dir=layout["install"],
        staging_dir=layout["staged"], backup_dir=backup,
        state=update_activate.STATE_SWAPPED,
    )
    update_activate._write_journal(journal)
    outcome = update_activate.recover_interrupted_activation(layout["state"])
    assert outcome == "rolled_back"
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100


# --------------------------------------------------------------------------- #
# Journal and workspace mechanics
# --------------------------------------------------------------------------- #
@requires_windows
def test_journal_round_trips_through_disk(layout) -> None:
    journal = update_activate.ActivationJournal(
        root=layout["state"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256="a" * 64, install_dir=layout["install"],
        staging_dir=layout["staged"], backup_dir=layout["state"] / "b",
        state=update_activate.STATE_PREPARED,
    )
    update_activate._write_journal(journal)
    loaded = update_activate.read_journal(layout["state"])
    assert loaded is not None
    assert loaded.version == "9.9.9"
    assert loaded.state == update_activate.STATE_PREPARED
    assert loaded.install_dir == layout["install"]


def test_journal_rejects_malformed_content(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "activation.json").write_text("{not json", encoding="utf-8")
    assert update_activate.read_journal(state) is None


def test_journal_rejects_unknown_schema(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "activation.json").write_text(
        json.dumps({"schema": 99}), encoding="utf-8"
    )
    assert update_activate.read_journal(state) is None


def _journal_value(tmp_path: Path, **overrides) -> dict:
    value = {
        "schema": 1,
        "version": "9.9.9",
        "base_version": "9.9.8",
        "target_manifest_sha256": "a" * 64,
        "install_dir": str(tmp_path / "install"),
        "staging_dir": str(tmp_path / "staged"),
        "backup_dir": str(tmp_path / "backup-9.9.9"),
        "state": "prepared",
    }
    value.update(overrides)
    return value


def test_journal_rejects_an_unsafe_version(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "activation.json").write_text(
        json.dumps(_journal_value(tmp_path, version="../escape")), encoding="utf-8"
    )
    assert update_activate.read_journal(state) is None


def test_journal_rejects_relative_paths(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "activation.json").write_text(
        json.dumps(_journal_value(tmp_path, backup_dir="relative-backup")),
        encoding="utf-8",
    )
    assert update_activate.read_journal(state) is None


@requires_windows
def test_prepare_activation_root_is_same_volume(layout) -> None:
    root = update_activate.prepare_activation_root(
        layout["install"], "9.9.9", state_root=layout["state"]
    )
    assert root.is_dir()
    assert update_activate._same_volume(root, layout["install"])
    assert "9.9.9" in str(root)


def test_prepare_activation_root_rejects_unsafe_version(layout) -> None:
    for bad in ("../x", "9/9", "a\\b", "C:9"):
        with pytest.raises(update_activate.ActivationError):
            update_activate.prepare_activation_root(layout["install"], bad)


# --------------------------------------------------------------------------- #
# Helper generation
# --------------------------------------------------------------------------- #
def test_helper_script_waits_for_pid_then_activates(layout, tmp_path: Path) -> None:
    lines = update_activate.helper_script_lines(
        install_dir=layout["install"],
        activation_call=["Write-ActivationLog 'activate now'"],
        wait_pid=4242,
        log_path=tmp_path / "activate.log",
        relaunch_exe=layout["install"] / "Clipper.exe",
    )
    text = "\n".join(lines)
    assert "Get-Process -Id $targetPid" in text
    assert "activate now" in text
    assert "Start-Process" in text
    # The wait must come before the activation call.
    assert text.index("Get-Process") < text.index("activate now")


def test_helper_script_omits_relaunch_when_not_requested(layout, tmp_path: Path) -> None:
    lines = update_activate.helper_script_lines(
        install_dir=layout["install"],
        activation_call=["Write-ActivationLog 'activate now'"],
        wait_pid=0,
        log_path=tmp_path / "activate.log",
    )
    assert not any("Start-Process" in line for line in lines)


def test_activation_supported_matches_platform() -> None:
    assert update_activate.activation_supported() == (os.name == "nt")


@requires_windows
def test_owned_install_requires_marker_and_executable(layout) -> None:
    assert update_activate._is_owned_install_dir(layout["install"]) is True
    (layout["install"] / "_internal/clipper/__init__.py").unlink()
    assert update_activate._is_owned_install_dir(layout["install"]) is False


# --------------------------------------------------------------------------- #
# Bounded first-rename retry and machine-readable failure facts
# --------------------------------------------------------------------------- #
def _locked_error(code: int) -> OSError:
    """An OSError shaped like a Windows sharing/lock failure."""

    error = OSError(13, "The process cannot access the file", None, code)
    error.winerror = code
    return error


@requires_windows
def test_first_rename_retries_a_transient_lock(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    monkeypatch.setattr(update_activate, "_FIRST_RENAME_DELAYS", (0.0,) * 4)
    real_replace = update_activate._replace
    calls = {"n": 0}

    def flaky(source, destination):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _locked_error(32)
        return real_replace(source, destination)

    monkeypatch.setattr(update_activate, "_replace", flaky)
    journal = update_activate.activate(
        layout["install"], layout["staged"], layout["manifest"],
        version="9.9.9", base_version="9.9.8", state_root=layout["state"],
    )
    assert journal.state == update_activate.STATE_COMMITTED
    # Three attempts at the first rename (install -> backup), then the single
    # unretried move of the verified stage into place.
    assert calls["n"] == 4
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"NEW-EXE" * 120


@requires_windows
def test_first_rename_does_not_retry_a_permanent_error(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    calls = {"n": 0}

    def broken(source, destination):
        calls["n"] += 1
        raise _locked_error(2)  # file not found: retrying cannot help

    monkeypatch.setattr(update_activate, "_replace", broken)
    with pytest.raises(update_activate.ActivationError) as info:
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    assert calls["n"] == 1
    assert info.value.winerror == 2
    assert info.value.rename_attempts == 1
    # The install never moved and the journal records a clean rollback.
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100
    journal = update_activate.read_journal(layout["state"])
    assert journal is not None and journal.state == update_activate.STATE_ROLLED_BACK


@requires_windows
def test_first_rename_gives_up_after_the_bound(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    monkeypatch.setattr(update_activate, "_FIRST_RENAME_DELAYS", (0.0,) * 4)
    calls = {"n": 0}

    def always_locked(source, destination):
        calls["n"] += 1
        raise _locked_error(5)

    monkeypatch.setattr(update_activate, "_replace", always_locked)
    with pytest.raises(update_activate.ActivationError) as info:
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    assert calls["n"] == update_activate._FIRST_RENAME_ATTEMPTS
    assert info.value.winerror == 5
    assert info.value.rename_attempts == update_activate._FIRST_RENAME_ATTEMPTS
    assert info.value.phase == update_activate.STATE_PREPARED
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100


@requires_windows
def test_failure_after_the_swap_reports_the_phase_it_reached(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)

    def boom(*args, **kwargs):
        raise RuntimeError("simulated carry-forward failure")

    monkeypatch.setattr(update_activate, "_carry_forward", boom)
    with pytest.raises(RuntimeError) as info:
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        )
    assert info.value.phase == update_activate.STATE_VERIFIED
    # The rollback restored the base tree.
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"OLD-EXE" * 100
    journal = update_activate.read_journal(layout["state"])
    assert journal is not None and journal.state == update_activate.STATE_ROLLED_BACK


@requires_windows
def test_precondition_failure_reports_no_phase(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    with pytest.raises(update_activate.ActivationBlocked) as info:
        update_activate.activate(
            layout["install"], layout["staged"], layout["manifest"],
            version="9.9.8", base_version="9.9.9", state_root=layout["state"],
        )
    assert info.value.phase is None


# --------------------------------------------------------------------------- #
# Measured progress for the updater card
# --------------------------------------------------------------------------- #
@requires_windows
def test_activate_reports_measured_byte_progress(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    seen: list[tuple[str, int, int]] = []
    journal = update_activate.activate(
        layout["install"], layout["staged"], layout["manifest"],
        version="9.9.9", base_version="9.9.8", state_root=layout["state"],
        progress=lambda action, done, total: seen.append((action, done, total)),
    )
    assert journal.state == update_activate.STATE_COMMITTED
    actions = [action for action, _done, _total in seen]
    for expected in (
        update_activate.PROGRESS_VERIFY_STAGED,
        update_activate.PROGRESS_SWAP,
        update_activate.PROGRESS_VERIFY_LIVE,
        update_activate.PROGRESS_INSTALL,
    ):
        assert expected in actions, actions

    # Measured phases announce their real total first and finish exactly at it.
    for action in (
        update_activate.PROGRESS_VERIFY_STAGED,
        update_activate.PROGRESS_VERIFY_LIVE,
        update_activate.PROGRESS_INSTALL,
    ):
        values = [(done, total) for name, done, total in seen if name == action]
        assert values[0][0] == 0
        assert values[0][1] > 0
        assert values[-1] == (values[0][1], values[0][1])

    # The swap is a phase marker, never a fabricated percentage.
    assert [(done, total) for name, done, total in seen
            if name == update_activate.PROGRESS_SWAP] == [(0, 0)]


@requires_windows
def test_activate_without_progress_behaves_identically(layout, monkeypatch) -> None:
    _no_registry(monkeypatch)
    journal = update_activate.activate(
        layout["install"], layout["staged"], layout["manifest"],
        version="9.9.9", base_version="9.9.8", state_root=layout["state"],
    )
    assert journal.state == update_activate.STATE_COMMITTED
    assert (layout["install"] / "Clipper.exe").read_bytes() == b"NEW-EXE" * 120
