"""Guard tests: activation workspaces must never default to the real user dir.

An earlier harness called the compact path without a state root and staging wrote
a completion marker into the real ``%LOCALAPPDATA%\\Clipper\\updates``. These
tests pin that both the staging-only and activation paths always use an explicit
state root the caller supplied, and that the default resolver is the only place
the real user directory is named.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from clipper import update, update_activate

ROOT = Path(__file__).resolve().parents[1]
requires_windows = pytest.mark.skipif(
    os.name != "nt", reason="activation is Windows-only by design"
)


def test_prepare_activation_root_requires_a_supplied_state_root_to_stay_inside_it(
    tmp_path: Path,
) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    (install / "Clipper.exe").write_bytes(b"MZ")
    state = tmp_path / "state"
    state.mkdir()

    root = update_activate.prepare_activation_root(install, "9.9.9", state_root=state)
    assert str(state) in str(root)


def test_prepare_activation_root_refuses_unsafe_version(tmp_path: Path) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    for bad in ("..", "a/b", "a\\b", "C:x"):
        with pytest.raises(update_activate.ActivationError):
            update_activate.prepare_activation_root(install, bad, state_root=tmp_path)


def test_staging_path_resolves_state_root_explicitly() -> None:
    """The staging branch must resolve a state root before creating a workspace.

    Reading the source is deliberate: this pins that no code path calls
    ``prepare_activation_root`` with an implicit ``None`` state root when the
    caller did not ask for the real user directory.
    """

    source = (ROOT / "src" / "clipper" / "update.py").read_text(encoding="utf-8")
    start = source.index("if not activate_now:")
    block = source[start:start + 700]
    assert "_default_state_root()" in block or "state_root" in block
    assert "state_root=None" not in block


def test_default_state_root_is_the_only_real_user_path() -> None:
    """One function names LOCALAPPDATA for updates; everything else takes it."""

    source = (ROOT / "src" / "clipper" / "update_activate.py").read_text(encoding="utf-8")
    # The activation module must not reach for the real user dir on its own.
    assert "LOCALAPPDATA" not in source


@requires_windows
def test_run_compact_update_staging_uses_the_supplied_state_root(
    tmp_path: Path, monkeypatch
) -> None:
    """Even the staging-only path must not touch the real updates directory."""

    from clipper import update_manifest

    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    (install / "Clipper.exe").write_bytes(b"OLD")
    (install / "_internal" / "clipper").mkdir(parents=True)
    (install / "_internal" / "clipper" / "__init__.py").write_bytes(b"# pkg\n")

    target = tmp_path / "target"
    (target / "_internal" / "clipper").mkdir(parents=True)
    (target / "Clipper.exe").write_bytes(b"NEW")
    (target / "_internal" / "clipper" / "__init__.py").write_bytes(b"# pkg\n")

    base = update_manifest.build_manifest(install, "9.9.8")
    tgt = update_manifest.build_manifest(target, "9.9.9")
    plan = update_manifest.diff_manifests(base, tgt)
    archive = tmp_path / "payload.zip"
    update_manifest.build_payload(target, plan, archive)

    state = tmp_path / "state"
    state.mkdir()

    sentinel = tmp_path / "real-user-dir-should-not-be-used"
    monkeypatch.setattr(update, "_default_state_root", lambda: sentinel)

    candidate = update.CompactPlan(
        True,
        "eligible",
        release=update.ReleaseInfo(
            version="9.9.9", tag="v9.9.9", name="n", notes="",
            page_url="p", published_at="", payload_base_version="9.9.8",
        ),
        base_manifest=base,
        envelope={"target_manifest": tgt, "base_version": "9.9.8",
                  "target_version": "9.9.9"},
        plan_summary={},
        payload_bytes=archive.stat().st_size,
        install_root=install,
    )

    import clipper.update as update_module

    monkeypatch.setattr(update_module, "compact_updates_available", lambda: True)
    monkeypatch.setattr(update_module, "_local_install_root", lambda: install)

    result = update.run_compact_update(
        candidate,
        payload_archive=archive,
        activate_now=False,
        state_root=state,
    )
    # The workspace landed under the supplied state root, not the sentinel.
    assert str(state) in str(result.staging_root)
    assert not sentinel.exists()
