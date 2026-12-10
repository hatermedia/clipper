"""Tests for the opt-in compact release asset staging tool.

Every fixture here is synthetic: throwaway Ed25519 keys, small trees, no
network, no installer, no NSIS, no publication. The tool only ever works on a
release directory the operator already produced with
``build_installer.ps1 -EmitCompactManifest``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from clipper import signing
from clipper.update_manifest import (
    SETUP_INTERLOCK_MARKER,
    Plan,
    canonical_manifest_bytes,
    write_manifest,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "prepare_compact_release.py"
PARITY = ROOT / "packaging" / "check_payload_parity.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sums(entries: list[tuple[str, str]]) -> bytes:
    return ("\n".join(f"{digest}  {name}" for digest, name in entries) + "\n").encode(
        "ascii"
    )


@pytest.fixture()
def tool():
    return _load("prepare_compact_release", SCRIPT)


@pytest.fixture()
def parity():
    return _load("check_payload_parity", PARITY)


@pytest.fixture()
def keypair() -> tuple[bytes, str]:
    secret = os.urandom(32)
    return secret, signing.public_key(secret).hex()


def _base_tree(tmp_path: Path) -> Path:
    root = tmp_path / "base" / "Clipper"
    _write(root, "Clipper.exe", b"EXE" * 200)
    _write(root, "_internal/clipper/unchanged.pyd", b"UNCHANGED" * 100)
    _write(root, "_internal/clipper/changed.py", b"OLD" * 100)
    _write(root, "_internal/clipper/removed.py", b"REMOVED" * 50)
    _write(root, "bin/ffmpeg.exe", b"FFMPEG" * 50)
    _write(root, "README.txt", b"Clipper 0.9.8 - Windows x64\n")
    _write(root, "BUILD_INFO.txt", b"Clipper 0.9.8\n")
    return root


def _target_tree(tmp_path: Path) -> Path:
    root = tmp_path / "target" / "Clipper"
    _write(root, "Clipper.exe", b"EXE" * 200)
    _write(root, "_internal/clipper/unchanged.pyd", b"UNCHANGED" * 100)
    _write(root, "_internal/clipper/changed.py", b"NEW" * 140)
    _write(root, "_internal/clipper/added.dll", b"ADDED" * 60)
    _write(root, "bin/ffmpeg.exe", b"FFMPEG" * 50)
    _write(root, "README.txt", b"Clipper 0.9.9 - Windows x64\n")
    _write(root, "BUILD_INFO.txt", b"Clipper 0.9.9\n")
    return root


def _base_release(tmp_path, parity, secret: bytes | None, version="0.9.8") -> dict:
    tree = _base_tree(tmp_path)
    release = tmp_path / "base-release"
    release.mkdir()
    manifest_path = release / f"ClipperManifest-{version}.json"
    write_manifest(manifest_path, parity.build_release_manifest(tree, version))
    entries = [
        (_sha(manifest_path.read_bytes()), manifest_path.name),
        ("0" * 64, f"ClipperSetup-{version}.exe"),
    ]
    sums = release / f"SHA256SUMS-{version}.txt"
    sums.write_bytes(_sums(entries))
    if secret is not None:
        (release / (sums.name + ".sig")).write_text(
            signing.sign(secret, sums.read_bytes()).hex() + "\n", encoding="ascii"
        )
    return {"tree": tree, "release": release, "manifest": manifest_path,
            "sums": sums, "version": version}


def _target_release(tmp_path, parity, version="0.9.9") -> dict:
    tree = _target_tree(tmp_path)
    release = tmp_path / "release"
    release.mkdir()
    manifest_path = release / f"ClipperManifest-{version}.json"
    write_manifest(manifest_path, parity.build_release_manifest(tree, version))
    installer = release / f"ClipperSetup-{version}.exe"
    installer.write_bytes(b"MZ" * 50_000)
    # Mirror build_installer.ps1: both checksum files describe the installer
    # and any unrelated GPL source lines are preserved.
    entries = [
        (_sha(installer.read_bytes()), installer.name),
        ("1" * 64, "ffmpeg-source/ffmpeg.tar.gz"),
    ]
    for name in ("SHA256SUMS.txt", f"SHA256SUMS-{version}.txt"):
        (release / name).write_bytes(_sums(entries))
    return {"tree": tree, "release": release, "manifest": manifest_path,
            "version": version}


def _mark_setup_interlock(target: dict) -> Path:
    """Append the compile-time marker and re-list the installer's real digest.

    This is the artifact shape ``build_installer.ps1 -SetupInterlock`` produces:
    the NSIS version resource carries the UTF-16LE marker and both checksum
    files list the exact installer bytes.
    """

    version = target["version"]
    release = target["release"]
    installer = release / f"ClipperSetup-{version}.exe"
    installer.write_bytes(
        installer.read_bytes()
        + b"\0" * 16
        + SETUP_INTERLOCK_MARKER.encode("utf-16-le")
        + b"\0" * 16
    )
    entries = [
        (_sha(installer.read_bytes()), installer.name),
        ("1" * 64, "ffmpeg-source/ffmpeg.tar.gz"),
    ]
    for name in ("SHA256SUMS.txt", f"SHA256SUMS-{version}.txt"):
        (release / name).write_bytes(_sums(entries))
    return installer


def _envelope(target: dict) -> dict:
    return json.loads(
        (target["release"] / f"ClipperPayload-{target['version']}.json").read_bytes()
    )


def _replace_staged_envelope(target: dict, envelope: dict) -> None:
    """Rewrite a staged envelope and keep both checksum files consistent."""

    version = target["version"]
    release = target["release"]
    envelope_path = release / f"ClipperPayload-{version}.json"
    envelope_path.write_bytes(canonical_manifest_bytes(envelope))
    versioned = release / f"SHA256SUMS-{version}.txt"
    entries: list[tuple[str, str]] = []
    for line in versioned.read_text(encoding="ascii").splitlines():
        if not line.strip():
            continue
        digest, entry_name = line.split("  ", 1)
        if entry_name == envelope_path.name:
            digest = _sha(envelope_path.read_bytes())
        entries.append((digest, entry_name))
    for name in ("SHA256SUMS.txt", f"SHA256SUMS-{version}.txt"):
        (release / name).write_bytes(_sums(entries))


def _args(base: dict, target: dict, overrides: dict | None = None) -> list[str]:
    signature = Path(str(base["sums"]) + ".sig")
    values = {
        "--release-dir": str(target["release"]),
        "--version": target["version"],
        "--base-version": base["version"],
        "--target-dist": str(target["tree"]),
        "--target-manifest": str(target["manifest"]),
        "--base-payload": str(base["tree"]),
        "--base-manifest": str(base["manifest"]),
        "--base-checksums": str(base["sums"]),
        "--base-signature": str(signature) if signature.is_file() else None,
    }
    values.update(overrides or {})
    args: list[str] = []
    for key, value in values.items():
        if value is None:
            continue
        if value is True:
            args.append(key)
            continue
        args += [key, value]
    return args


def _signed_args(
    base: dict, target: dict, keypair, tmp_path: Path, *, include_key: bool = True
) -> list[str]:
    key_file = tmp_path / "throwaway.key"
    key_file.write_text(keypair[0].hex() + "\n", encoding="ascii")
    overrides = {"--base-public-key": keypair[1], "--public-key": keypair[1]}
    if include_key:
        overrides["--signing-key"] = str(key_file)
    return _args(base, target, overrides)


def _run(command: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), command, *args],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
def test_stage_writes_updater_named_assets(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["releasable"] is True
    assert report["base_authenticated"] is True
    assert report["target_authenticated"] is True
    assert report["plan"] == {
        "added": 1,
        "changed": 3,
        "removed": 1,
        "unchanged": 3,
        "deliverables": 4,
    }

    release = target["release"]
    for name in (
        "ClipperPayload-0.9.9.zip",
        "ClipperPayload-0.9.9.json",
        "ClipperManifest-0.9.8.json",
    ):
        assert (release / name).is_file(), name

    sums = (release / "SHA256SUMS-0.9.9.txt").read_text(encoding="ascii")
    generic = (release / "SHA256SUMS.txt").read_text(encoding="ascii")
    for name in (
        "ClipperPayload-0.9.9.zip",
        "ClipperPayload-0.9.9.json",
        "ClipperManifest-0.9.8.json",
    ):
        assert name in sums and name in generic, name
    # Unrelated GPL source lines survive the rewrite.
    assert "ffmpeg-source/ffmpeg.tar.gz" in sums
    assert (release / "SHA256SUMS-0.9.9.txt.sig").is_file()
    # The compact set really is smaller than the installer fixture.
    assert report["compact_bytes"] < report["installer_bytes"]


def test_stage_prunes_stale_base_manifests_and_checksum_lines(
    tmp_path, parity, keypair
) -> None:
    """Re-staging must not leave a second, older base manifest behind."""

    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    release = target["release"]
    stale = release / "ClipperManifest-0.9.7.json"
    stale.write_text('{"version": "0.9.7"}', encoding="utf-8")
    for name in ("SHA256SUMS.txt", "SHA256SUMS-0.9.9.txt"):
        sums = release / name
        line = "0" * 64 + "  ClipperManifest-0.9.7.json\n"
        sums.write_bytes(sums.read_bytes() + line.encode("ascii"))

    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["releasable"] is True

    assert not stale.exists()
    # The current base and the target's own manifest survive; the stale entry is
    # gone from both signed checksum files.
    assert (release / "ClipperManifest-0.9.8.json").is_file()
    assert (release / "ClipperManifest-0.9.9.json").is_file()
    for name in ("SHA256SUMS.txt", "SHA256SUMS-0.9.9.txt"):
        text = (release / name).read_text(encoding="ascii")
        assert "ClipperManifest-0.9.7.json" not in text
        assert "ClipperManifest-0.9.8.json" in text


def test_staged_assets_pass_the_ci_gate_then_tampering_fails(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    stage = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert stage.returncode == 0, stage.stderr

    gate = [
        "--release-dir", str(target["release"]),
        "--version", target["version"],
        "--base-version", base["version"],
        "--public-key", keypair[1],
    ]
    verify = _run("verify-staged", gate)
    assert verify.returncode == 0, verify.stderr
    report = json.loads(verify.stdout)
    assert report["ok"] is True
    assert report["releasable"] is True

    archive = target["release"] / "ClipperPayload-0.9.9.zip"
    original = archive.read_bytes()
    archive.write_bytes(original[:-1] + bytes([original[-1] ^ 0xFF]))
    tampered = _run("verify-staged", gate)
    assert tampered.returncode == 1
    assert "error:" in tampered.stderr


def test_stage_is_deterministic(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    args = _signed_args(base, target, keypair, tmp_path)
    first = _run("stage", args)
    assert first.returncode == 0, first.stderr
    archive = target["release"] / "ClipperPayload-0.9.9.zip"
    first_digest = _sha(archive.read_bytes())

    second = _run("stage", args)
    assert second.returncode == 0, second.stderr
    assert _sha(archive.read_bytes()) == first_digest


def test_stage_without_a_key_reports_non_releasable(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    proc = _run(
        "stage",
        _args(base, target, {"--base-public-key": keypair[1], "--allow-unsigned": True}),
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["base_authenticated"] is True
    assert report["target_authenticated"] is False
    assert report["releasable"] is False
    assert not (target["release"] / "SHA256SUMS-0.9.9.txt.sig").exists()

    gate = [
        "--release-dir", str(target["release"]),
        "--version", target["version"],
        "--base-version", base["version"],
        "--public-key", keypair[1],
    ]
    refused = _run("verify-staged", gate)
    assert refused.returncode == 1
    assert "unsigned" in refused.stderr


# --------------------------------------------------------------------------- #
# Setup interlock capability (exact installer binding)
# --------------------------------------------------------------------------- #
def test_stage_omits_the_interlock_for_an_unmarked_installer(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 0, proc.stderr
    assert _envelope(target).get("setup_interlock_protocol") is None
    assert json.loads(proc.stdout)["setup_interlock_protocol"] is None


def test_stage_advertises_the_interlock_only_for_the_marked_installer(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    _mark_setup_interlock(target)
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 0, proc.stderr
    assert _envelope(target)["setup_interlock_protocol"] == 1
    assert json.loads(proc.stdout)["setup_interlock_protocol"] == 1

    gate = [
        "--release-dir", str(target["release"]),
        "--version", target["version"],
        "--base-version", base["version"],
        "--public-key", keypair[1],
    ]
    verify = _run("verify-staged", gate)
    assert verify.returncode == 0, verify.stderr
    assert json.loads(verify.stdout)["setup_interlock_protocol"] == 1


def test_stage_refuses_a_marked_installer_missing_from_checksums(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    installer = _mark_setup_interlock(target)
    # An interlock-capable installer that the signed checksums do not bind can
    # never be advertised: the capability would point at unbound bytes.
    for name in ("SHA256SUMS.txt", f"SHA256SUMS-{target['version']}.txt"):
        (target["release"] / name).write_bytes(
            _sums([("1" * 64, "ffmpeg-source/ffmpeg.tar.gz")])
        )
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 1
    assert "not listed" in proc.stderr
    assert installer.is_file()


def test_stage_refuses_an_installer_digest_that_does_not_match_checksums(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    installer = target["release"] / f"ClipperSetup-{target['version']}.exe"
    for name in ("SHA256SUMS.txt", f"SHA256SUMS-{target['version']}.txt"):
        (target["release"] / name).write_bytes(
            _sums([("0" * 64, installer.name)])
        )
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 1
    assert "does not match the versioned checksums" in proc.stderr


def test_verify_staged_refuses_a_forged_capability(
    tmp_path, parity, keypair
) -> None:
    """An envelope cannot add the capability to a non-compliant installer."""

    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    assert _run("stage", _signed_args(base, target, keypair, tmp_path)).returncode == 0
    envelope = _envelope(target)
    envelope["setup_interlock_protocol"] = 1
    _replace_staged_envelope(target, envelope)
    sums = target["release"] / f"SHA256SUMS-{target['version']}.txt"
    (target["release"] / (sums.name + ".sig")).write_text(
        signing.sign(keypair[0], sums.read_bytes()).hex() + "\n", encoding="ascii"
    )

    gate = [
        "--release-dir", str(target["release"]),
        "--version", target["version"],
        "--base-version", base["version"],
        "--public-key", keypair[1],
    ]
    proc = _run("verify-staged", gate)
    assert proc.returncode == 1
    assert "does not provide" in proc.stderr


def test_publish_gate_refuses_a_forged_capability(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair, version="0.9.11")
    _with_assets(
        release,
        keypair,
        {
            "ClipperPayload-0.9.11.zip": b"PK" + b"\0" * 32,
            "ClipperPayload-0.9.11.json": canonical_manifest_bytes(
                {"schema": 1, "setup_interlock_protocol": 1}
            ),
            "ClipperManifest-0.9.10.json": b'{"version": "0.9.10"}',
        },
    )
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    with pytest.raises(tool.CompactReleaseError, match="does not provide"):
        tool.verify_publish_ready(
            release["release"], "0.9.11", public_keys=[keypair[1]]
        )


def test_publish_gate_refuses_a_malformed_capability_value(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair, version="0.9.11")
    _with_assets(
        release,
        keypair,
        {
            "ClipperPayload-0.9.11.zip": b"PK" + b"\0" * 32,
            "ClipperPayload-0.9.11.json": canonical_manifest_bytes(
                {"schema": 1, "setup_interlock_protocol": "1"}
            ),
            "ClipperManifest-0.9.10.json": b'{"version": "0.9.10"}',
        },
    )
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    with pytest.raises(tool.ManifestError, match="setup_interlock_protocol"):
        tool.verify_publish_ready(
            release["release"], "0.9.11", public_keys=[keypair[1]]
        )


# --------------------------------------------------------------------------- #
# Fail-closed cases
# --------------------------------------------------------------------------- #
def test_stage_refuses_a_base_tree_that_is_not_its_manifest(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    _write(base["tree"], "_internal/clipper/added.dll", b"stray")
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 1
    assert "not the exact tree" in proc.stderr


def test_stage_refuses_an_unauthenticated_base(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, None)
    target = _target_release(tmp_path, parity)
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path))
    assert proc.returncode == 1
    assert "unsigned" in proc.stderr or "not authenticated" in proc.stderr


def test_stage_refuses_a_signature_from_another_key(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    other = signing.public_key(os.urandom(32)).hex()
    proc = _run(
        "stage",
        _args(base, target, {"--base-public-key": other}),
    )
    assert proc.returncode == 1
    assert "not a valid signature" in proc.stderr


def test_stage_refuses_a_base_manifest_missing_from_checksums(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    base["sums"].write_bytes(_sums([("0" * 64, "ClipperSetup-0.9.8.exe")]))
    Path(str(base["sums"]) + ".sig").write_text(
        signing.sign(keypair[0], base["sums"].read_bytes()).hex() + "\n",
        encoding="ascii",
    )
    proc = _run("stage", _args(base, target, {"--base-public-key": keypair[1]}))
    assert proc.returncode == 1
    assert "does not list the base manifest" in proc.stderr


def test_stage_refuses_a_hand_edited_target_manifest(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    value = json.loads(target["manifest"].read_text(encoding="utf-8"))
    value["files"][0]["sha256"] = "0" * 64
    target["manifest"].write_text(json.dumps(value, indent=2), encoding="utf-8")
    proc = _run("stage", _args(base, target, {"--base-public-key": keypair[1]}))
    assert proc.returncode == 1
    assert "canonical form" in proc.stderr


def test_stage_refuses_a_target_manifest_for_another_tree(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    other = tmp_path / "other" / "Clipper"
    _write(other, "Clipper.exe", b"OTHER")
    write_manifest(target["manifest"], parity.build_release_manifest(other, "0.9.9"))
    proc = _run("stage", _args(base, target, {"--base-public-key": keypair[1]}))
    assert proc.returncode == 1
    assert "does not describe the exact payload tree" in proc.stderr


def test_stage_refuses_an_identical_tree(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    write_manifest(target["manifest"], parity.build_release_manifest(base["tree"], "0.9.9"))
    proc = _run(
        "stage",
        _args(
            base,
            target,
            {"--base-public-key": keypair[1], "--target-dist": str(base["tree"])},
        ),
    )
    assert proc.returncode == 1
    assert "nothing to ship" in proc.stderr


def test_plan_validation_refuses_installer_generated_paths(tool) -> None:
    with pytest.raises(tool.CompactReleaseError, match="installer-generated"):
        tool._validate_plan(Plan(added=("Uninstall.exe",), changed=(), removed=(), unchanged=()))
    with pytest.raises(tool.CompactReleaseError, match="outside the app bundle"):
        tool._validate_plan(
            Plan(added=("_internal/x.dll",), changed=(), removed=("notes.txt",), unchanged=())
        )


def test_failed_stage_leaves_the_release_directory_untouched(
    tmp_path, parity, keypair
) -> None:
    """Staging is transactional: a late failure must not half-rewrite a release."""

    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    assert _run("stage", _signed_args(base, target, keypair, tmp_path)).returncode == 0

    def snapshot() -> dict[str, bytes]:
        return {
            path.relative_to(target["release"]).as_posix(): path.read_bytes()
            for path in target["release"].rglob("*")
            if path.is_file()
        }

    staged = snapshot()
    # Break the target checksums so the second stage fails after it has already
    # written copies into its scratch directory.
    (target["release"] / "SHA256SUMS-0.9.9.txt").unlink()
    proc = _run("stage", _signed_args(base, target, keypair, tmp_path, include_key=False))
    assert proc.returncode == 1
    assert "build the installer before staging" in proc.stderr
    # The real release directory is exactly as the successful run left it.
    assert snapshot() == {key: value for key, value in staged.items()
                          if key != "SHA256SUMS-0.9.9.txt"}


def test_unsigned_base_is_only_accepted_for_a_non_releasable_staging(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, None)
    target = _target_release(tmp_path, parity)
    key_file = tmp_path / "throwaway.key"
    key_file.write_text(keypair[0].hex() + "\n", encoding="ascii")
    proc = _run(
        "stage",
        _args(
            base,
            target,
            {
                "--public-key": keypair[1],
                "--signing-key": str(key_file),
                "--allow-unsigned-base": True,
            },
        ),
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["base_authenticated"] is False
    assert report["target_authenticated"] is True
    # A valid signature on the target cannot launder an unauthenticated base.
    assert report["releasable"] is False


def test_verify_staged_refuses_an_unlisted_asset(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    assert _run("stage", _signed_args(base, target, keypair, tmp_path)).returncode == 0
    sums = target["release"] / "SHA256SUMS-0.9.9.txt"
    entries = [
        line
        for line in sums.read_text(encoding="ascii").splitlines()
        if "ClipperPayload-0.9.9.json" not in line
    ]
    sums.write_text("\n".join(entries) + "\n", encoding="ascii")
    gate = [
        "--release-dir", str(target["release"]),
        "--version", target["version"],
        "--base-version", base["version"],
        "--public-key", keypair[1],
    ]
    proc = _run("verify-staged", gate)
    assert proc.returncode == 1
    assert "does not list" in proc.stderr


def test_verify_refuses_a_tampered_staged_archive(tmp_path, parity, keypair) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    args = _signed_args(base, target, keypair, tmp_path)
    assert _run("stage", args).returncode == 0
    archive = target["release"] / "ClipperPayload-0.9.9.zip"
    archive.write_bytes(archive.read_bytes() + b"trailing")
    proc = _run("verify", _signed_args(base, target, keypair, tmp_path, include_key=False))
    assert proc.returncode == 1
    assert "not the deterministic build" in proc.stderr


def test_verify_refuses_a_forged_base_manifest_copy(
    tmp_path, parity, keypair
) -> None:
    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    args = _signed_args(base, target, keypair, tmp_path)
    assert _run("stage", args).returncode == 0
    staged = target["release"] / "ClipperManifest-0.9.8.json"
    staged.write_bytes(staged.read_bytes() + b"\n")
    proc = _run("verify", _signed_args(base, target, keypair, tmp_path, include_key=False))
    assert proc.returncode == 1
    assert "not byte-identical" in proc.stderr


# --------------------------------------------------------------------------- #
# Publish gate: pinned key + verified signature before any publication
# --------------------------------------------------------------------------- #
def _publish_release(tmp_path, parity, keypair, version="0.9.9") -> dict:
    """A release dir shaped like build_installer.ps1 leaves it, no compact set."""

    release = tmp_path / "release"
    release.mkdir()
    installer = release / f"ClipperSetup-{version}.exe"
    installer.write_bytes(b"MZ" * 40_000)
    entries = [(_sha(installer.read_bytes()), installer.name)]
    for name in ("SHA256SUMS.txt", f"SHA256SUMS-{version}.txt"):
        (release / name).write_bytes(_sums(entries))
    sums = release / f"SHA256SUMS-{version}.txt"
    (release / (sums.name + ".sig")).write_text(
        signing.sign(keypair[0], sums.read_bytes()).hex() + "\n", encoding="ascii"
    )
    return {"release": release, "version": version, "sums": sums}


def _with_assets(release: dict, keypair, extra: dict[str, bytes]) -> dict:
    """Add files to a publish fixture, list them in both sums, and re-sign."""

    version = release["version"]
    directory = release["release"]
    installer = directory / f"ClipperSetup-{version}.exe"
    entries = [(_sha(installer.read_bytes()), installer.name)]
    for name, data in extra.items():
        (directory / name).write_bytes(data)
        entries.append((_sha(data), name))
    for name in ("SHA256SUMS.txt", f"SHA256SUMS-{version}.txt"):
        (directory / name).write_bytes(_sums(entries))
    sums = directory / f"SHA256SUMS-{version}.txt"
    (directory / (sums.name + ".sig")).write_text(
        signing.sign(keypair[0], sums.read_bytes()).hex() + "\n", encoding="ascii"
    )
    return release


def test_publish_gate_refuses_when_no_key_is_pinned(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair)
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", ())
    with pytest.raises(tool.CompactReleaseError, match="UPDATE_PUBLIC_KEYS is empty"):
        tool.verify_publish_ready(release["release"], "0.9.9", public_keys=[keypair[1]])


def test_publish_gate_refuses_a_key_that_is_not_the_pinned_one(
    tool, tmp_path, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair)
    other = signing.public_key(os.urandom(32)).hex()
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (other,))
    with pytest.raises(tool.CompactReleaseError, match="not pinned"):
        tool.verify_publish_ready(release["release"], "0.9.9", public_keys=[keypair[1]])


def test_publish_gate_refuses_an_unsigned_release(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair)
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    Path(str(release["sums"]) + ".sig").unlink()
    with pytest.raises(tool.CompactReleaseError, match="is missing"):
        tool.verify_publish_ready(release["release"], "0.9.9", public_keys=[keypair[1]])


def test_publish_gate_refuses_a_signature_from_another_key(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair)
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    Path(str(release["sums"]) + ".sig").write_text(
        signing.sign(os.urandom(32), release["sums"].read_bytes()).hex() + "\n",
        encoding="ascii",
    )
    with pytest.raises(tool.CompactReleaseError, match="not a valid signature"):
        tool.verify_publish_ready(release["release"], "0.9.9", public_keys=[keypair[1]])


def test_publish_gate_accepts_a_pinned_key_with_a_valid_signature(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    """The bootstrap full release passes with no compact assets staged at all."""

    release = _publish_release(tmp_path, parity, keypair)
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    report = tool.verify_publish_ready(
        release["release"], "0.9.9", public_keys=[keypair[1]]
    )
    assert report["signature_verified"] is True
    assert report["compact_assets_present"] is False
    assert report["own_manifest_present"] is False
    assert report["checksum_entries"] == 1


def test_base_release_with_only_its_own_manifest_passes(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    """0.9.10 is a full release: its same-build manifest is not a compact trio."""

    release = _publish_release(tmp_path, parity, keypair, version="0.9.10")
    _with_assets(
        release,
        keypair,
        {"ClipperManifest-0.9.10.json": b'{"version": "0.9.10"}'},
    )
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    report = tool.verify_publish_ready(
        release["release"], "0.9.10", public_keys=[keypair[1]]
    )
    assert report["own_manifest_present"] is True
    assert report["compact_assets_present"] is False
    assert report["base_manifest"] is None


def test_partial_compact_trio_is_refused(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair, version="0.9.11")
    _with_assets(
        release,
        keypair,
        {"ClipperPayload-0.9.11.zip": b"PK" + b"\0" * 32},
    )
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    with pytest.raises(tool.CompactReleaseError, match="partial compact asset set"):
        tool.verify_publish_ready(
            release["release"], "0.9.11", public_keys=[keypair[1]]
        )


def test_target_own_manifest_is_not_a_distinct_base(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    """Payload + envelope + this build's own manifest is still incomplete."""

    release = _publish_release(tmp_path, parity, keypair, version="0.9.11")
    _with_assets(
        release,
        keypair,
        {
            "ClipperPayload-0.9.11.zip": b"PK" + b"\0" * 32,
            "ClipperPayload-0.9.11.json": b'{"schema": 1}',
            "ClipperManifest-0.9.11.json": b'{"version": "0.9.11"}',
        },
    )
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    with pytest.raises(tool.CompactReleaseError, match="no distinct older base manifest"):
        tool.verify_publish_ready(
            release["release"], "0.9.11", public_keys=[keypair[1]]
        )


