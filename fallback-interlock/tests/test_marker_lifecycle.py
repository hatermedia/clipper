"""Marker persistence and the helper exit map.

The helper here is ``scripts/helper_spec.ps1``: a QA implementation of the
target wire contract. It is explicitly not the shipped helper (which does not
write a claim yet, holds the lock across Start-Process and clears the marker on
timeout). The lane proves the contract Setup must honour and records the helper
decision as evidence for the pending product change.
"""

from __future__ import annotations

import subprocess

import pytest

import harness
from clipper import update_activate

pytestmark = [pytest.mark.installer]


def test_helper_honours_claim_and_setup_quarantines(make_case, record):
    case = make_case(claim=False, marker=False)

    proc, result = case.helper()

    record.update(
        helper_exit=proc.returncode,
        setup_exit=result.get("setup_exit"),
        decision=result.get("decision"),
        lock_released_before_start=result.get("lock_released_before_start"),
        payload=case.payload_exists(),
        quarantine=[item.name for item in case.quarantine()],
    )
    assert proc.returncode == 0, proc.stderr
    assert result.get("setup_exit") == 0
    assert result.get("decision") == "quarantined-by-setup"
    assert result.get("lock_released_before_start") is True
    assert case.payload_bytes() == harness.PAYLOAD
    assert not case.marker_path().exists()
    assert not case.claim_path().exists()
    names = [item.name for item in case.quarantine()]
    assert any(name.startswith("setup-claim.") for name in names), names
    assert any(name.startswith("setup-interlock.") for name in names), names


def test_helper_clears_records_on_pre_write_refusal(make_case, record):
    case = make_case(claim=False, marker=False)
    install_before, _ = case.snapshot()

    proc, result = case.helper(extra=["-ClaimIdOverride", harness.OTHER_CLAIM_ID])

    record.update(
        setup_exit=result.get("setup_exit"),
        decision=result.get("decision"),
        payload=case.payload_exists(),
        install_unchanged=case.snapshot()[0] == install_before,
    )
    assert result.get("setup_exit") == 7
    assert result.get("decision") == "cleared"
    assert not case.marker_path().exists()
    assert not case.claim_path().exists()
    assert case.snapshot()[0] == install_before
    assert not case.payload_exists()


def test_helper_keeps_records_on_late_exit_8(make_case, record):
    case = make_case(
        claim=False,
        marker=False,
        skip_registry_version=True,
        registry_value=harness.BASE_VERSION,
    )

    proc, result = case.helper()

    record.update(
        setup_exit=result.get("setup_exit"),
        decision=result.get("decision"),
        marker_kept=case.marker_path().is_file(),
        claim_kept=case.claim_path().is_file(),
        payload=case.payload_exists(),
    )
    assert result.get("setup_exit") == 8, proc.stderr
    assert result.get("decision") == "kept"
    assert case.marker_path().is_file()
    assert case.claim_path().is_file()
    assert case.payload_exists()


def test_helper_keeps_records_on_timeout(make_case, record):
    case = make_case(variant="hang", claim=False, marker=False)

    proc, result = case.helper(extra=["-TimeoutSeconds", "2"])

    record.update(
        setup_exit=result.get("setup_exit"),
        decision=result.get("decision"),
        marker_kept=case.marker_path().is_file(),
        claim_kept=case.claim_path().is_file(),
    )
    assert result.get("setup_exit") == 124, proc.stderr
    assert result.get("decision") == "kept"
    assert case.marker_path().is_file()
    assert case.claim_path().is_file()

    # The killed Setup dropped its own lock; the marker is what keeps the app
    # paused, not a wedged byte.
    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(case.root):
            pass


def test_helper_killed_after_marker_persists(make_case, record):
    case = make_case(claim=False, marker=False)
    command, result_path = case.helper_argv(extra=["-HoldAfterMarkerMs", "60000"])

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
        assert case.claim_path().is_file()
    finally:
        harness.kill(proc)

    record.update(
        helper_killed=True,
        marker_persisted=case.marker_path().is_file(),
        claim_persisted=case.claim_path().is_file(),
        payload=case.payload_exists(),
        result_file=result_path.name,
    )
    assert case.marker_path().is_file()
    assert case.claim_path().is_file()
    assert not case.payload_exists()

    # The OS released the byte lock on process death; presence of the marker is
    # what blocks the next owner.
    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(case.root):
            pass
    assert update_activate.recover_interrupted_activation(case.root) == "unresolved"


def test_setup_killed_with_marker_present_persists(make_case, record):
    case = make_case(variant="hold", hold_ms=60000, claim=True, marker=True)
    proc = case.start()
    try:
        harness.wait_for(case.root / "qa-hold.flag")
        assert case.marker_path().is_file()
    finally:
        harness.kill(proc)

    record.update(
        setup_killed=True,
        marker_persisted=case.marker_path().is_file(),
        lock_released=True,
    )
    assert case.marker_path().is_file()

    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(case.root):
            pass
