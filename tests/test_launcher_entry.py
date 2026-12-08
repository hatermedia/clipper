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


@pytest.fixture()
def keypair() -> tuple[bytes, str]:
    secret = os.urandom(32)
    return secret, signing.public_key(secret).hex()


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
        "schema": 1, "install_dir": "C:/x", "transaction_root": "C:/y",
        "public_keys": ["nothex"],
    }), encoding="utf-8")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.load_config(path)


def test_recovery_without_keys_is_forced_disabled(tmp_path: Path) -> None:
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({
        "schema": 1, "install_dir": "C:/x", "transaction_root": "C:/y",
        "recovery_enabled": True, "public_keys": [],
    }), encoding="utf-8")
    config = launcher_entry.load_config(path)
    assert config.recovery_enabled is False


def test_config_accepts_a_well_formed_key(tmp_path: Path, keypair) -> None:
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps({
        "schema": 1, "install_dir": "C:/x", "transaction_root": "C:/y",
        "recovery_enabled": True, "public_keys": [keypair[1]],
    }), encoding="utf-8")
    config = launcher_entry.load_config(path)
    assert config.recovery_enabled is True
    assert config.public_keys == (keypair[1],)


def test_config_accepts_a_utf8_bom(tmp_path: Path, keypair) -> None:
    """PowerShell Set-Content -Encoding UTF8 emits a BOM; it must still load."""

    path = tmp_path / "launcher.json"
    body = json.dumps({
        "schema": 1, "install_dir": "C:/x", "transaction_root": "C:/y",
        "recovery_enabled": True, "public_keys": [keypair[1]],
    })
    path.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
    config = launcher_entry.load_config(path)
    assert config.recovery_enabled is True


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


def test_route_refuses_missing_install_without_a_journal(tmp_path: Path, keypair) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir()
    config = launcher_entry.load_config(
        _config(tmp_path / "launcher", install, txn, (keypair[1],), True)
    )
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.route(config)


def test_route_recovers_then_launches(tmp_path: Path, keypair, monkeypatch) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir()
    backup = _install(txn / "backup-0.9.8", "good")

    # Signed inputs so the real recovery verifies.
    import hashlib

    manifest = update_manifest.build_manifest(backup, "0.9.8")
    mbytes = json.dumps(manifest, sort_keys=True).encode()
    (txn / "ClipperManifest-0.9.8.json").write_bytes(mbytes)
    sums = (f"{hashlib.sha256(mbytes).hexdigest()}  ClipperManifest-0.9.8.json\n").encode()
    (txn / "SHA256SUMS-0.9.8.txt").write_bytes(sums)
    (txn / "SHA256SUMS-0.9.8.txt.sig").write_text(
        signing.sign(keypair[0], sums).hex() + "\n", encoding="ascii"
    )
    (txn / "activation.json").write_bytes(json.dumps({
        "schema": 1, "version": "0.9.8", "base_version": "0.9.7",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(install), "staging_dir": str(txn / "staged"),
        "backup_dir": str(backup), "state": "swapped",
    }).encode())

    config = launcher_entry.load_config(
        _config(tmp_path / "launcher", install, txn, (keypair[1],), True)
    )
    monkeypatch.setattr(launcher_entry, "launch", lambda c, argv=None: 0)
    result = launcher_entry.route(config)
    assert result["action"] == "recovered_and_launched"
    assert (install / "Clipper.exe").read_bytes() == b"good-EXE" * 10


def test_route_fails_closed_with_wrong_key(tmp_path: Path, keypair) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    txn = tmp_path / "txn"
    txn.mkdir()
    backup = _install(txn / "backup-0.9.8", "good")

    import hashlib

    manifest = update_manifest.build_manifest(backup, "0.9.8")
    mbytes = json.dumps(manifest, sort_keys=True).encode()
    (txn / "ClipperManifest-0.9.8.json").write_bytes(mbytes)
    sums = (f"{hashlib.sha256(mbytes).hexdigest()}  ClipperManifest-0.9.8.json\n").encode()
    (txn / "SHA256SUMS-0.9.8.txt").write_bytes(sums)
    (txn / "SHA256SUMS-0.9.8.txt.sig").write_text(
        signing.sign(keypair[0], sums).hex() + "\n", encoding="ascii"
    )
    (txn / "activation.json").write_bytes(json.dumps({
        "schema": 1, "version": "0.9.8", "base_version": "0.9.7",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(install), "staging_dir": str(txn / "staged"),
        "backup_dir": str(backup), "state": "swapped",
    }).encode())

    wrong = signing.public_key(os.urandom(32)).hex()
    config = launcher_entry.load_config(
        _config(tmp_path / "launcher", install, txn, (wrong,), True)
    )
    with pytest.raises(update_recovery.RecoveryRefused):
        launcher_entry.route(config)
    # Nothing was moved.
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