def test_successor_with_payload_envelope_and_older_base_passes(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair, version="0.9.11")
    _with_assets(
        release,
        keypair,
        {
            "ClipperPayload-0.9.11.zip": b"PK" + b"\0" * 32,
            "ClipperPayload-0.9.11.json": b'{"schema": 1}',
            "ClipperManifest-0.9.10.json": b'{"version": "0.9.10"}',
            "ClipperManifest-0.9.11.json": b'{"version": "0.9.11"}',
        },
    )
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    report = tool.verify_publish_ready(
        release["release"], "0.9.11", public_keys=[keypair[1]]
    )
    assert report["compact_assets_present"] is True
    assert report["base_manifest"] == "ClipperManifest-0.9.10.json"
    assert report["own_manifest_present"] is True


def test_multiple_base_manifests_are_refused_as_stale(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair, version="0.9.11")
    _with_assets(
        release,
        keypair,
        {
            "ClipperPayload-0.9.11.zip": b"PK" + b"\0" * 32,
            "ClipperPayload-0.9.11.json": b'{"schema": 1}',
            "ClipperManifest-0.9.9.json": b'{"version": "0.9.9"}',
            "ClipperManifest-0.9.10.json": b'{"version": "0.9.10"}',
        },
    )
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    with pytest.raises(tool.CompactReleaseError, match="multiple or non-monotonic"):
        tool.verify_publish_ready(
            release["release"], "0.9.11", public_keys=[keypair[1]]
        )


