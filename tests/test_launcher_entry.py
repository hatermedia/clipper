"""Tests for the frozen stable entry's routing logic.

These exercise config provisioning, the launch-versus-recover decision, and the
disabled-feature fallback. They do not launch a real Clipper build; the launch
call is stubbed. The real frozen-binary and installer path is covered by the
disposable Sandbox run.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from clipper import launcher_entry, signing, update_manifest, update_recovery



def _write(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _install(root: Path, tag: str, version: str = "0.9.8") -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 10)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\n".encode())
    return root


def _config(
    launcher_dir: Path,
    install: Path,
    txn: Path,
    keys: tuple[str, ...],
    enabled: bool,
) -> Path:
    launcher_dir.mkdir(parents=True, exist_ok=True)
    path = launcher_dir / launcher_entry.CONFIG_NAME
    path.write_text(json.dumps({
        "schema": 1,
        "install_dir": str(install),
        "transaction_root": str(txn),
        "exe_name": "Clipper.exe",
        "recovery_enabled": enabled,
        "public_keys": list(keys),
    }), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# Config provisioning
# --------------------------------------------------------------------------- #
def test_missing_config_is_refused(tmp_path: Path) -> None:
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.load_config(tmp_path / "nope.json")


def test_config_requires_both_paths(tmp_path: Path) -> None:
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({"schema": 1, "install_dir": "x"}), encoding="utf-8")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.load_config(path)


def test_config_rejects_malformed_key(tmp_path: Path) -> None:
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({
        "schema": 1, "install_dir": str(tmp_path / "x"), "transaction_root": str(tmp_path / "y"),
        "public_keys": ["nothex"],
    }), encoding="utf-8")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.load_config(path)


def test_recovery_without_keys_is_forced_disabled(tmp_path: Path) -> None:
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({
        "schema": 1, "install_dir": str(tmp_path / "x"), "transaction_root": str(tmp_path / "y"),
        "recovery_enabled": True, "public_keys": [],
    }), encoding="utf-8")
    config = launcher_entry.load_config(path)
    assert config.recovery_enabled is False


@pytest.fixture()
def pinned(monkeypatch):
    """Pin an ephemeral key into the launcher for this test only."""

    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (public,))
    return secret, public


def test_config_pinned_key_is_accepted(tmp_path: Path, pinned) -> None:
    _secret, public = pinned
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({
        "schema": 1, "install_dir": str(tmp_path / "x"), "transaction_root": str(tmp_path / "y"),
        "public_keys": [public],
    }), encoding="utf-8")
    config = launcher_entry.load_config(path)
    assert config.public_keys == (public,)


def test_config_key_that_differs_from_pinned_is_refused(tmp_path: Path, pinned) -> None:
    """A user-writable config must not be able to swap the trusted key."""

    _secret, _public = pinned
    attacker = signing.public_key(os.urandom(32)).hex()
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({
        "schema": 1, "install_dir": str(tmp_path / "x"), "transaction_root": str(tmp_path / "y"),
        "public_keys": [attacker],
    }), encoding="utf-8")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.load_config(path)


def test_recovery_disabled_when_no_key_is_pinned(tmp_path: Path) -> None:
    """With no builtin key the config cannot enable recovery at all."""

    attacker = signing.public_key(os.urandom(32)).hex()
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({
        "schema": 1, "install_dir": str(tmp_path / "x"), "transaction_root": str(tmp_path / "y"),
        "recovery_enabled": True, "public_keys": [attacker],
    }), encoding="utf-8")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.load_config(path)


# --------------------------------------------------------------------------- #
# Routing
# --------------------------------------------------------------------------- #
def test_route_launches_a_healthy_install(tmp_path: Path, monkeypatch) -> None:
    install = _install(tmp_path / "Programs" / "Clipper", "live")
    txn = tmp_path / "txn"
    txn.mkdir()
    cfg_path = _config(tmp_path / "launcher", install, txn, (), False)
    config = launcher_entry.load_config(cfg_path)

    launched = []
    monkeypatch.setattr(launcher_entry, "launch", lambda c, argv=None: launched.append(c) or 0)
    result = launcher_entry.route(config)
    assert result["action"] == "launched"
    assert launched


def test_route_refuses_missing_install_when_recovery_disabled(tmp_path: Path) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir()
    config = launcher_entry.load_config(_config(tmp_path / "launcher", install, txn, (), False))
    # The launcher never fabricates an install and never touches a transaction
    # when the feature is off.
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.route(config)


def test_route_refuses_missing_install_without_a_journal(tmp_path: Path, pinned) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir()
    config = launcher_entry.load_config(
        _config(tmp_path / "launcher", install, txn, (pinned[1],), True)
    )
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.route(config)


def _compact_chain(txn: Path, install: Path, backup: Path, secret: bytes, *, signer: bytes | None = None) -> None:
    import hashlib

    stage = _install(txn / "staged", "new")
    base_manifest = update_manifest.build_manifest(backup, "0.9.8")
    target_manifest = update_manifest.build_manifest(stage, "0.9.9")
    base_bytes = update_manifest.canonical_manifest_bytes(base_manifest)
    (txn / "ClipperManifest-0.9.8.json").write_bytes(base_bytes)
    envelope = {
        "schema": 1,
        "kind": "clipper-update-payload",
        "base_version": "0.9.8",
        "target_version": "0.9.9",
        "base_manifest_sha256": update_manifest.manifest_digest(base_manifest),
        "target_manifest_sha256": update_manifest.manifest_digest(target_manifest),
        "target_manifest": target_manifest,
    }
    envelope_bytes = update_manifest.canonical_manifest_bytes(envelope)
    (txn / "ClipperPayload-0.9.9.json").write_bytes(envelope_bytes)
    sums = (
        f"{hashlib.sha256(envelope_bytes).hexdigest()}  ClipperPayload-0.9.9.json\n"
        f"{hashlib.sha256(base_bytes).hexdigest()}  ClipperManifest-0.9.8.json\n"
    ).encode()
    (txn / "SHA256SUMS-0.9.9.txt").write_bytes(sums)
    (txn / "SHA256SUMS-0.9.9.txt.sig").write_text(
        signing.sign(signer if signer is not None else secret, sums).hex() + "\n",
        encoding="ascii",
    )
    (txn / "activation.json").write_bytes(json.dumps({
        "schema": 1, "version": "0.9.9", "base_version": "0.9.8",
        "target_manifest_sha256": update_manifest.manifest_digest(target_manifest),
        "install_dir": str(install),
        "staging_dir": str(txn / "staged"), "backup_dir": str(backup),
        "state": "swapped",
    }).encode())


def test_route_recovers_then_launches(tmp_path: Path, pinned, monkeypatch) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir()
    backup = _install(txn / "backup-0.9.8", "good")
    _compact_chain(txn, install, backup, pinned[0])

    config = launcher_entry.load_config(
        _config(tmp_path / "launcher", install, txn, (pinned[1],), True)
    )
    monkeypatch.setattr(launcher_entry, "launch", lambda c, argv=None: 0)
    result = launcher_entry.route(config)
    assert result["action"] == "recovered_and_launched"
    assert result["recovery"] == "rolled_back"
    assert (install / "Clipper.exe").read_bytes() == b"good-EXE" * 10
    # Second route is a plain healthy launch, and the journal is gone.
    second = launcher_entry.route(config)
    assert second["action"] == "launched"
    assert not (txn / "activation.json").exists()


def test_route_fails_closed_with_wrong_key(tmp_path: Path, pinned, monkeypatch) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir()
    backup = _install(txn / "backup-0.9.8", "good")
    _compact_chain(txn, install, backup, pinned[0], signer=os.urandom(32))

    config = launcher_entry.load_config(
        _config(tmp_path / "launcher", install, txn, (pinned[1],), True)
    )
    launched: list = []
    monkeypatch.setattr(
        launcher_entry, "launch", lambda c, argv=None: launched.append(True) or 0
    )
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.route(config)
    # Nothing was moved or launched.
    assert launched == []
    assert not install.exists()
    assert backup.is_dir()


# --------------------------------------------------------------------------- #
# Independence
# --------------------------------------------------------------------------- #
def test_launcher_does_not_read_environment_for_paths() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "launcher_entry.py").read_text(encoding="utf-8")
    # Paths and keys come from provisioned config, not env vars.
    assert "os.environ" not in source
    assert "getenv" not in source


def test_launcher_does_not_read_registry() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "launcher_entry.py").read_text(encoding="utf-8")
    for banned in ("winreg", "Registry", "HKEY"):
        assert banned not in source

