"""Tests for signed-manifest verified recovery.

Every key here is generated per-test with ``os.urandom`` and thrown away. No real
or production key material is created, read, or referenced. All fixtures are
disposable trees under ``tmp_path``; nothing touches a host install.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from clipper import signing, update_recovery as recovery, update_manifest


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture()
def keypair() -> tuple[bytes, str]:
    secret = os.urandom(32)
    return secret, signing.public_key(secret).hex()


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _payload(root: Path, tag: str, version: str = "0.9.8") -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 20)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/clipper/core.pyd", f"{tag}-CORE".encode() * 10)
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\nCommit: {tag}\n".encode())
    return root


def _signed_inputs(
    dirpath: Path,
    backup_dir: Path,
    secret: bytes,
    *,
    version: str = "0.9.8",
    tamper_manifest: bool = False,
    tamper_checksums: bool = False,
    omit_manifest_entry: bool = False,
) -> recovery.TrustedInputs:
    """Produce a signed manifest/checksums/signature triple for *backup_dir*."""

    manifest = update_manifest.build_manifest(backup_dir, version)
    manifest["files"] = [e for e in manifest["files"] if e["path"] != "Uninstall.exe"]
    manifest["file_count"] = len(manifest["files"])
    manifest["total_bytes"] = sum(e["size"] for e in manifest["files"])

    manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(manifest_bytes).hexdigest()

    lines = []
    if not omit_manifest_entry:
        lines.append(f"{digest}  ClipperManifest-{version}.json")
    lines.append(f"{hashlib.sha256(b'installer').hexdigest()}  ClipperSetup-{version}.exe")
    checksums_text = "\n".join(lines) + "\n"
    checksums_bytes = checksums_text.encode("utf-8")

    signature = signing.sign(secret, checksums_bytes)

    dirpath.mkdir(parents=True, exist_ok=True)
    manifest_path = dirpath / f"ClipperManifest-{version}.json"
    manifest_path.write_bytes(manifest_bytes)
    checksums_path = dirpath / f"SHA256SUMS-{version}.txt"
    checksums_path.write_bytes(checksums_bytes)
    signature_path = checksums_path.with_name(checksums_path.name + ".sig")
    # sign_release.py writes the signature as lowercase hex, and parse_signature
    # accepts hex or base64. Match production: hex plus a trailing newline.
    signature_path.write_text(signature.hex() + "\n", encoding="ascii")

    if tamper_manifest:
        value = json.loads(manifest_bytes)
        value["files"][0]["sha256"] = "0" * 64
        manifest_path.write_bytes(json.dumps(value, sort_keys=True).encode())
    if tamper_checksums:
        checksums_path.write_bytes(checksums_bytes + b"garbage\n")

    return recovery.TrustedInputs(manifest_path, checksums_path, signature_path)


def _layout(tmp_path: Path) -> dict:
    install = tmp_path / "Programs" / "Clipper"
    install.parent.mkdir(parents=True)
    transaction = tmp_path / "txn"
    transaction.mkdir()
    return {"install": install, "txn": transaction}


def _journal(txn: Path, install: Path, backup: Path, *, state: str = "swapped") -> None:
    (txn / "activation.json").write_bytes(json.dumps({
        "schema": 1,
        "version": "0.9.8",
        "base_version": "0.9.7",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(install),
        "staging_dir": str(txn / "staged"),
        "backup_dir": str(backup),
        "state": state,
        "started": 0,
        "updated": 0,
    }).encode())


def _scenario(tmp_path: Path, keypair, **signed_kwargs) -> dict:
    at = _layout(tmp_path)
    backup = _payload(at["txn"] / "backup-0.9.8", "good", "0.9.8")
    _journal(at["txn"], at["install"], backup)
    inputs = _signed_inputs(at["txn"], backup, keypair[0], **signed_kwargs)
    return {**at, "backup": backup, "inputs": inputs, "keys": (keypair[1],)}


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
def test_dry_run_verifies_but_changes_nothing(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    result = recovery.recover(
        install_dir=s["install"], transaction_root=s["txn"],
        inputs=s["inputs"], public_keys=s["keys"], apply=False,
    )
    assert result["action"] == "restore"
    assert result["verified_files"] > 0
    assert result["applied"] is False
    # Nothing moved.
    assert not s["install"].exists()
    assert s["backup"].is_dir()


def test_apply_restores_a_verified_backup(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    result = recovery.recover(
        install_dir=s["install"], transaction_root=s["txn"],
        inputs=s["inputs"], public_keys=s["keys"], apply=True,
    )
    assert result["applied"] is True
    assert (s["install"] / "Clipper.exe").read_bytes() == b"good-EXE" * 20
    assert not s["backup"].exists()


def test_signed_manifest_digest_is_reported(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    result = recovery.recover(
        install_dir=s["install"], transaction_root=s["txn"],
        inputs=s["inputs"], public_keys=s["keys"], apply=False,
    )
    assert result["manifest_version"] == "0.9.8"
    assert len(result["manifest_digest"]) == 64


# --------------------------------------------------------------------------- #
# Fail-closed on trust failures: nothing may move
# --------------------------------------------------------------------------- #
def test_no_public_key_is_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    with pytest.raises(recovery.RecoveryTrustError):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=(), apply=True,
        )
    assert not s["install"].exists()
    assert s["backup"].is_dir()


def test_wrong_public_key_is_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    wrong = signing.public_key(os.urandom(32)).hex()
    with pytest.raises(recovery.RecoveryTrustError):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=(wrong,), apply=True,
        )
    assert not s["install"].exists()


def test_tampered_checksums_are_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair, tamper_checksums=True)
    with pytest.raises(recovery.RecoveryTrustError):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert not s["install"].exists()
    assert s["backup"].is_dir()


def test_tampered_manifest_is_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair, tamper_manifest=True)
    with pytest.raises(recovery.RecoveryTrustError):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert not s["install"].exists()


def test_manifest_not_listed_in_checksums_is_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair, omit_manifest_entry=True)
    with pytest.raises(recovery.RecoveryTrustError):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert not s["install"].exists()


def test_missing_signature_is_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    s["inputs"].signature_path.unlink()
    with pytest.raises(recovery.RecoveryTrustError):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert not s["install"].exists()


def test_empty_key_strings_are_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    with pytest.raises(recovery.RecoveryTrustError):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=("", "   "), apply=True,
        )


# --------------------------------------------------------------------------- #
# Backup must match the signed manifest exactly
# --------------------------------------------------------------------------- #
def test_backup_with_extra_file_is_tolerated_only_when_allowed(
    tmp_path: Path, keypair
) -> None:
    s = _scenario(tmp_path, keypair)
    _write(s["backup"], "Uninstall.exe", b"NSIS")  # installer-generated: allowed
    result = recovery.recover(
        install_dir=s["install"], transaction_root=s["txn"],
        inputs=s["inputs"], public_keys=s["keys"], apply=True,
    )
    assert result["applied"] is True


def test_backup_missing_a_manifest_file_is_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    (s["backup"] / "_internal/clipper/core.pyd").unlink()
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert not s["install"].exists()


def test_backup_with_wrong_bytes_is_refused(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    _write(s["backup"], "Clipper.exe", b"TAMPERED")
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert not s["install"].exists()


def test_reparse_backup_root_is_refused(tmp_path: Path, keypair, monkeypatch) -> None:
    s = _scenario(tmp_path, keypair)
    original = recovery._is_reparse

    def linked(path):
        try:
            if Path(path).resolve() == s["backup"].resolve():
                return True
        except OSError:
            pass
        return original(path)

    monkeypatch.setattr(recovery, "_is_reparse", linked)
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert not s["install"].exists()
    assert s["backup"].is_dir()


# --------------------------------------------------------------------------- #
# Path and root discipline
# --------------------------------------------------------------------------- #
def test_backup_outside_transaction_root_is_refused(tmp_path: Path, keypair) -> None:
    at = _layout(tmp_path)
    outside = _payload(tmp_path / "elsewhere" / "backup-0.9.8", "good", "0.9.8")
    _journal(at["txn"], at["install"], outside)
    inputs = _signed_inputs(at["txn"], outside, keypair[0])
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=at["install"], transaction_root=at["txn"],
            inputs=inputs, public_keys=(keypair[1],), apply=True,
        )
    assert outside.is_dir()


def test_journal_install_mismatch_is_refused(tmp_path: Path, keypair) -> None:
    at = _layout(tmp_path)
    other = tmp_path / "attacker" / "Clipper"
    other.mkdir(parents=True)
    backup = _payload(at["txn"] / "backup-0.9.8", "good", "0.9.8")
    _journal(at["txn"], other, backup)          # journal names a different install
    inputs = _signed_inputs(at["txn"], backup, keypair[0])
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=at["install"], transaction_root=at["txn"],
            inputs=inputs, public_keys=(keypair[1],), apply=True,
        )
    assert not at["install"].exists()
    # The folder was pre-created by the test, so assert nothing was written into it.
    assert list(other.iterdir()) == []


def test_non_empty_install_is_never_overwritten(tmp_path: Path, keypair) -> None:
    s = _scenario(tmp_path, keypair)
    _write(s["install"], "Clipper.exe", b"EXISTING")
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=s["install"], transaction_root=s["txn"],
            inputs=s["inputs"], public_keys=s["keys"], apply=True,
        )
    assert (s["install"] / "Clipper.exe").read_bytes() == b"EXISTING"
    assert s["backup"].is_dir()


def test_nested_roots_are_refused(tmp_path: Path, keypair) -> None:
    at = _layout(tmp_path)
    nested = at["install"] / "txn"
    nested.mkdir(parents=True)
    backup = _payload(nested / "backup-0.9.8", "good", "0.9.8")
    _journal(nested, at["install"], backup)
    inputs = _signed_inputs(nested, backup, keypair[0])
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=at["install"], transaction_root=nested,
            inputs=inputs, public_keys=(keypair[1],), apply=True,
        )


def test_journal_state_that_is_not_interrupted_is_a_no_op(
    tmp_path: Path, keypair
) -> None:
    at = _layout(tmp_path)
    backup = _payload(at["txn"] / "backup-0.9.8", "good", "0.9.8")
    _journal(at["txn"], at["install"], backup, state="committed")
    inputs = _signed_inputs(at["txn"], backup, keypair[0])
    result = recovery.recover(
        install_dir=at["install"], transaction_root=at["txn"],
        inputs=inputs, public_keys=(keypair[1],), apply=True,
    )
    assert result["action"] == "none"
    assert not at["install"].exists()


def test_missing_journal_is_refused(tmp_path: Path, keypair) -> None:
    at = _layout(tmp_path)
    backup = _payload(at["txn"] / "backup-0.9.8", "good", "0.9.8")
    inputs = _signed_inputs(at["txn"], backup, keypair[0])
    with pytest.raises(recovery.RecoveryRefused):
        recovery.recover(
            install_dir=at["install"], transaction_root=at["txn"],
            inputs=inputs, public_keys=(keypair[1],), apply=True,
        )


# --------------------------------------------------------------------------- #
# Source discipline: no hand-rolled crypto, no deletion
# --------------------------------------------------------------------------- #
def test_recovery_does_not_implement_cryptography() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "update_recovery.py").read_text(encoding="utf-8")
    # It must delegate to clipper.signing and clipper.update.
    assert "from .signing import" in source
    assert "from .update import parse_checksums" in source
    for banned in ("pow(", "_inv(", "modq", "_mul(", "curve"):
        assert banned not in source, banned


def test_recovery_never_deletes() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "update_recovery.py").read_text(encoding="utf-8")
    for banned in ("shutil.rmtree", ".unlink(", "os.remove", "shutil.move"):
        assert banned not in source, banned
    # The only mutation is a single rename.
    assert "os.replace(" in source
