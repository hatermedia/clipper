"""Manual (non-claim) Setup behaviour: repair only under the lock and only after
a verified complete install; a foreign folder is refused pre-write.
"""

from __future__ import annotations

import pytest

import harness
from clipper import update_activate

pytestmark = [pytest.mark.installer]


def test_manual_repair_quarantines_after_verified_install(make_case, record):
    case = make_case(marker=True, claim=True, journal=True)
    marker_before = case.marker_path().read_bytes()
    claim_before = case.claim_path().read_bytes()
    journal_before = case.journal_path.read_bytes()

    proc = case.run()  # no /CLIPPERCLAIM: manual route

    quarantined = case.quarantine()
    names = [item.name for item in quarantined]
    record.update(
        observed_exit=proc.returncode,
        quarantine=names,
        marker_gone=not case.marker_path().exists(),
        payload=case.payload_exists(),
    )
    assert proc.returncode == 0, proc.stderr
    assert case.payload_bytes() == harness.PAYLOAD
    assert not case.marker_path().exists()
    assert not case.claim_path().exists()
    assert not case.journal_path.exists()

    by_prefix = {
        "activation": [item for item in quarantined if item.name.startswith("activation.")],
        "claim": [item for item in quarantined if item.name.startswith("setup-claim.")],
        "marker": [item for item in quarantined if item.name.startswith("setup-interlock.")],
    }
    for label, items in by_prefix.items():
        assert len(items) == 1, (label, names)
    assert by_prefix["activation"][0].read_bytes() == journal_before
    assert by_prefix["claim"][0].read_bytes() == claim_before
    assert by_prefix["marker"][0].read_bytes() == marker_before


def test_manual_repair_refused_when_install_not_verified(make_case, record):
    case = make_case(
        marker=True,
        claim=True,
        journal=True,
        skip_registry_version=True,
        registry_value=harness.BASE_VERSION,
    )
    marker_before = case.marker_path().read_bytes()
    claim_before = case.claim_path().read_bytes()
    journal_before = case.journal_path.read_bytes()

    proc = case.run()

    record.update(
        observed_exit=proc.returncode,
        payload=case.payload_exists(),
        marker_kept=case.marker_path().is_file(),
        quarantine=bool(case.quarantine()),
    )
    assert proc.returncode == 8, proc.stderr
    assert case.payload_exists(), "exit 8 is late: the payload already ran"
    assert not case.quarantine(), "nothing may be cleared without verification"
    assert case.marker_path().read_bytes() == marker_before
    assert case.claim_path().read_bytes() == claim_before
    assert case.journal_path.read_bytes() == journal_before


def test_manual_repair_requires_the_lock(make_case, record):
    case = make_case(marker=True, claim=True, journal=True)
    marker_before = case.marker_path().read_bytes()
    claim_before = case.claim_path().read_bytes()
    journal_before = case.journal_path.read_bytes()

    with update_activate.transaction_lock(case.root, allow_setup_marker=True):
        proc = case.run()

    record.update(observed_exit=proc.returncode)
    assert proc.returncode == 6, proc.stderr
    assert not case.payload_exists()
    assert case.marker_path().read_bytes() == marker_before
    assert case.claim_path().read_bytes() == claim_before
    assert case.journal_path.read_bytes() == journal_before
    assert not case.quarantine()


def test_foreign_non_empty_target_refused_pre_write(make_case, record):
    case = make_case(prior=False, marker=False, claim=False)
    harness.write_file(case.install / "foreign.txt", b"someone else's data\r\n")
    install_before, root_before = case.snapshot()

    proc = case.run()

    record.update(observed_exit=proc.returncode, untouched=case.snapshot() == (install_before, root_before))
    assert proc.returncode == 3, proc.stderr
    assert case.snapshot() == (install_before, root_before)
    assert not case.payload_exists()
    assert (case.install / "foreign.txt").read_bytes() == b"someone else's data\r\n"
