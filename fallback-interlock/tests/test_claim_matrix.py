"""Claim matrix: honoured once, refused on every mismatch, always pre-write.

Every refusal asserts the full prior state byte-for-byte (install tree, state
root including the lock file, registry value) and the absence of the synthetic
payload and of any quarantine folder.
"""

from __future__ import annotations

import pytest

import harness

pytestmark = [pytest.mark.installer]


def _assert_refused(case, record, *, expected=7):
    install_before, root_before = case.snapshot()
    registry_before = harness.registry_version()

    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])

    record.update(
        observed_exit=proc.returncode,
        expected_exit=expected,
        install_unchanged=case.snapshot()[0] == install_before,
        root_unchanged=case.snapshot()[1] == root_before,
        payload=case.payload_exists(),
        registry_before=registry_before,
        registry_after=harness.registry_version(),
    )
    assert proc.returncode == expected, (
        f"expected exit {expected}, observed {proc.returncode}; stderr={proc.stderr!r}"
    )
    assert case.snapshot() == (install_before, root_before)
    assert not case.payload_exists(), "refusal must be pre-write"
    assert not case.quarantine()
    assert harness.registry_version() == registry_before
    if case.marker_data is None:
        assert not case.marker_path().exists()
    else:
        assert case.marker_path().read_bytes() == case.marker_data
    if case.claim_data is None:
        assert not case.claim_path().exists()
    else:
        assert case.claim_path().read_bytes() == case.claim_data


def test_claim_is_honoured_and_records_are_quarantined(make_case, record):
    case = make_case()
    marker_before = case.marker_path().read_bytes()
    claim_before = case.claim_path().read_bytes()

    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])

    record.update(
        observed_exit=proc.returncode,
        payload=case.payload_exists(),
        registry=harness.registry_version(),
        quarantine=[item.name for item in case.quarantine()],
        assertions="exit0+payload+quarantine+registry",
    )
    assert proc.returncode == 0, proc.stderr
    assert case.payload_bytes() == harness.PAYLOAD
    assert (case.install / "BUILD_INFO.txt").read_bytes().splitlines()[0] == (
        f"Clipper {harness.TARGET_VERSION}".encode()
    )
    assert harness.registry_version() == harness.TARGET_VERSION
    assert not case.marker_path().exists()
    assert not case.claim_path().exists()

    quarantined = case.quarantine()
    names = [item.name for item in quarantined]
    claim_files = [item for item in quarantined if item.name.startswith("setup-claim.")]
    marker_files = [item for item in quarantined if item.name.startswith("setup-interlock.")]
    assert len(claim_files) == 1, names
    assert len(marker_files) == 1, names
    assert claim_files[0].read_bytes() == claim_before, "records are moved, never rewritten"
    assert marker_files[0].read_bytes() == marker_before


def test_wrong_claim_token_refused(make_case, record):
    case = make_case(claim_id=harness.OTHER_CLAIM_ID)
    _assert_refused(case, record)


def test_wrong_target_version_refused(make_case, record):
    case = make_case(claim_target="0.9.98")
    _assert_refused(case, record)


def test_wrong_install_root_refused(make_case, record):
    case = make_case(claimed_install_root=r"C:\qa-wrong-install")
    _assert_refused(case, record)


def test_wrong_transaction_root_refused(make_case, record):
    case = make_case(claimed_transaction_root=r"C:\qa-wrong-state")
    _assert_refused(case, record)


def test_missing_marker_refused(make_case, record):
    case = make_case(marker=False)
    _assert_refused(case, record)


def test_missing_claim_refused(make_case, record):
    case = make_case(claim=False)
    install_before, root_before = case.snapshot()
    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])
    record.update(observed_exit=proc.returncode)
    assert proc.returncode == 7, proc.stderr
    assert case.snapshot() == (install_before, root_before)
    assert not case.payload_exists()


def test_claim_directory_refused(make_case, record):
    case = make_case(claim=False)
    (case.root / "setup-claim.txt").mkdir()
    install_before, root_before = case.snapshot()
    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])
    record.update(observed_exit=proc.returncode)
    assert proc.returncode == 7, proc.stderr
    assert case.snapshot() == (install_before, root_before)
    assert not case.payload_exists()


def test_utf8_bom_claim_refused(make_case, record):
    # A UTF-8 BOM is not the UTF-16LE "c\0" prefix, so the reader stays in ANSI
    # mode and the magic line no longer matches. It must refuse, never guess.
    case = make_case()
    data = case.claim_path().read_bytes()
    harness.write_file(case.claim_path(), b"\xef\xbb\xbf" + data)
    case.claim_data = case.claim_path().read_bytes()
    _assert_refused(case, record)


