"""Integration test: GUI-facing offer and stage feeding the real runner.

This is the end-to-end check the earlier unit tests missed. It starts at
``compact_offer.build_offer`` and walks the exact artifacts through to what
``launcher_entry.apply_staged_update`` consumes, with:

* real signed artifacts built from ephemeral Ed25519 keys;
* transport fully mocked (no network), so the plan/signature bytes are real but
  the fetch is local;
* the runner's real config object and CLI argument shape;
* a simulated apply against disposable fixture trees.

Nothing touches the host install, the registry, or the network.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from clipper import (
    compact_offer,
    launcher_entry,
    signing,
    update,
    update_manifest,
)


# --------------------------------------------------------------------------- #
# Fixtures: a signed release served by a fake transport
# --------------------------------------------------------------------------- #
@pytest.fixture()
def keypair() -> tuple[bytes, str]:
    secret = os.urandom(32)
    return secret, signing.public_key(secret).hex()


def _write(root: Path, rel: str, data: bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _tree(root: Path, tag: str, version: str) -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 20)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/clipper/core.pyd", f"{tag}".encode() * 10)
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\n".encode())
    return root


class FakeTransport:
    """Serves release metadata and assets from memory. No network."""

    def __init__(self) -> None:
        self.metadata: dict = {}
        self.files: dict[str, bytes] = {}

    def json(self, url: str, timeout: float = 10.0):
        return self.metadata

    def bytes(self, url: str, timeout: float = 30.0, limit: int = 4 * 1024 * 1024):
        if url not in self.files:
            raise update.UpdateError(f"unexpected fetch: {url}")
        return self.files[url]


@pytest.fixture()
def signed_release(tmp_path, keypair, monkeypatch, simulated_activation):
    """Build a signed 9.9.9 compact release whose base is the current install."""

    secret, public = keypair
    install = _tree(tmp_path / "Programs" / "Clipper", "old", "9.9.8")

    target = _tree(tmp_path / "target", "new", "9.9.9")

    # Base manifest describes the installed tree (what the payload diffs against).
    base_manifest = update_manifest.build_manifest(install, "9.9.8")
    base_bytes = update_manifest.canonical_manifest_bytes(base_manifest)

    target_manifest = update_manifest.build_manifest(target, "9.9.9")
    plan = update_manifest.diff_manifests(base_manifest, target_manifest)
    archive = tmp_path / "ClipperPayload-9.9.9.zip"
    packed = update_manifest.build_payload(target, plan, archive)

    envelope = update_manifest.payload_envelope(
        base_manifest, target_manifest, plan,
        base_version="9.9.8", target_version="9.9.9",
        archive_bytes=packed["archive_bytes"],
    )
    envelope_bytes = update_manifest.canonical_manifest_bytes(envelope)

    sums = "\n".join([
        f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  ClipperPayload-9.9.9.zip",
        f"{hashlib.sha256(envelope_bytes).hexdigest()}  ClipperPayload-9.9.9.json",
        f"{hashlib.sha256(base_bytes).hexdigest()}  ClipperManifest-9.9.8.json",
    ]) + "\n"
    sums_bytes = sums.encode()
    signature = signing.sign(secret, sums_bytes)

    transport = FakeTransport()
    base_url = f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9"
    transport.metadata = {
        "tag_name": "v9.9.9", "name": "v9.9.9", "draft": False, "prerelease": False,
        "html_url": "https://github.com/hatermedia/clipper/releases/tag/v9.9.9",
        "published_at": "2026-12-09T00:00:00Z",
        "assets": [
            {"name": "ClipperSetup-9.9.9.exe", "browser_download_url": f"{base_url}/ClipperSetup-9.9.9.exe", "size": 100},
            {"name": "SHA256SUMS-9.9.9.txt", "browser_download_url": f"{base_url}/SHA256SUMS-9.9.9.txt", "size": len(sums_bytes)},
            {"name": "SHA256SUMS-9.9.9.txt.sig", "browser_download_url": f"{base_url}/SHA256SUMS-9.9.9.txt.sig", "size": len(signature)},
            {"name": "ClipperPayload-9.9.9.zip", "browser_download_url": f"{base_url}/ClipperPayload-9.9.9.zip", "size": packed["archive_bytes"]},
            {"name": "ClipperPayload-9.9.9.json", "browser_download_url": f"{base_url}/ClipperPayload-9.9.9.json", "size": len(envelope_bytes)},
            {"name": "ClipperManifest-9.9.8.json", "browser_download_url": f"{base_url}/ClipperManifest-9.9.8.json", "size": len(base_bytes)},
        ],
    }
    transport.files = {
        f"{base_url}/SHA256SUMS-9.9.9.txt": sums_bytes,
        f"{base_url}/SHA256SUMS-9.9.9.txt.sig": signature,
        f"{base_url}/ClipperPayload-9.9.9.json": envelope_bytes,
        f"{base_url}/ClipperManifest-9.9.8.json": base_bytes,
    }

    monkeypatch.setattr(update, "_fetch_json", transport.json)
    monkeypatch.setattr(update, "_fetch_bytes", transport.bytes)

    # download_compact_payload streams through _open_url; serve the archive bytes
    # from the same fake so no network is touched.
    class _Response:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self.headers = {"Content-Length": str(len(data))}

        def read(self, size: int = -1) -> bytes:
            chunk, self._data = self._data[:size], self._data[size:]
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    archive_bytes = archive.read_bytes()
    monkeypatch.setattr(
        update, "_open_url", lambda url, timeout: _Response(archive_bytes)
    )
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (public,))
    monkeypatch.setattr(update, "_local_install_root", lambda: install)
    # The runner lives beside the install root, matching the NSIS layout.
    txn = tmp_path / "ClipperData"
    txn.mkdir()
    monkeypatch.setattr(update, "_default_state_root", lambda: txn)

    # Provision the runner where NSIS would put it: sibling of the install root.
    runner = tmp_path / "Programs" / "ClipperLauncher" / "ClipperLauncher.exe"
    runner.parent.mkdir(parents=True)
    runner.write_bytes(b"MZ")
    (runner.parent / "launcher.json").write_text(
        json.dumps({
            "schema": 1,
            "install_dir": str(install),
            "transaction_root": str(txn),
            "exe_name": "Clipper.exe",
            "recovery_enabled": True,
        }),
        encoding="utf-8",
    )

    release = update.ReleaseInfo(
        version="9.9.9", tag="v9.9.9", name="v9.9.9", notes="", page_url="p",
        published_at="", installer_name="ClipperSetup-9.9.9.exe",
        installer_url=f"{base_url}/ClipperSetup-9.9.9.exe", installer_size=100,
        checksums_name="SHA256SUMS-9.9.9.txt",
        checksums_url=f"{base_url}/SHA256SUMS-9.9.9.txt",
        signature_name="SHA256SUMS-9.9.9.txt.sig",
        signature_url=f"{base_url}/SHA256SUMS-9.9.9.txt.sig",
        payload_name="ClipperPayload-9.9.9.zip",
        payload_url=f"{base_url}/ClipperPayload-9.9.9.zip",
        payload_size=packed["archive_bytes"],
        payload_envelope_name="ClipperPayload-9.9.9.json",
        payload_envelope_url=f"{base_url}/ClipperPayload-9.9.9.json",
        payload_base_version="9.9.8",
        payload_base_manifest_name="ClipperManifest-9.9.8.json",
        payload_base_manifest_url=f"{base_url}/ClipperManifest-9.9.8.json",
    )
    return {
        "install": install, "target": target, "txn": txn, "runner": runner,
        "release": release, "archive": archive, "public": public,
        "base_manifest": base_manifest, "target_manifest": target_manifest,
    }


# --------------------------------------------------------------------------- #
# The chain: offer -> download -> stage -> runner consumes
# --------------------------------------------------------------------------- #
def test_offer_stage_runner_chain(signed_release) -> None:
    """One path from the GUI-facing offer through to what the runner reads."""

    release = signed_release["release"]
    txn = signed_release["txn"]

    # 1. Offer, as the desktop would build it.
    plan = update.plan_compact_update(release)
    assert plan.eligible, f"plan reason={plan.reason}"
    offer = compact_offer.build_offer(release)
    assert offer is not None and offer.eligible, compact_offer.describe_blockers(release)
    assert offer.download_bytes > 0

    # 2. Download and stage, as CompactDownloadWorker + _compact_ready do.
    archive, summary = compact_offer.download_offer(release)
    staged = compact_offer.stage_for_runner(release, archive, txn)

    # 3. The runner's required artifacts exist exactly where it looks.
    assert (txn / "staged").is_dir()
    assert (txn / "ClipperManifest-9.9.8.json").is_file()
    assert (txn / "SHA256SUMS-9.9.9.txt").is_file()
    assert (txn / "SHA256SUMS-9.9.9.txt.sig").is_file()
    assert (txn / "ClipperPayload-9.9.9.json").is_file()
    assert staged["complete"] is True

    # 4. The runner's real config, pointed at those paths.
    config = launcher_entry.ProvisionedConfig(
        install_dir=signed_release["install"],
        transaction_root=txn,
        public_keys=(signed_release["public"],),
        recovery_enabled=True,
    )
    plan = launcher_entry.apply_staged_update(config, apply=False)
    assert plan["version"] == "9.9.9"
    assert plan["verified_files"] > 0


def test_stage_writes_bytes_that_verify_under_pinned_key(signed_release) -> None:
    """The staged envelope must verify independently under the pinned key."""

    from clipper import update_recovery

    release = signed_release["release"]
    txn = signed_release["txn"]
    archive, _ = compact_offer.download_offer(release)
    compact_offer.stage_for_runner(release, archive, txn)

    inputs = update_recovery.default_inputs(txn, "9.9.9")
    envelope_path = txn / "ClipperPayload-9.9.9.json"
    manifest = update_recovery.verify_signed_envelope(
        inputs, envelope_path, (signed_release["public"],)
    )
    assert manifest["version"] == "9.9.9"
    assert manifest["file_count"] > 0


# --------------------------------------------------------------------------- #
# Apply semantics
# --------------------------------------------------------------------------- #
def test_apply_swaps_and_binds_version(signed_release, registry_writes) -> None:
    release = signed_release["release"]
    txn = signed_release["txn"]
    archive, _ = compact_offer.download_offer(release)
    compact_offer.stage_for_runner(release, archive, txn)
    config = launcher_entry.ProvisionedConfig(
        install_dir=signed_release["install"], transaction_root=txn,
        public_keys=(signed_release["public"],), recovery_enabled=True,
    )
    result = launcher_entry.apply_staged_update(config, wait_pid=0, apply=True)
    assert result["applied"] is True
    assert result["version"] == "9.9.9"
    assert (signed_release["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    assert registry_writes == [(str(signed_release["install"]), "9.9.9")]


def test_apply_refuses_envelope_version_mismatch(signed_release) -> None:
    """An envelope whose filename version disagrees with its content is refused."""

    release = signed_release["release"]
    txn = signed_release["txn"]
    archive, _ = compact_offer.download_offer(release)
    compact_offer.stage_for_runner(release, archive, txn)

    # Rename the envelope so its filename claims a different version than the
    # signed content inside. The signature still verifies, so this tests the
    # filename-to-content binding the runner enforces.
    (txn / "ClipperPayload-9.9.9.json").rename(txn / "ClipperPayload-1.0.0.json")
    (txn / "SHA256SUMS-9.9.9.txt").rename(txn / "SHA256SUMS-1.0.0.txt")
    (txn / "SHA256SUMS-9.9.9.txt.sig").rename(txn / "SHA256SUMS-1.0.0.txt.sig")

    config = launcher_entry.ProvisionedConfig(
        install_dir=signed_release["install"], transaction_root=txn,
        public_keys=(signed_release["public"],), recovery_enabled=True,
    )
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(config, apply=False)


def test_apply_refuses_without_old_install_provenance(signed_release) -> None:
    """The old tree must look like a Clipper install before it is backed up."""

    release = signed_release["release"]
    txn = signed_release["txn"]
    archive, _ = compact_offer.download_offer(release)
    compact_offer.stage_for_runner(release, archive, txn)

    (signed_release["install"] / "BUILD_INFO.txt").unlink()
    config = launcher_entry.ProvisionedConfig(
        install_dir=signed_release["install"], transaction_root=txn,
        public_keys=(signed_release["public"],), recovery_enabled=True,
    )
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(config, wait_pid=0, apply=True)


def test_apply_does_not_touch_journal_during_planning(signed_release) -> None:
    """Plan-only must not invoke the journal-driven repair path."""

    release = signed_release["release"]
    txn = signed_release["txn"]
    archive, _ = compact_offer.download_offer(release)
    compact_offer.stage_for_runner(release, archive, txn)
    # A journal that would trigger repair if planning consulted it.
    (txn / "activation.json").write_text(json.dumps({
        "schema": 1, "version": "9.9.9", "base_version": "9.9.8",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(signed_release["install"]),
        "staging_dir": str(txn / "staged"),
        "backup_dir": str(txn / "backup-9.9.9"), "state": "swapped",
    }), encoding="utf-8")
    config = launcher_entry.ProvisionedConfig(
        install_dir=signed_release["install"], transaction_root=txn,
        public_keys=(signed_release["public"],), recovery_enabled=True,
    )
    plan = launcher_entry.apply_staged_update(config, apply=False)
    assert plan["version"] == "9.9.9"
    # Planning left the journal exactly as it found it.
    assert json.loads((txn / "activation.json").read_text())["state"] == "swapped"


# --------------------------------------------------------------------------- #
# Fallback: dark / ineligible means the full installer path
# --------------------------------------------------------------------------- #
def test_offer_none_when_dark_falls_back(monkeypatch) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", False)
    assert compact_offer.build_offer(None) is None


def test_runner_path_matches_nsis_layout(signed_release, tmp_path) -> None:
    found = compact_offer.runner_path(signed_release["install"])
    assert found == signed_release["runner"]
    # And a transaction-root-derived path would NOT find it.
    wrong = compact_offer.runner_path(signed_release["txn"])
    assert wrong is None