def test_publish_gate_refuses_divergent_checksum_files(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair)
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    (release["release"] / "SHA256SUMS.txt").write_bytes(_sums([("f" * 64, "other.zip")]))
    with pytest.raises(tool.CompactReleaseError, match="different artifacts"):
        tool.verify_publish_ready(release["release"], "0.9.9", public_keys=[keypair[1]])


def test_publish_gate_refuses_a_partial_compact_set(
    tmp_path, tool, parity, keypair, monkeypatch
) -> None:
    release = _publish_release(tmp_path, parity, keypair)
    monkeypatch.setattr(tool.update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    (release["release"] / "ClipperPayload-0.9.9.zip").write_bytes(b"PK")
    with pytest.raises(tool.CompactReleaseError, match="partial compact asset set"):
        tool.verify_publish_ready(release["release"], "0.9.9", public_keys=[keypair[1]])


def test_publish_gate_cli_exit_codes(tmp_path, parity, keypair) -> None:
    """End to end through the real process: an unpinned key must be refused."""

    release = _publish_release(tmp_path, parity, keypair)
    proc = _run(
        "publish-check",
        [
            "--release-dir", str(release["release"]),
            "--version", "0.9.9",
            "--public-key", keypair[1],
        ],
    )
    assert proc.returncode == 1
    assert "not pinned in UPDATE_PUBLIC_KEYS" in proc.stderr


# --------------------------------------------------------------------------- #
# Module hygiene
# --------------------------------------------------------------------------- #
def test_tool_never_publishes_or_downloads() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for banned in ("gh release", "urllib", "requests", "http", "--clobber", "subprocess"):
        assert banned not in source, banned
    # It writes release assets and checksums; it never installs, launches or
    # deletes a payload tree. Its only rmtree is its own temp build directory.
    assert "Start-Process" not in source
    assert "makensis" not in source.lower()
    # Any rmtree is confined to this tool's own temp work and backup dirs.
    for line in source.splitlines():
        if "shutil.rmtree" in line:
            assert "work" in line or "backup" in line or "scratch" in line, line
    # The release directory itself is only ever mirrored, never deleted.
    mirror = source[source.index("def _mirror"):source.index("def _check_existing_outputs")]
    assert "rmtree" not in mirror
    assert "shutil.rmtree(" in source


def test_tool_reuses_the_updater_asset_patterns() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for name in (
        "_PAYLOAD_NAME_RE",
        "_PAYLOAD_ENVELOPE_NAME_RE",
        "_BASE_MANIFEST_NAME_RE",
        "MAX_PAYLOAD_BYTES",
        "MAX_ENVELOPE_BYTES",
        "INSTALLER_GENERATED_FILES",
        "verify_checksums_signature",
    ):
        assert name in source, name


# --------------------------------------------------------------------------- #
# Source-interface fidelity: the updater must accept what this tool stages
# --------------------------------------------------------------------------- #
def test_staged_asset_names_are_what_the_updater_parses(
    tmp_path, parity, keypair
) -> None:
    from clipper import update

    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    assert _run("stage", _signed_args(base, target, keypair, tmp_path)).returncode == 0

    release = target["release"]

    def asset(name: str) -> dict:
        return {
            "name": name,
            "browser_download_url": (
                f"https://github.com/{update.GITHUB_REPO}/releases/download/"
                f"v{target['version']}/{name}"
            ),
            "size": (release / name).stat().st_size,
        }

    payload = {
        "tag_name": f"v{target['version']}",
        "name": f"v{target['version']}",
        "html_url": (
            f"https://github.com/{update.GITHUB_REPO}/releases/tag/"
            f"v{target['version']}"
        ),
        "assets": [
            asset(f"ClipperSetup-{target['version']}.exe"),
            asset(f"SHA256SUMS-{target['version']}.txt"),
            asset(f"ClipperPayload-{target['version']}.zip"),
            asset(f"ClipperPayload-{target['version']}.json"),
            asset(f"ClipperManifest-{base['version']}.json"),
        ],
    }
    # The updater's own release parser is the authority on asset taxonomy.
    parsed = update._release_from_payload(payload)
    assert parsed.has_compact_payload is True
    assert parsed.payload_name == f"ClipperPayload-{target['version']}.zip"
    assert parsed.payload_envelope_name == f"ClipperPayload-{target['version']}.json"
    assert parsed.payload_base_version == base["version"]
    assert parsed.payload_base_manifest_name == (
        f"ClipperManifest-{base['version']}.json"
    )
    update._require_bound_assets(parsed)


def test_staged_assets_satisfy_the_updaters_checksum_chain(
    tmp_path, parity, keypair
) -> None:
    """The trio must be listed in the signed checksums, as plan_compact_update needs."""

    from clipper import update

    base = _base_release(tmp_path, parity, keypair[0])
    target = _target_release(tmp_path, parity)
    assert _run("stage", _signed_args(base, target, keypair, tmp_path)).returncode == 0
    release = target["release"]
    versioned = release / f"SHA256SUMS-{target['version']}.txt"
    listing = update.parse_checksums(versioned.read_text(encoding="ascii"))

    for name in (
        f"ClipperPayload-{target['version']}.zip",
        f"ClipperPayload-{target['version']}.json",
        f"ClipperManifest-{base['version']}.json",
    ):
        assert listing.get(name.lower()) == _sha(
            (release / name).read_bytes()
        ), name

    # And the published signature really verifies against the key shipped.
    assert update.verify_checksums_signature(
        versioned.read_bytes(),
        (release / f"SHA256SUMS-{target['version']}.txt.sig").read_bytes(),
        (keypair[1],),
    )


# --------------------------------------------------------------------------- #
# Documentation
# --------------------------------------------------------------------------- #
def test_publishing_doc_describes_the_opt_in_path() -> None:
    doc = (ROOT / "docs" / "PUBLISHING.md").read_text(encoding="utf-8")
    assert "prepare_compact_release.py" in doc
    assert "verify-staged" in doc
    assert "compact-assets-gate.yml" in doc
    # The documented flow must keep publication manual and unsigned by default.
    normalized = " ".join(doc.split()).lower()
    assert "never publishes" in normalized
    assert "cannot publish" in normalized
    # The bootstrap requirements are documented explicitly, not implied.
    assert "publish-check" in doc
    assert "-StableLauncherSource" in doc
    assert "-EmitCompactManifest" in doc
    assert "UPDATE_PUBLIC_KEYS" in doc
    # The document must not tell anyone to enable a CI secret or change settings.
    assert "CLIPPER_SIGNING_KEY" in doc
    for banned in ("permissions:", "contents: write", "workflow_dispatch:"):
        assert banned not in doc, banned

GATE = ROOT / ".github" / "workflows" / "compact-assets-gate.yml"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"


def _gate() -> str:
    return GATE.read_text(encoding="utf-8")


def test_compact_gate_cannot_publish_anything() -> None:
    gate = _gate()
    assert "workflow_dispatch:" in gate
    assert "permissions:" in gate
    assert "contents: read" in gate
    # It may not create a release, upload an asset, or push a tag.
    for banned in ("gh release create", "gh release upload", "--clobber", "git push", "git tag"):
        assert banned not in gate, banned
    assert "release create" not in gate


def test_compact_gate_is_not_triggered_by_tags() -> None:
    gate = _gate()
    # A tag push must keep running only the existing release path.
    assert "tags:" not in gate.split("on:")[1].split("permissions")[0]
    assert "push:" not in gate.split("on:")[1].split("permissions")[0]


def test_published_release_path_is_untouched() -> None:
    release = RELEASE.read_text(encoding="utf-8")
    # The gate is a separate file; release.yml still drives only the full
    # installer, and does not stage or verify compact assets.
    assert "prepare_compact_release" not in release
    assert "compact-assets-gate" not in release
    assert "verify-staged" not in release


def test_compact_gate_consumes_inputs_as_environment() -> None:
    gate = _gate()
    verify = gate[gate.index("- name: Verify the staged compact asset set"):]
    # No `${{ }}` interpolation inside the run body, and validated syntaxes.
    assert "${{" not in verify.split("run: |")[1]
    for name in ("INPUT_VERSION", "INPUT_BASE_VERSION", "INPUT_PUBLIC_KEY"):
        assert f"{name}:" in gate
        assert f"$env:{name}" in verify
    assert "verify-staged" in verify
    assert "^[0-9a-f]{64}$" in verify

