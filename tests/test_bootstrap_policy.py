"""Pins the 0.9.9 bootstrap trust anchor and its deliberate non-claims."""

from __future__ import annotations

from pathlib import Path

from clipper import update as clipper_update

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP_KEY = "6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b"


def test_source_pins_the_bootstrap_key() -> None:
    source = (ROOT / "src" / "clipper" / "update.py").read_text(encoding="utf-8")
    assert BOOTSTRAP_KEY in source
    assert "UPDATE_PUBLIC_KEYS: tuple[str, ...] = (" in source


def test_checked_out_package_enforces_signatures() -> None:
    assert clipper_update.UPDATE_PUBLIC_KEYS == (BOOTSTRAP_KEY,)
    assert clipper_update.signature_enforced() is True


def test_bootstrap_does_not_ship_the_launcher_or_compact_client() -> None:
    # 0.9.9 is a signed-trust bootstrap only. Adding either module here would be
    # a new feature and needs its own real-package validation.
    assert not (ROOT / "src" / "clipper" / "launcher_entry.py").exists()
    assert not (ROOT / "src" / "clipper" / "compact_offer.py").exists()
    assert not (ROOT / "src" / "clipper" / "update_activate.py").exists()
