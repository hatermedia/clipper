"""Journal terminal states: rolled_back versus unresolved, and no unsafe clear.

These tests do not execute an installer; they exercise the shipped journal and
byte lock directly with temporary roots and sentinel files.
"""

from __future__ import annotations

import pytest

import harness
from clipper import update_activate


def test_marker_forces_unresolved_and_never_clears_the_journal(tmp_path):
    root = tmp_path / "state"
    install = tmp_path / "install"
    install.mkdir()
    harness.write_file(install / "qa-user.txt", b"keep me\r\n")
    harness.write_file(root / "setup-interlock.json", b"{}")
    journal = harness.write_journal(root, install, "rolled_back")
    before = harness.snapshot(root)

    assert (
        update_activate.recover_interrupted_activation(root, install_dir=install)
        == "unresolved"
    )
    assert journal.is_file(), "a marker must block the terminal clear"
    assert harness.snapshot(root) == before
    assert (install / "qa-user.txt").read_bytes() == b"keep me\r\n"

    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(root):
            raise AssertionError("the marker must block before entering the lock")
    assert journal.is_file()


def test_terminal_rolled_back_journal_is_cleared_only_without_a_marker(tmp_path):
    root = tmp_path / "state"
    install = tmp_path / "install"
    install.mkdir()
    harness.write_file(install / "qa-user.txt", b"keep me\r\n")
    journal = harness.write_journal(root, install, "rolled_back")

    assert (
        update_activate.recover_interrupted_activation(root, install_dir=install)
        == "none"
    )
    assert not journal.exists()
    assert (install / "qa-user.txt").read_bytes() == b"keep me\r\n"


def test_interrupted_journal_without_signed_authority_is_unresolved(tmp_path):
    root = tmp_path / "state"
    install = tmp_path / "install"
    install.mkdir()
    harness.write_file(install / "qa-user.txt", b"keep me\r\n")
    journal = harness.write_journal(root, install, "prepared")
    before = journal.read_bytes()

    assert (
        update_activate.recover_interrupted_activation(root, install_dir=install)
        == "unresolved"
    )
    assert journal.read_bytes() == before
    assert update_activate.recovery_needed(root) is True
    assert (install / "qa-user.txt").read_bytes() == b"keep me\r\n"


def test_exact_root_mismatch_is_unresolved_without_moving(tmp_path):
    root = tmp_path / "state"
    install = tmp_path / "install"
    other = tmp_path / "other-install"
    install.mkdir()
    other.mkdir()
    harness.write_file(install / "qa-user.txt", b"keep me\r\n")
    journal = harness.write_journal(root, install, "swapped")
    before = journal.read_bytes()

    assert (
        update_activate.recover_interrupted_activation(root, install_dir=other)
        == "unresolved"
    )
    assert journal.read_bytes() == before
    assert (install / "qa-user.txt").read_bytes() == b"keep me\r\n"


def test_rolled_back_is_terminal_and_prepared_is_not(tmp_path):
    root = tmp_path / "state"
    install = tmp_path / "install"
    install.mkdir()

    harness.write_journal(root, install, "rolled_back")
    assert update_activate.recovery_needed(root) is False
    harness.write_journal(root, install, "prepared")
    assert update_activate.recovery_needed(root) is True


def test_directory_at_the_marker_path_blocks(tmp_path):
    root = tmp_path / "state"
    (root / "setup-interlock.json").mkdir(parents=True)

    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(root):
            raise AssertionError("a directory at the marker path must block")


def test_reconciliation_bypass_is_explicit_and_still_uses_the_lock(tmp_path):
    root = tmp_path / "state"
    root.mkdir()
    harness.write_file(root / "setup-interlock.json", b"{}")

    with update_activate.transaction_lock(root, allow_setup_marker=True):
        with pytest.raises(update_activate.TransactionBusy):
            with update_activate.transaction_lock(root, allow_setup_marker=True):
                raise AssertionError("the bypass must not bypass the byte lock")
    assert (root / "setup-interlock.json").is_file()
