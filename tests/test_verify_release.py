"""Tests for the fail-closed signed-release gate."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

import clipper
from clipper import signing, update

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "verify_release.py"

SPEC = importlib.util.spec_from_file_location("verify_release", SCRIPT)
assert SPEC and SPEC.loader
verify_release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_release)

SECRET = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
PUBLIC = signing.public_key(SECRET).hex()
VERSION = clipper.__version__


def _release_dir(tmp_path: Path, *, sign: bool = True) -> Path:
    release = tmp_path / "release"
    release.mkdir()
    payload = {
        f"ClipperSetup-{VERSION}.exe": b"installer",
        f"clipper-{VERSION}-windows-x64-native.zip": b"portable",
        f"ClipperManifest-{VERSION}.json": b'{"manifest": true}',
    }
    lines = []
    for name, data in payload.items():
        (release / name).write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
    sums = "\n".join(lines) + "\n"
    (release / "SHA256SUMS.txt").write_text(sums, encoding="ascii")
    versioned = release / f"SHA256SUMS-{VERSION}.txt"
    versioned.write_text(sums, encoding="ascii")
    if sign:
        (release / f"SHA256SUMS-{VERSION}.txt.sig").write_text(
            signing.sign(SECRET, versioned.read_bytes()).hex() + "\n", encoding="ascii"
        )
    return release


@pytest.fixture(autouse=True)
def pinned_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (PUBLIC,))


def test_accepts_a_complete_signed_bootstrap(tmp_path: Path) -> None:
    report = verify_release.verify_release(
        _release_dir(tmp_path),
        VERSION,
        require_portable=True,
        require_manifest=True,
    )
    assert report["ok"] is True
    assert report["signature_verified"] is True
    assert report["manifest"] == f"ClipperManifest-{VERSION}.json"


def test_refuses_missing_signature(tmp_path: Path) -> None:
    with pytest.raises(verify_release.GateError, match="missing"):
        verify_release.verify_release(_release_dir(tmp_path, sign=False), VERSION)


def test_refuses_a_key_that_is_not_pinned(tmp_path: Path) -> None:
    with pytest.raises(verify_release.GateError, match="not pinned"):
        verify_release.verify_release(
            _release_dir(tmp_path), VERSION, public_keys=["00" * 32]
        )


def test_refuses_a_tampered_installer(tmp_path: Path) -> None:
    release = _release_dir(tmp_path)
    (release / f"ClipperSetup-{VERSION}.exe").write_bytes(b"tampered")
    with pytest.raises(verify_release.GateError, match="checksum mismatch"):
        verify_release.verify_release(release, VERSION)


def test_refuses_an_unlisted_manifest(tmp_path: Path) -> None:
    release = _release_dir(tmp_path)
    manifest = f"ClipperManifest-{VERSION}.json"
    # Re-sign checksums that do not list the manifest, then add the file.
    versioned = release / f"SHA256SUMS-{VERSION}.txt"
    lines = [
        line
        for line in versioned.read_text(encoding="ascii").splitlines()
        if not line.endswith("  " + manifest)
    ]
    sums = "\n".join(lines) + "\n"
    (release / "SHA256SUMS.txt").write_text(sums, encoding="ascii")
    versioned.write_text(sums, encoding="ascii")
    (release / f"SHA256SUMS-{VERSION}.txt.sig").write_text(
        signing.sign(SECRET, versioned.read_bytes()).hex() + "\n", encoding="ascii"
    )
    with pytest.raises(verify_release.GateError, match="not listed"):
        verify_release.verify_release(release, VERSION, require_manifest=True)


def test_requires_a_non_empty_source_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ())
    with pytest.raises(verify_release.GateError, match="empty"):
        verify_release.verify_release(_release_dir(tmp_path), VERSION)


def test_cli_prints_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = verify_release.main(
        ["--release-dir", str(_release_dir(tmp_path)), "--version", VERSION]
    )
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["installer"] == f"ClipperSetup-{VERSION}.exe"
