"""Compact-core release tests through the GUI-facing offer API.

Every case starts at ``compact_offer`` and walks the signed artifacts into the
real runner (``launcher_entry``) or the real activation/recovery module. Only
process spawning and registry writes are mocked; no network, NSIS, installer, or
host install is touched. Keys are ephemeral per test.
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
    update_activate,
    update_manifest,
)

requires_windows = pytest.mark.skipif(
    os.name != "nt", reason="activation is Windows-only by design"
)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _tree(root: Path, tag: str, version: str, extra: dict | None = None) -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 20)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/change.pyd", f"{tag}-CHANGE".encode() * 10)
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\nCommit: {tag}\n".encode())
    for relative, data in (extra or {}).items():
        _write(root, relative, data)
    return root


def _manifest(root: Path, version: str, omit: tuple[str, ...] = ()) -> dict:
    manifest = update_manifest.build_manifest(root, version)
    if omit:
        manifest["files"] = [
            entry for entry in manifest["files"] if entry["path"] not in omit
        ]
        manifest["file_count"] = len(manifest["files"])
        manifest["total_bytes"] = sum(entry["size"] for entry in manifest["files"])
    return manifest


class _Transport:
    def __init__(self, metadata: dict, files: dict[str, bytes]) -> None:
        self.metadata = metadata
        self.files = files

    def json(self, url: str, timeout: float = 10.0):
        return self.metadata

    def bytes(self, url: str, timeout: float = 30.0, limit: int = 4 * 1024 * 1024):
        if url not in self.files:
            raise update.UpdateError(f"unexpected fetch: {url}")
        return self.files[url]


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


@pytest.fixture()
def signed(tmp_path, monkeypatch):
    """A signed 9.9.9 release whose base is a 9.9.8 install on disk."""

    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    install = _tree(
        tmp_path / "Programs" / "Clipper", "old", "9.9.8",
        extra={
            "_internal/removed.pyd": b"REMOVED-ASSET" * 5,
            "bin/notes.txt": b"user notes",
            "licenses/LICENSE.txt": b"user license",
            "Uninstall.exe": b"NSIS-GENERATED",
        },
    )
    target = _tree(
        tmp_path / "target", "new", "9.9.9",
        extra={"_internal/new.pyd": b"NEW-ASSET" * 5},
    )
    base_manifest = _manifest(
        install, "9.9.8",
        omit=("Uninstall.exe", "bin/notes.txt", "licenses/LICENSE.txt"),
    )
    target_manifest = _manifest(target, "9.9.9")
    plan = update_manifest.diff_manifests(base_manifest, target_manifest)
    archive = tmp_path / "ClipperPayload-9.9.9.zip"
    packed = update_manifest.build_payload(target, plan, archive)
    envelope = update_manifest.payload_envelope(
        base_manifest, target_manifest, plan,
        base_version="9.9.8", target_version="9.9.9",
        archive_bytes=packed["archive_bytes"],
    )
    envelope_bytes = update_manifest.canonical_manifest_bytes(envelope)
    base_bytes = update_manifest.canonical_manifest_bytes(base_manifest)
    sums = (
        f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  ClipperPayload-9.9.9.zip\n"
        f"{hashlib.sha256(envelope_bytes).hexdigest()}  ClipperPayload-9.9.9.json\n"
        f"{hashlib.sha256(base_bytes).hexdigest()}  ClipperManifest-9.9.8.json\n"
    ).encode()
    signature = signing.sign(secret, sums)

    base_url = f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9"
    metadata = {
        "tag_name": "v9.9.9", "name": "v9.9.9", "draft": False, "prerelease": False,
        "html_url": "https://github.com/hatermedia/clipper/releases/tag/v9.9.9",
        "published_at": "2026-12-09T00:00:00Z",
        "assets": [
            {"name": "ClipperSetup-9.9.9.exe", "browser_download_url": f"{base_url}/ClipperSetup-9.9.9.exe", "size": 100},
            {"name": "SHA256SUMS-9.9.9.txt", "browser_download_url": f"{base_url}/SHA256SUMS-9.9.9.txt", "size": len(sums)},
            {"name": "SHA256SUMS-9.9.9.txt.sig", "browser_download_url": f"{base_url}/SHA256SUMS-9.9.9.txt.sig", "size": len(signature)},
            {"name": "ClipperPayload-9.9.9.zip", "browser_download_url": f"{base_url}/ClipperPayload-9.9.9.zip", "size": packed["archive_bytes"]},
            {"name": "ClipperPayload-9.9.9.json", "browser_download_url": f"{base_url}/ClipperPayload-9.9.9.json", "size": len(envelope_bytes)},
            {"name": "ClipperManifest-9.9.8.json", "browser_download_url": f"{base_url}/ClipperManifest-9.9.8.json", "size": len(base_bytes)},
        ],
    }
    files = {
        f"{base_url}/SHA256SUMS-9.9.9.txt": sums,
        f"{base_url}/SHA256SUMS-9.9.9.txt.sig": signature,
        f"{base_url}/ClipperPayload-9.9.9.json": envelope_bytes,
        f"{base_url}/ClipperManifest-9.9.8.json": base_bytes,
    }
    transport = _Transport(metadata, files)
    monkeypatch.setattr(update, "_fetch_json", transport.json)
    monkeypatch.setattr(update, "_fetch_bytes", transport.bytes)
    monkeypatch.setattr(
        update, "_open_url", lambda url, timeout: _Response(archive.read_bytes())
    )
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (public,))

    txn = tmp_path / "ClipperData"
    txn.mkdir()
    monkeypatch.setattr(update, "_local_install_root", lambda: install)
    monkeypatch.setattr(update, "_default_state_root", lambda: txn)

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
    config = launcher_entry.ProvisionedConfig(
        install_dir=install, transaction_root=txn,
        public_keys=(public,), recovery_enabled=True,
    )
    return {
        "install": install, "target": target, "txn": txn, "runner": runner,
        "release": release, "archive": archive, "public": public,
        "secret": secret,
        "base_manifest": base_manifest, "target_manifest": target_manifest,
        "config": config,
    }


def _mock_processes(monkeypatch) -> dict:
    """Record registry writes and app starts instead of performing them."""

    state = {"registry": [], "launches": []}
    monkeypatch.setattr(
        update_activate,
        "_write_registry_version",
        lambda install, version: state["registry"].append((str(install), version)),
    )
    monkeypatch.setattr(
        launcher_entry,
        "_spawn_app",
        lambda config: state["launches"].append(config.exe_path) or True,
    )
    return state


def _stage(signed) -> dict:
    archive, _summary = compact_offer.download_offer(
        signed["release"], install_root=signed["install"]
    )
    return compact_offer.stage_for_runner(
        signed["release"], archive, signed["txn"], install_root=signed["install"]
    )


# --------------------------------------------------------------------------- #
# Offer -> signed stage -> runner
# --------------------------------------------------------------------------- #
def test_offer_binds_exact_root_and_stage_preserves_signed_basenames(signed) -> None:
    offer = compact_offer.build_offer(
        signed["release"], install_root=signed["install"],
        transaction_root=signed["txn"],
    )
    assert offer is not None and offer.eligible

    staged = _stage(signed)
    assert staged["complete"] is True
    assert staged["base_manifest_name"] == "ClipperManifest-9.9.8.json"
    assert staged["envelope_name"] == "ClipperPayload-9.9.9.json"
    assert (signed["txn"] / "ClipperManifest-9.9.8.json").is_file()
    assert not (signed["txn"] / "ClipperManifest-9.9.9.json").exists()
    assert (signed["txn"] / "SHA256SUMS-9.9.9.txt").is_file()
    assert (signed["txn"] / "SHA256SUMS-9.9.9.txt.sig").is_file()

    handoff = compact_offer.hand_off_to_runner(
        signed["install"], wait_pid=4242, transaction_root=signed["txn"]
    )
    assert handoff["runner"] == str(signed["runner"])
    assert handoff["transaction_root"] == str(signed["txn"])

    plan = launcher_entry.apply_staged_update(signed["config"], apply=False)
    assert plan["version"] == "9.9.9"
    assert plan["base_version"] == "9.9.8"


@requires_windows
def test_apply_records_truthful_durable_outcome(signed, monkeypatch) -> None:
    _stage(signed)
    state = _mock_processes(monkeypatch)
    result = launcher_entry.apply_staged_update(
        signed["config"], wait_pid=0, apply=True, relaunch=True
    )
    assert result["applied"] is True
    assert result["relaunched"] is True
    assert state["launches"] == [signed["install"] / "Clipper.exe"]
    assert state["registry"] == [(str(signed["install"]), "9.9.9")]
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    # Removed payload asset does not come back; user files survive.
    assert not (signed["install"] / "_internal/removed.pyd").exists()
    assert (signed["install"] / "bin/notes.txt").read_bytes() == b"user notes"
    assert (signed["install"] / "licenses/LICENSE.txt").read_bytes() == b"user license"
    assert (signed["install"] / "Uninstall.exe").read_bytes() == b"NSIS-GENERATED"

    outcome = compact_offer.latest_apply_outcome(signed["txn"])
    assert outcome is not None
    assert outcome["schema"] == 1
    assert outcome["kind"] == "compact-apply-outcome"
    assert outcome["version"] == "9.9.9"
    assert outcome["base_version"] == "9.9.8"
    assert outcome["status"] == "applied"
    assert outcome["applied"] is True
    assert outcome["relaunched"] is True
    # Plain data only: no executable payload or embedded archive.
    raw = (signed["txn"] / "outcomes" / "apply-9.9.9.json").read_text(encoding="utf-8")
    assert ".exe" not in raw.lower()
    assert ".zip" not in raw.lower()
    outcomes = compact_offer.read_apply_outcomes(signed["txn"])
    assert len(outcomes) == 1


@requires_windows
def test_replayed_version_is_refused_and_recorded(signed, monkeypatch) -> None:
    _stage(signed)
    _mock_processes(monkeypatch)
    # The live tree now claims the same version as the target: a replay.
    _write(signed["install"], "BUILD_INFO.txt", b"Clipper 9.9.9\n")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(signed["config"], wait_pid=0, apply=True)
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    outcome = compact_offer.latest_apply_outcome(signed["txn"])
    assert outcome is not None and outcome["status"] == "refused"
    assert outcome["applied"] is False


def test_wrong_or_nonstandard_roots_fall_back_to_full_installer(signed, tmp_path) -> None:
    other_txn = tmp_path / "OtherData"
    other_txn.mkdir()
    assert compact_offer.build_offer(
        signed["release"], install_root=signed["install"], transaction_root=other_txn
    ) is None

    stage = compact_offer.stage_for_runner
    with pytest.raises(compact_offer.CompactOfferError):
        # The provisioned launcher names a different transaction root.
        archive, _ = compact_offer.download_offer(
            signed["release"], install_root=signed["install"]
        )
        stage(signed["release"], archive, other_txn, install_root=signed["install"])

    # A runner config for a different install is not adopted as this install.
    config_path = signed["runner"].parent / "launcher.json"
    config_path.write_text(
        json.dumps({
            "schema": 1,
            "install_dir": str(tmp_path / "Elsewhere" / "Clipper"),
            "transaction_root": str(signed["txn"]),
        }),
        encoding="utf-8",
    )
    assert compact_offer.build_offer(
        signed["release"], install_root=signed["install"],
        transaction_root=signed["txn"],
    ) is None


def test_runner_gate_requires_recovery_trust_and_separate_roots(signed, monkeypatch) -> None:
    config_path = signed["runner"].parent / "launcher.json"

    def write(**overrides) -> None:
        raw = {
            "schema": 1,
            "install_dir": str(signed["install"]),
            "transaction_root": str(signed["txn"]),
            "exe_name": "Clipper.exe",
            "recovery_enabled": True,
        }
        raw.update(overrides)
        config_path.write_text(json.dumps(raw), encoding="utf-8")

    write(recovery_enabled=False)
    assert compact_offer.build_offer(
        signed["release"], install_root=signed["install"],
        transaction_root=signed["txn"],
    ) is None
    with pytest.raises(compact_offer.CompactOfferError):
        _stage(signed)

    write(public_keys=["00" * 32])
    with pytest.raises(compact_offer.CompactOfferError):
        _stage(signed)

    # A transaction root nested inside the install is not a stable hand-off.
    nested = signed["install"] / "updates"
    nested.mkdir()
    write(transaction_root=str(nested))
    with pytest.raises(compact_offer.CompactOfferError):
        _stage(signed)


def test_no_pinned_key_disables_the_compact_route(signed, monkeypatch) -> None:
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ())
    assert compact_offer.build_offer(
        signed["release"], install_root=signed["install"],
        transaction_root=signed["txn"],
    ) is None
    with pytest.raises(compact_offer.CompactOfferError):
        _stage(signed)


def test_cross_volume_is_refused(signed, monkeypatch) -> None:
    monkeypatch.setattr(compact_offer, "_same_volume", lambda a, b: False)
    assert compact_offer.build_offer(
        signed["release"], install_root=signed["install"],
        transaction_root=signed["txn"],
    ) is None
    archive, _ = compact_offer.download_offer(
        signed["release"], install_root=signed["install"]
    )
    with pytest.raises(compact_offer.CompactOfferError):
        compact_offer.stage_for_runner(
            signed["release"], archive, signed["txn"],
            install_root=signed["install"],
        )


def test_insufficient_free_space_is_refused(signed, monkeypatch) -> None:
    monkeypatch.setattr(compact_offer, "_free_bytes", lambda path: 0)
    archive, _ = compact_offer.download_offer(
        signed["release"], install_root=signed["install"]
    )
    with pytest.raises(compact_offer.CompactOfferError):
        compact_offer.stage_for_runner(
            signed["release"], archive, signed["txn"],
            install_root=signed["install"],
        )


def test_corrupt_base_is_not_offered(signed) -> None:
    _write(signed["install"], "_internal/change.pyd", b"CORRUPTED")
    offer = compact_offer.build_offer(
        signed["release"], install_root=signed["install"],
        transaction_root=signed["txn"],
    )
    assert offer is not None and offer.eligible is False
    assert offer.reason == "base_corrupted"
    with pytest.raises(compact_offer.CompactOfferError):
        compact_offer.download_offer(
            signed["release"], install_root=signed["install"]
        )


# --------------------------------------------------------------------------- #
# Interruption before and after the swaps
# --------------------------------------------------------------------------- #
def _prepare_interrupted(signed, state: str) -> dict:
    _stage(signed)
    backup = signed["txn"] / "backup-9.9.9"
    os.replace(signed["install"], backup)
    journal = update_activate.ActivationJournal(
        root=signed["txn"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256=update_manifest.manifest_digest(
            signed["target_manifest"]
        ),
        install_dir=signed["install"], staging_dir=signed["txn"] / "staged",
        backup_dir=backup, state=state,
    )
    update_activate._write_journal(journal)
    return {"backup": backup}


@requires_windows
def test_interruption_before_swap_restores_signed_base(signed, monkeypatch) -> None:
    _mock_processes(monkeypatch)
    at = _prepare_interrupted(signed, update_activate.STATE_SWAPPED)
    outcome = update_activate.recover_interrupted_activation(
        signed["txn"], install_dir=signed["install"], public_keys=(signed["public"],)
    )
    assert outcome == "rolled_back"
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    assert (signed["install"] / "bin/notes.txt").is_file()
    assert not at["backup"].exists()


@requires_windows
def test_interruption_after_swap_commits_only_the_signed_target(signed, monkeypatch) -> None:
    _mock_processes(monkeypatch)
    at = _prepare_interrupted(signed, update_activate.STATE_VERIFIED)
    # Complete the second rename: the verified target is live, journal is stale.
    os.replace(signed["txn"] / "staged", signed["install"])
    outcome = update_activate.recover_interrupted_activation(
        signed["txn"], install_dir=signed["install"], public_keys=(signed["public"],)
    )
    assert outcome == "committed"
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    assert not (signed["install"] / "_internal/removed.pyd").exists()
    assert (signed["install"] / "bin/notes.txt").read_bytes() == b"user notes"
    assert (signed["install"] / "licenses/LICENSE.txt").read_bytes() == b"user license"
    assert (signed["install"] / "Uninstall.exe").is_file()
    assert not at["backup"].exists()


@requires_windows
def test_recovery_refuses_an_unverifiable_stale_journal(signed, monkeypatch) -> None:
    _mock_processes(monkeypatch)
    at = _prepare_interrupted(signed, update_activate.STATE_VERIFIED)
    os.replace(signed["txn"] / "staged", signed["install"])
    # Break the signed chain after the swap; recovery must not guess.
    (signed["txn"] / "SHA256SUMS-9.9.9.txt.sig").write_bytes(b"0" * 64)
    outcome = update_activate.recover_interrupted_activation(
        signed["txn"], install_dir=signed["install"], public_keys=(signed["public"],)
    )
    assert outcome == "unresolved"
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    assert at["backup"].is_dir()


def test_removed_declared_asset_is_never_resurrected_by_carry_forward(
    tmp_path,
) -> None:
    backup = _tree(tmp_path / "backup", "old", "9.9.8", extra={
        "tools/old.bin": b"OLD-PAYLOAD",
        "bin/notes.txt": b"user notes",
        "licenses/LICENSE.txt": b"user license",
    })
    install = tmp_path / "live"
    install.mkdir()
    target = {"files": []}
    base = _manifest(backup, "9.9.8", omit=("bin/notes.txt", "licenses/LICENSE.txt"))
    update_activate._carry_forward(backup, install, target, base)
    assert not (install / "tools/old.bin").exists()
    assert (install / "bin/notes.txt").read_bytes() == b"user notes"
    assert (install / "licenses/LICENSE.txt").read_bytes() == b"user license"


# --------------------------------------------------------------------------- #
# No-journal launch and outcome reader hardening
# --------------------------------------------------------------------------- #
def test_healthy_no_journal_launch_needs_no_recovery(signed, monkeypatch) -> None:
    launched: list = []
    monkeypatch.setattr(
        launcher_entry, "launch", lambda config, argv=None: launched.append(True) or 0
    )
    assert not (signed["txn"] / "activation.json").exists()
    result = launcher_entry.route(signed["config"])
    assert result["action"] == "launched"
    assert launched == [True]


def test_outcome_reader_ignores_corrupt_and_foreign_files(tmp_path) -> None:
    folder = tmp_path / "outcomes"
    folder.mkdir()
    (folder / "apply-9.9.9.json").write_text("{not json", encoding="utf-8")
    (folder / "apply-1.0.0.json").write_text(
        json.dumps({"schema": 99, "kind": "other"}), encoding="utf-8"
    )
    assert compact_offer.read_apply_outcomes(tmp_path) == []
    assert compact_offer.latest_apply_outcome(tmp_path) is None


# --------------------------------------------------------------------------- #
# Route reconciliation + concurrency lock
# --------------------------------------------------------------------------- #
def _publish_next_release(
    tmp_path, monkeypatch, secret: bytes, install: Path, version: str, base_version: str
) -> update.ReleaseInfo:
    """Publish a signed successor from the current live install. Test-only."""

    target = _tree(
        tmp_path / f"target-{version}", "next", version,
        extra={"_internal/newer.pyd": b"NEWER" * 8},
    )
    base_manifest = _manifest(
        install, base_version,
        omit=("Uninstall.exe", "bin/notes.txt", "licenses/LICENSE.txt"),
    )
    target_manifest = _manifest(target, version)
    plan = update_manifest.diff_manifests(base_manifest, target_manifest)
    archive = tmp_path / f"ClipperPayload-{version}.zip"
    packed = update_manifest.build_payload(target, plan, archive)
    envelope = update_manifest.payload_envelope(
        base_manifest, target_manifest, plan,
        base_version=base_version, target_version=version,
        archive_bytes=packed["archive_bytes"],
    )
    envelope_bytes = update_manifest.canonical_manifest_bytes(envelope)
    base_bytes = update_manifest.canonical_manifest_bytes(base_manifest)
    sums = (
        f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  ClipperPayload-{version}.zip\n"
        f"{hashlib.sha256(envelope_bytes).hexdigest()}  ClipperPayload-{version}.json\n"
        f"{hashlib.sha256(base_bytes).hexdigest()}  ClipperManifest-{base_version}.json\n"
    ).encode()
    signature = signing.sign(secret, sums)
    base_url = (
        f"https://github.com/{update.GITHUB_REPO}/releases/download/v{version}"
    )
    metadata = {
        "tag_name": f"v{version}", "name": f"v{version}",
        "draft": False, "prerelease": False,
        "html_url": f"https://github.com/hatermedia/clipper/releases/tag/v{version}",
        "published_at": "2026-12-10T00:00:00Z",
        "assets": [
            {"name": f"ClipperSetup-{version}.exe", "browser_download_url": f"{base_url}/ClipperSetup-{version}.exe", "size": 100},
            {"name": f"SHA256SUMS-{version}.txt", "browser_download_url": f"{base_url}/SHA256SUMS-{version}.txt", "size": len(sums)},
            {"name": f"SHA256SUMS-{version}.txt.sig", "browser_download_url": f"{base_url}/SHA256SUMS-{version}.txt.sig", "size": len(signature)},
            {"name": f"ClipperPayload-{version}.zip", "browser_download_url": f"{base_url}/ClipperPayload-{version}.zip", "size": packed["archive_bytes"]},
            {"name": f"ClipperPayload-{version}.json", "browser_download_url": f"{base_url}/ClipperPayload-{version}.json", "size": len(envelope_bytes)},
            {"name": f"ClipperManifest-{base_version}.json", "browser_download_url": f"{base_url}/ClipperManifest-{base_version}.json", "size": len(base_bytes)},
        ],
    }
    files = {
        f"{base_url}/SHA256SUMS-{version}.txt": sums,
        f"{base_url}/SHA256SUMS-{version}.txt.sig": signature,
        f"{base_url}/ClipperPayload-{version}.json": envelope_bytes,
        f"{base_url}/ClipperManifest-{base_version}.json": base_bytes,
    }
    transport = _Transport(metadata, files)
    archive_bytes = archive.read_bytes()
    monkeypatch.setattr(update, "_fetch_json", transport.json)
    monkeypatch.setattr(update, "_fetch_bytes", transport.bytes)
    monkeypatch.setattr(
        update, "_open_url", lambda url, timeout: _Response(archive_bytes)
    )
    return update.ReleaseInfo(
        version=version, tag=f"v{version}", name=f"v{version}", notes="",
        page_url=f"{base_url}", published_at="",
        installer_name=f"ClipperSetup-{version}.exe",
        installer_url=f"{base_url}/ClipperSetup-{version}.exe", installer_size=100,
        checksums_name=f"SHA256SUMS-{version}.txt",
        checksums_url=f"{base_url}/SHA256SUMS-{version}.txt",
        signature_name=f"SHA256SUMS-{version}.txt.sig",
        signature_url=f"{base_url}/SHA256SUMS-{version}.txt.sig",
        payload_name=f"ClipperPayload-{version}.zip",
        payload_url=f"{base_url}/ClipperPayload-{version}.zip",
        payload_size=packed["archive_bytes"],
        payload_envelope_name=f"ClipperPayload-{version}.json",
        payload_envelope_url=f"{base_url}/ClipperPayload-{version}.json",
        payload_base_version=base_version,
        payload_base_manifest_name=f"ClipperManifest-{base_version}.json",
        payload_base_manifest_url=f"{base_url}/ClipperManifest-{base_version}.json",
    )


def _stage_and_apply(release, config, install) -> dict:
    archive, _ = compact_offer.download_offer(release, install_root=install)
    compact_offer.stage_for_runner(
        release, archive, config.transaction_root, install_root=install
    )
    return launcher_entry.apply_staged_update(config, wait_pid=0, apply=True)


@requires_windows
def test_route_reconciles_before_swap_then_route_again_and_next_update(
    signed, monkeypatch
) -> None:
    _stage(signed)
    backup = signed["txn"] / "backup-9.9.9"
    os.replace(signed["install"], backup)
    journal = update_activate.ActivationJournal(
        root=signed["txn"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256=update_manifest.manifest_digest(signed["target_manifest"]),
        install_dir=signed["install"], staging_dir=signed["txn"] / "staged",
        backup_dir=backup, state=update_activate.STATE_SWAPPED,
    )
    update_activate._write_journal(journal)

    launched: list = []
    monkeypatch.setattr(
        launcher_entry, "launch", lambda config, argv=None: launched.append(True) or 0
    )
    first = launcher_entry.route(signed["config"])
    assert first["action"] == "recovered_and_launched"
    assert first["recovery"] == "rolled_back"
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    assert not (signed["txn"] / "activation.json").exists()

    second = launcher_entry.route(signed["config"])
    assert second["action"] == "launched"
    assert second["recovery"] == "none"

    _mock_processes(monkeypatch)
    result = _stage_and_apply(signed["release"], signed["config"], signed["install"])
    assert result["applied"] is True
    assert result["version"] == "9.9.9"
    assert len(launched) == 2


@requires_windows
def test_route_reconciles_after_swap_then_route_again_and_next_update(
    signed, monkeypatch
) -> None:
    _stage(signed)
    backup = signed["txn"] / "backup-9.9.9"
    os.replace(signed["install"], backup)
    os.replace(signed["txn"] / "staged", signed["install"])
    journal = update_activate.ActivationJournal(
        root=signed["txn"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256=update_manifest.manifest_digest(signed["target_manifest"]),
        install_dir=signed["install"], staging_dir=signed["txn"] / "staged",
        backup_dir=backup, state=update_activate.STATE_VERIFIED,
    )
    update_activate._write_journal(journal)

    launched: list = []
    monkeypatch.setattr(
        launcher_entry, "launch", lambda config, argv=None: launched.append(True) or 0
    )
    first = launcher_entry.route(signed["config"])
    assert first["action"] == "recovered_and_launched"
    assert first["recovery"] == "committed"
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    assert (signed["install"] / "bin/notes.txt").is_file()
    assert not (signed["install"] / "_internal/removed.pyd").exists()
    assert not (signed["txn"] / "activation.json").exists()

    second = launcher_entry.route(signed["config"])
    assert second["action"] == "launched"

    _mock_processes(monkeypatch)
    next_release = _publish_next_release(
        signed["txn"].parent, monkeypatch, signed["secret"],
        signed["install"], "9.9.10", "9.9.9",
    )
    result = _stage_and_apply(next_release, signed["config"], signed["install"])
    assert result["applied"] is True
    assert result["version"] == "9.9.10"


@requires_windows
def test_route_refuses_a_tampered_chain_after_swap(signed, monkeypatch) -> None:
    _stage(signed)
    backup = signed["txn"] / "backup-9.9.9"
    os.replace(signed["install"], backup)
    os.replace(signed["txn"] / "staged", signed["install"])
    journal = update_activate.ActivationJournal(
        root=signed["txn"], version="9.9.9", base_version="9.9.8",
        target_manifest_sha256=update_manifest.manifest_digest(signed["target_manifest"]),
        install_dir=signed["install"], staging_dir=signed["txn"] / "staged",
        backup_dir=backup, state=update_activate.STATE_VERIFIED,
    )
    update_activate._write_journal(journal)
    (signed["txn"] / "SHA256SUMS-9.9.9.txt.sig").write_bytes(b"0" * 64)

    launched: list = []
    monkeypatch.setattr(
        launcher_entry, "launch", lambda config, argv=None: launched.append(True) or 0
    )
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.route(signed["config"])
    assert launched == []
    # The verified target stays live, the backup is retained, and the journal is
    # left for a future trusted reconciliation.
    assert (signed["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    assert backup.is_dir()
    assert (signed["txn"] / "activation.json").exists()


@requires_windows
def test_route_refuses_while_another_transaction_holds_the_lock(
    signed, monkeypatch, tmp_path
) -> None:
    import subprocess
    import sys
    import time

    marker = tmp_path / "lock-held"
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[3])\n"
        "from clipper.update_activate import transaction_lock\n"
        "with transaction_lock(Path(sys.argv[1])):\n"
        "    Path(sys.argv[2]).write_text('held')\n"
        "    time.sleep(8)\n"
    )
    src = str(Path(__file__).resolve().parents[1] / "src")
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(signed["txn"]), str(marker), src]
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not marker.exists():
            time.sleep(0.05)
        assert marker.is_file()

        launched: list = []
        monkeypatch.setattr(
            launcher_entry, "launch",
            lambda config, argv=None: launched.append(True) or 0,
        )
        with pytest.raises(launcher_entry.EntryError):
            launcher_entry.route(signed["config"])
        assert launched == []
        assert (signed["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    finally:
        holder.terminate()
        try:
            holder.wait(timeout=10)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait(timeout=10)
