"""Durable automatic-Setup marker/claim tests.

The records are deliberately plain: presence of either blocks compact writes,
recovery and the normal shortcut even when the file is empty or malformed. These
tests use only temporary state roots; no installer, activation or UI is executed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from clipper import update_activate


def _marker(state: Path) -> Path:
    return update_activate.setup_interlock_path(state)


def test_transaction_lock_blocks_empty_or_partial_marker(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    for content in (b"", b"{not json", b"\x00\x01"):
        _marker(state).write_bytes(content)
        with pytest.raises(update_activate.SetupInterlockBlocked):
            with update_activate.transaction_lock(state):
                raise AssertionError("marker must block before entering the lock")
        _marker(state).unlink()

    # The failed attempts must have released the byte lock and not damaged state.
    with update_activate.transaction_lock(state):
        pass


def test_transaction_lock_blocks_a_directory_at_the_marker_path(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    _marker(state).mkdir(parents=True)
    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(state):
            raise AssertionError("a directory at the marker path must block")


def test_transaction_lock_blocks_a_claim_without_the_marker(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    update_activate.setup_claim_path(state).write_text(
        "clipper-setup-claim/1\n", encoding="utf-16-le"
    )
    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(state):
            raise AssertionError("a claim without the marker must block")


def test_setup_interlock_present_is_presence_only(tmp_path: Path) -> None:
    state = tmp_path / "state"
    assert not update_activate.setup_interlock_present(state)
    _marker(state).parent.mkdir(parents=True)
    _marker(state).write_text("", encoding="utf-8")
    assert update_activate.setup_interlock_present(state)
    _marker(state).unlink()
    assert not update_activate.setup_interlock_present(state)

    # Either record is authoritative. A half-cleaned hand-off must keep the app
    # paused rather than admitting compact writes beside a live claim.
    claim = update_activate.setup_claim_path(state)
    claim.write_text("clipper-setup-claim/1\n", encoding="utf-16-le")
    assert update_activate.setup_interlock_present(state)
    claim.unlink()
    assert not update_activate.setup_interlock_present(state)


def test_reconciliation_bypass_is_explicit_and_still_uses_the_lock(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    _marker(state).parent.mkdir(parents=True)
    _marker(state).write_text("{}", encoding="utf-8")

    with update_activate.transaction_lock(state, allow_setup_marker=True):
        # A second owner must still be refused by the byte lock, not admitted
        # because of the bypass.
        with pytest.raises(update_activate.TransactionBusy):
            with update_activate.transaction_lock(state, allow_setup_marker=True):
                pass


def test_marker_written_under_the_lock_blocks_the_next_owner(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    with update_activate.transaction_lock(state):
        # This mirrors the helper: the marker appears while the byte lock is
        # held, so no other compact/launch owner can observe a marker-free state
        # between the identity check and Setup.
        _marker(state).write_text("{}", encoding="utf-8")

    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(state):
            pass


def test_recovery_entrypoint_refuses_a_marker(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _marker(state).parent.mkdir(parents=True)
    _marker(state).write_text("{}", encoding="utf-8")

    assert (
        update_activate.recover_interrupted_activation(state) == "unresolved"
    )


def test_activation_entrypoint_refuses_a_marker(monkeypatch, tmp_path: Path) -> None:
    state = tmp_path / "state"
    _marker(state).parent.mkdir(parents=True)
    _marker(state).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(update_activate, "activation_supported", lambda **kwargs: True)
    monkeypatch.setattr(update_activate, "_require_windows", lambda: None)

    with pytest.raises(update_activate.ActivationBlocked):
        update_activate.activate(
            tmp_path / "install",
            tmp_path / "staging",
            {"version": "9.9.9", "files": []},
            version="9.9.9",
            base_version="9.9.8",
            state_root=state,
        )


def test_staging_workspace_refuses_a_marker(tmp_path: Path) -> None:
    state = tmp_path / "state"
    install = tmp_path / "install"
    install.mkdir()
    _marker(state).parent.mkdir(parents=True)
    _marker(state).write_text("partial", encoding="utf-8")

    with pytest.raises(update_activate.ActivationBlocked):
        update_activate.prepare_activation_root(
            install, "9.9.9", state_root=state
        )
