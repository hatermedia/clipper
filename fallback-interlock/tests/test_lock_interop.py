"""Exact byte-lock interop, both directions.

Owner A: the shipped ``update_activate.transaction_lock`` (msvcrt.locking).
Owner B: the compiled Setup, which uses LockFileEx on byte 0.

Each test observes a real process exit code or a real exception; no log text is
used as evidence.
"""

from __future__ import annotations

import subprocess

import pytest

import harness
from clipper import update_activate

pytestmark = [pytest.mark.installer]


def test_python_owner_blocks_setup_before_any_write(make_case, record):
    case = make_case()
    install_before, root_before = case.snapshot()

    with update_activate.transaction_lock(case.root, allow_setup_marker=True):
        proc = case.run()

    record.update(
        observed_exit=proc.returncode,
        payload=case.payload_exists(),
        install_unchanged=case.snapshot()[0] == install_before,
        root_unchanged=case.snapshot()[1] == root_before,
    )
    assert proc.returncode == 6, proc.stderr
    assert case.snapshot() == (install_before, root_before)
    assert not case.payload_exists()


def test_setup_owner_blocks_python_in_both_modes(make_case, record):
    case = make_case(
        variant="hold",
        hold_ms=60000,
        claim=False,
        marker=False,
        seed_lock=None,
    )
    proc = case.start()
    try:
        harness.wait_for(case.root / "qa-hold.flag")
        lock_file = case.root / "transaction.lock"
        assert lock_file.stat().st_size == 1, "Setup must grow the byte before locking"

        with pytest.raises(update_activate.TransactionBusy):
            with update_activate.transaction_lock(case.root):
                raise AssertionError("normal owner must be refused while Setup holds the byte")

        with pytest.raises(update_activate.TransactionBusy):
            with update_activate.transaction_lock(case.root, allow_setup_marker=True):
                raise AssertionError("the marker bypass must not bypass the byte lock")
    finally:
        harness.kill(proc)

    # The OS released the byte when the process died; no TTL or PID heuristic.
    with update_activate.transaction_lock(case.root):
        pass
    record.update(
        setup_killed=True,
        lock_reacquired=True,
        setup_exit=proc.returncode,
    )


def test_python_created_lock_is_accepted_by_setup(make_case, record):
    case = make_case(variant="hold", hold_ms=250, claim=False, marker=False, seed_lock=None)

    with update_activate.transaction_lock(case.root):
        pass
    lock_file = case.root / "transaction.lock"
    assert lock_file.stat().st_size == 1

    proc = case.run()
    record.update(observed_exit=proc.returncode, lock_bytes=lock_file.stat().st_size)
    assert proc.returncode == 0, proc.stderr
    assert (case.root / "qa-hold.flag").is_file()


def test_setup_accepts_a_zero_byte_lock_file(make_case, record):
    case = make_case(variant="hold", hold_ms=250, claim=False, marker=False, seed_lock=b"")

    proc = case.run()
    lock_file = case.root / "transaction.lock"
    record.update(observed_exit=proc.returncode, lock_bytes=lock_file.stat().st_size)
    assert proc.returncode == 0, proc.stderr
    assert lock_file.stat().st_size == 1

    # A Python owner must then be able to take the same grown byte.
    with update_activate.transaction_lock(case.root):
        pass


def test_python_release_then_setup_installs(make_case, record):
    case = make_case()

    with update_activate.transaction_lock(case.root, allow_setup_marker=True):
        pass

    proc = case.run()
    record.update(observed_exit=proc.returncode, payload=case.payload_exists())
    assert proc.returncode == 0, proc.stderr
    assert case.payload_bytes() == harness.PAYLOAD


def test_powershell_file_stream_lock_blocks_python(make_case, record):
    """The helper's own FileStream.Lock must exclude msvcrt.locking."""

    case = make_case(claim=False, marker=False)
    command, _ = case.helper_argv(extra=["-HoldAfterMarkerMs", "60000"])
    proc = subprocess.Popen(
        command,
        cwd=str(case.tmp),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        harness.wait_for(case.root / "helper-hold.flag")
        assert case.marker_path().is_file()
        with pytest.raises(update_activate.TransactionBusy):
            with update_activate.transaction_lock(case.root):
                raise AssertionError("a FileStream byte lock must block msvcrt.locking")
    finally:
        harness.kill(proc)

    record.update(helper_killed=True, marker_persisted=case.marker_path().is_file())
    assert case.marker_path().is_file()
    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(case.root):
            pass