def test_utf16le_bom_claim_refused(make_case, record):
    # The preferred form is UTF-16LE *without* a BOM. FF FE is not 63 00, so it
    # is treated as ANSI and the magic line fails; a BOM is never stripped.
    case = make_case()
    data = case.claim_path().read_bytes()
    harness.write_file(case.claim_path(), b"\xff\xfe" + data)
    case.claim_data = case.claim_path().read_bytes()
    _assert_refused(case, record)


def test_legacy_ascii_claim_is_honoured(make_case, record):
    case = make_case(claim_encoding="ascii")
    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])
    record.update(observed_exit=proc.returncode, encoding="ascii")
    assert proc.returncode == 0, proc.stderr
    assert case.payload_bytes() == harness.PAYLOAD


def test_unicode_install_root_claim_is_honoured(make_case, record):
    # Authentic role for the wide reader: an installed folder under a Unicode
    # profile path. The state root stays ASCII only so the fixture's
    # compile-time TRANSACTION_ROOT is deterministic.
    case = make_case(install_name="Clipper-日本語")
    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])
    record.update(
        observed_exit=proc.returncode,
        install_root=str(case.install),
        claim_encoding="utf-16-le",
    )
    assert proc.returncode == 0, proc.stderr
    assert case.payload_bytes() == harness.PAYLOAD
    claim = next(
        item
        for item in case.quarantine()
        if item.name.startswith("setup-claim.")
    ).read_bytes()
    text = claim.decode("utf-16-le")
    assert not claim.startswith(b"\xff\xfe")
    assert text.split("\r\n")[6] == str(case.install)


def test_claim_short_id_refused(make_case, record):
    case = make_case(claim_id=harness.CLAIM_ID[:31])
    _assert_refused(case, record)


def test_claim_missing_last_line_refused(make_case, record):
    case = make_case()
    lines = case.claim_path().read_bytes().decode("utf-16-le").split("\r\n")[:-1]
    data = ("\r\n".join(lines[:-1]) + "\r\n").encode("utf-16-le")
    harness.write_file(case.claim_path(), data)
    case.claim_data = data
    _assert_refused(case, record)


def test_claim_without_prior_install_refused(make_case, record):
    case = make_case(prior=False)
    _assert_refused(case, record)


def test_malformed_claim_switch_refused(make_case, record):
    case = make_case()
    install_before, root_before = case.snapshot()
    proc = case.run(args=["/CLIPPERCLAIM"])
    record.update(observed_exit=proc.returncode)
    assert proc.returncode == 7, proc.stderr
    assert case.snapshot() == (install_before, root_before)
    assert not case.payload_exists()


def test_claim_mode_without_state_root_refused(make_case, record):
    case = make_case(create_root=False, marker=False, claim=False, seed_lock=None)
    proc = case.run(args=[f"/CLIPPERCLAIM={harness.CLAIM_ID}"])
    record.update(observed_exit=proc.returncode, root_exists=case.root.exists())
    assert proc.returncode == 6, proc.stderr
    assert not case.root.exists(), "a missing claim root must not be created"
    assert not case.payload_exists()


def test_unc_transaction_root_refused(make_case, record):
    case = make_case(
        create_root=False,
        marker=False,
        claim=False,
        seed_lock=None,
        transaction_root=r"\\localhost\qa-no-share",
        registry_value=None,
    )
    proc = case.run(args=[f"/CLIPPERCLAIM={harness.CLAIM_ID}"])
    record.update(observed_exit=proc.returncode)
    assert proc.returncode == 6, proc.stderr
    assert not case.payload_exists()


def test_trailing_separator_is_normalised(make_case, record):
    case = make_case(transaction_root_trailing=True)
    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])
    record.update(observed_exit=proc.returncode)
    assert proc.returncode == 0, proc.stderr
    assert case.payload_exists()
    assert not case.marker_path().exists()


def test_claim_mode_never_repairs_a_late_journal(make_case, record):
    case = make_case(journal=True)
    marker_before = case.marker_path().read_bytes()
    claim_before = case.claim_path().read_bytes()
    journal_before = case.journal_path.read_bytes()

    proc = case.run(args=[f"/CLIPPERCLAIM={case.claim_id}"])

    record.update(
        observed_exit=proc.returncode,
        payload=case.payload_exists(),
        marker_kept=case.marker_path().is_file(),
        claim_kept=case.claim_path().is_file(),
        journal_kept=case.journal_path.is_file(),
        quarantine=bool(case.quarantine()),
    )
    assert proc.returncode == 8, proc.stderr
    assert case.payload_exists(), "exit 8 is a late outcome after the payload ran"
    assert case.marker_path().read_bytes() == marker_before
    assert case.claim_path().read_bytes() == claim_before
    assert case.journal_path.read_bytes() == journal_before
    assert not case.quarantine()
