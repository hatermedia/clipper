"""Legacy 0.9.11 manual route compatibility.

The shipped 0.9.11 helper never writes a claim, never writes the marker and
never holds the transaction lock. A manual Setup must therefore:

* install normally with no claim, no marker and no journal;
* never write a marker or claim itself (it is a consumer of the handshake);
* not create the state root on a first install;
* still refuse to run while another owner holds the byte lock.
"""

from __future__ import annotations

import pytest

import harness
from clipper import update_activate

pytestmark = [pytest.mark.installer]


def test_first_install_does_not_create_the_state_root(make_case, record):
    case = make_case(
        prior=None,
        create_root=False,
        marker=False,
        claim=False,
        seed_lock=None,
        registry_value=None,
    )

    proc = case.run()

    record.update(
        observed_exit=proc.returncode,
        payload=case.payload_exists(),
        state_root_created=case.root.exists(),
        marker_written=case.marker_path().exists(),
        claim_written=case.claim_path().exists(),
    )
    assert proc.returncode == 0, proc.stderr
    assert case.payload_bytes() == harness.PAYLOAD
    assert not case.root.exists(), "a first install has nothing to serialise with"
    assert not case.marker_path().exists()
    assert not case.claim_path().exists()
    assert not case.quarantine()


def test_legacy_upgrade_keeps_user_files_and_writes_no_records(make_case, record):
    case = make_case(marker=False, claim=False)
    notes_before = (case.install / "qa-user-notes.txt").read_bytes()

    proc = case.run()

    record.update(
        observed_exit=proc.returncode,
        user_file=case.install.joinpath("qa-user-notes.txt").is_file(),
        records=[item.name for item in case.root.iterdir()],
    )
    assert proc.returncode == 0, proc.stderr
    assert case.payload_bytes() == harness.PAYLOAD
    assert (case.install / "qa-user-notes.txt").read_bytes() == notes_before
    assert harness.registry_version() == harness.TARGET_VERSION
    assert not case.marker_path().exists()
    assert not case.claim_path().exists()
    assert not (case.root / "activation.json").exists()
    assert not case.quarantine()


def test_manual_run_is_refused_while_the_byte_is_held(make_case, record):
    case = make_case(marker=False, claim=False)
    install_before, _ = case.snapshot()

    with update_activate.transaction_lock(case.root):
        proc = case.run()

    record.update(observed_exit=proc.returncode)
    assert proc.returncode == 6, proc.stderr
    assert case.snapshot()[0] == install_before
    assert not case.payload_exists()
