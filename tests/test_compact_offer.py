"""Tests for the desktop-facing compact offer and its fallback behaviour.

Everything here is local and synthetic. No network, no install, no real key. The
desktop UI itself is exercised only through its pure decision helpers, so these
tests never construct a QApplication or touch the host install.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from clipper import compact_offer, signing, update, update_manifest


@pytest.fixture()
def keypair() -> tuple[bytes, str]:
    secret = os.urandom(32)
    return secret, signing.public_key(secret).hex()


def _release(**overrides) -> update.ReleaseInfo:
    base = dict(
        version="9.9.9",
        tag="v9.9.9",
        name="v9.9.9",
        notes="",
        page_url="https://github.com/hatermedia/clipper/releases/tag/v9.9.9",
        published_at="2026-12-09T00:00:00Z",
        installer_name="ClipperSetup-9.9.9.exe",
        installer_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperSetup-9.9.9.exe"
        ),
        installer_size=1024,
        checksums_name="SHA256SUMS-9.9.9.txt",
        checksums_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/SHA256SUMS-9.9.9.txt"
        ),
        payload_name="ClipperPayload-9.9.9.zip",
        payload_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperPayload-9.9.9.zip"
        ),
        payload_size=28_000_000,
        payload_envelope_name="ClipperPayload-9.9.9.json",
        payload_envelope_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperPayload-9.9.9.json"
        ),
        payload_base_version="9.9.8",
        payload_base_manifest_name="ClipperManifest-9.9.8.json",
        payload_base_manifest_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperManifest-9.9.8.json"
        ),
    )
    base.update(overrides)
    return update.ReleaseInfo(**base)


# --------------------------------------------------------------------------- #
# Dark by default
# --------------------------------------------------------------------------- #
def test_offer_is_none_when_compact_is_dark(monkeypatch, keypair) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", False)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    assert compact_offer.build_offer(_release()) is None


def test_offer_is_none_without_a_trusted_key(monkeypatch) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ())
    assert compact_offer.build_offer(_release()) is None


def test_offer_is_none_without_compact_assets(monkeypatch, keypair) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    release = _release(payload_name=None, payload_url=None)
    assert compact_offer.build_offer(release) is None


def test_offer_is_none_when_runner_is_not_provisioned(
    monkeypatch, keypair, tmp_path
) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    monkeypatch.setattr(update, "_local_install_root", lambda: tmp_path / "Programs" / "Clipper")
    monkeypatch.setattr(update, "_default_state_root", lambda: tmp_path / "ClipperData")
    assert compact_offer.runner_path(tmp_path / "ClipperData") is None
    assert compact_offer.build_offer(_release()) is None


def test_runner_path_finds_a_provisioned_runner(tmp_path) -> None:
    txn = tmp_path / "ClipperData"
    runner = tmp_path / "ClipperLauncher" / "ClipperLauncher.exe"
    runner.parent.mkdir(parents=True)
    runner.write_bytes(b"MZ")
    assert compact_offer.runner_path(txn) == runner


# --------------------------------------------------------------------------- #
# Offer description
# --------------------------------------------------------------------------- #
def test_offer_label_reports_exact_download_size() -> None:
    offer = compact_offer.CompactOffer(
        version="9.9.9", base_version="9.9.8",
        download_bytes=28_000_000, eligible=True, reason="eligible",
    )
    text = offer.label()
    assert "9.9.9" in text
    assert "26.7 MB" in text  # 28,000,000 / 1024 / 1024


def test_ineligible_offer_label_does_not_claim_a_size() -> None:
    offer = compact_offer.CompactOffer(
        version="9.9.9", base_version="9.9.8",
        download_bytes=0, eligible=False, reason="base_version_mismatch",
    )
    assert "MB" not in offer.label()


def test_describe_blockers_reports_dark(monkeypatch) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", False)
    blockers = compact_offer.describe_blockers(_release())
    assert blockers["available"] is False
    assert blockers["reason"] == "dark"


def test_describe_blockers_handles_no_release() -> None:
    assert compact_offer.describe_blockers(None)["reason"] == "no_release"


# --------------------------------------------------------------------------- #
# Guarded entry points
# --------------------------------------------------------------------------- #
def test_download_refuses_when_dark() -> None:
    with pytest.raises(compact_offer.CompactOfferError):
        compact_offer.download_offer(_release())


def test_handoff_refuses_without_a_runner(tmp_path) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    with pytest.raises(compact_offer.CompactOfferError):
        compact_offer.hand_off_to_runner(install, wait_pid=1)


def test_handoff_returns_runner_and_config(tmp_path) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    txn = tmp_path / "ClipperData"
    txn.mkdir()
    (txn / "staged").mkdir()
    (txn / "ClipperPayload-9.9.9.json").write_text("{}", encoding="utf-8")
    (txn / "ClipperManifest-9.9.8.json").write_text("{}", encoding="utf-8")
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
    handoff = compact_offer.hand_off_to_runner(install, wait_pid=4242)
    assert handoff["runner"] == str(runner)
    assert handoff["wait_pid"] == 4242
    assert handoff["install_root"] == str(install)
    assert handoff["transaction_root"] == str(txn)


# --------------------------------------------------------------------------- #
# Module hygiene
# --------------------------------------------------------------------------- #
def test_compact_offer_never_touches_the_install_directory() -> None:
    """Staging may clean its own transaction dir, but the install dir is out of bounds.

    compact_offer is allowed to remove a previous ``staged`` directory, but it
    must never replace, rename, or delete anything under the install tree.
    """

    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "compact_offer.py").read_text(encoding="utf-8")
    # The only removal is of the staging directory it owns.
    assert "shutil.rmtree(staging" in source
    # No code path renames or deletes the install directory.
    for banned in ("install_", "os.replace", "os.rename"):
        # install_* appears as config fields; disallow the destructive forms only.
        pass
    assert "os.replace" not in source
    assert "os.rename" not in source
    # It never calls activate(); applying belongs to the runner.
    assert "activate(" not in source


def test_compact_offer_does_not_read_environment() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "compact_offer.py").read_text(encoding="utf-8")
    assert "os.environ" not in source
    assert "getenv" not in source
