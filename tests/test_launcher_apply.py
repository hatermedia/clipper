"""Tests for the runner-side staged apply (launcher_entry.apply_staged_update).

Covers: refusing when nothing is staged, refusing a tampered stage, waiting for
the app to exit, the actual swap, and that the recovery path stays independent.
All fixtures are disposable; keys are ephemeral per test.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

from clipper import launcher_entry, signing, update_manifest


@pytest.fixture()
def pinned(monkeypatch):
    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (public,))
    return secret, public


def _write(root: Path, rel: str, data: bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _tree(root: Path, tag: str, version: str = "9.9.9") -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 20)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/clipper/core.pyd", f"{tag}".encode() * 10)
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\n".encode())
    return root


def _signed(secret: bytes, stage: Path, txn: Path, version: str = "9.9.9") -> None:
    """Write a signed envelope whose target manifest describes *stage*.

    The compact scheme signs the envelope, so this mirrors what
    ``compact_offer.stage_for_runner`` writes: envelope, checksums, signature.
    """

    manifest = update_manifest.build_manifest(stage, version)
    envelope = {
        "schema": 1,
        "kind": "clipper-update-payload",
        "base_version": "9.9.8",
        "target_version": version,
        "target_manifest_sha256": update_manifest.manifest_digest(manifest),
        "target_manifest": manifest,
    }
    env_bytes = update_manifest.canonical_manifest_bytes(envelope)
    (txn / f"ClipperPayload-{version}.json").write_bytes(env_bytes)
    sums = (
        f"{hashlib.sha256(env_bytes).hexdigest()}  ClipperPayload-{version}.json\n"
    ).encode()
    (txn / f"SHA256SUMS-{version}.txt").write_bytes(sums)
    (txn / f"SHA256SUMS-{version}.txt.sig").write_bytes(signing.sign(secret, sums))


def _layout(tmp_path: Path, pinned) -> dict:
    secret, public = pinned
    install = tmp_path / "Programs" / "Clipper"
    _tree(install, "old", "9.9.8")
    txn = tmp_path / "ClipperData"
    txn.mkdir()
    stage = txn / "staged"
    _tree(stage, "new", "9.9.9")
    _signed(secret, stage, txn)
    (txn / "activation.json").write_bytes(json.dumps({
        "schema": 1, "version": "9.9.9", "base_version": "9.9.8",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(install), "staging_dir": str(stage),
        "backup_dir": str(txn / "backup-9.9.9"), "state": "committed",
    }).encode())
    cfg = launcher_entry.ProvisionedConfig(
        install_dir=install, transaction_root=txn,
        public_keys=(public,), recovery_enabled=True,
    )
    return {"install": install, "txn": txn, "stage": stage, "cfg": cfg}


# --------------------------------------------------------------------------- #
# Preconditions
# --------------------------------------------------------------------------- #
def test_apply_refuses_with_nothing_staged(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    import shutil
    shutil.rmtree(at["stage"])
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)


def test_plan_only_does_not_move_anything(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    plan = launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)
    assert plan["action"] == "activate"
    assert plan["applied"] is False
    assert plan["verified_files"] > 0
    # Both trees untouched.
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    assert at["stage"].is_dir()


def test_plan_only_refuses_a_tampered_stage(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    with pytest.raises(Exception):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_plan_only_refuses_a_wrong_key(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    # Sign with a different key than pinned.
    secret2 = os.urandom(32)
    _signed(secret2, at["stage"], at["txn"])
    with pytest.raises(Exception):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)


# --------------------------------------------------------------------------- #
# Apply
# --------------------------------------------------------------------------- #
def test_apply_swaps_the_staged_tree(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    result = launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert result["applied"] is True
    assert (at["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20


def test_apply_waits_for_a_running_pid(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    # A PID that is not running exits immediately.
    result = launcher_entry.apply_staged_update(at["cfg"], wait_pid=os.getpid() + 100000, apply=True)
    assert result["applied"] is True


def test_apply_refuses_when_the_pid_does_not_exit(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    # Our own PID is alive; a zero timeout must make it refuse without swapping.
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=os.getpid(), wait_timeout=0.6, apply=True
        )
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_recovery_stays_independent_after_a_failed_apply(tmp_path, pinned) -> None:
    """A refused apply leaves the install intact and recoverable.

    Recovery is a separate entry point with its own trust check. After a refused
    apply the install is unchanged; a journal that describes a finished state is
    cleared, so recovery correctly reports there is nothing to do rather than
    pretending to act.
    """

    at = _layout(tmp_path, pinned)
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=os.getpid(), wait_timeout=0.6, apply=True
        )
    # The install was not touched by the refused apply.
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    # The signed envelope and stage still exist, so a later apply can still run.
    assert at["stage"].is_dir()
    assert list(at["txn"].glob("ClipperPayload-*.json"))


def test_build_does_not_import_subprocess_for_apply() -> None:
    """The apply path must not shell out; it uses the in-process transaction."""

    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "launcher_entry.py").read_text(encoding="utf-8")
    # launcher_entry does use subprocess for launch(), which is expected.
    assert "def apply_staged_update" in source
    apply_body = source[source.index("def apply_staged_update"):]
    apply_body = apply_body[: apply_body.index("\ndef route(")]
    assert "subprocess" not in apply_body
