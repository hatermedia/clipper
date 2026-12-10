"""Exercise the generated ``src/clipper/update.py`` helper, not the spec copy.

The helper *script* is produced by the production ``_helper_script`` generator
and written by the production ``_write_helper_script``; the interlock facts go
through the production ``_validated_interlock`` validator. The generated script
is then run with Windows PowerShell against the compiled Setup fixture.

Deliberately **not** simulated: ``launch_installer``'s signed-release gate
(``ReleaseInfo`` / ``_verified_digest`` / Ed25519 envelope verification). Calling
the generator directly avoids fabricating local signed metadata; that gate
remains a separate evidence gap. Nothing here claims a signed release.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

import harness
from clipper import update

pytestmark = [pytest.mark.installer, pytest.mark.product_helper]

TARGET_MANIFEST = "3" * 64


def _run_generated_helper(
    case: harness.Case,
    record: dict,
    *,
    claim_target: str | None = None,
    journal_sha256: str = "",
    evidence_tag: str = "",
) -> tuple[subprocess.CompletedProcess, dict]:
    # The interlock validator requires the signed-envelope path inside the
    # transaction root, so use a QA envelope there (hash-checked, never claimed
    # as signed output).
    envelope = case.root / "envelope.json"
    harness.write_file(envelope, b'{"qa":"envelope"}\n')
    installer_dir = case.tmp / "installer-cache"
    installer_dir.mkdir(parents=True, exist_ok=True)
    installer = installer_dir / f"ClipperSetup-{harness.TARGET_VERSION}.exe"
    shutil.copy2(case.exe, installer)
    exe = case.install / "Clipper.exe"
    assert exe.is_file(), "the prior install must carry Clipper.exe"

    raw = {
        "transaction_root": str(case.root),
        "install_root": str(case.install),
        "lock_path": str(case.root / "transaction.lock"),
        "journal_path": str(case.root / "activation.json"),
        "envelope_path": str(envelope),
        "envelope_sha256": harness.sha256_file(envelope),
        "base_version": harness.BASE_VERSION,
        "target_version": claim_target or harness.TARGET_VERSION,
        "installer_sha256": harness.sha256_file(installer),
        "marker_path": str(case.root / "setup-interlock.json"),
        "claim_path": str(case.root / "setup-claim.txt"),
        "target_manifest_sha256": TARGET_MANIFEST,
        "setup_interlock_protocol": "1",
        "journal_sha256": journal_sha256,
    }
    values = update._validated_interlock(raw, exe)

    log = case.tmp / "update.log"
    harness.write_file(log, b"")
    status = case.tmp / "helper-status.json"
    lines = update._helper_script(
        installer,
        exe,
        log,
        relaunch=False,
        wait_pid=None,
        status_path=status,
        status_key="qa-product-helper",
        keep_installer=False,
        attempt=1,
        expected_sha256=harness.sha256_file(installer),
        progress=False,
        split_launcher_exit=True,
        interlock=values,
    )
    helper_dir = case.tmp / "helper"
    helper_dir.mkdir(parents=True, exist_ok=True)
    helper = helper_dir / "install.ps1"
    update._write_helper_script(helper, lines)

    digest = harness.sha256_file(helper)[:16]
    helper_sha = harness.sha256_file(helper)
    tag = f"{evidence_tag}-" if evidence_tag else ""
    shutil.copy2(helper, case.env.evidence / f"product-helper-{tag}{digest}.ps1")

    # Launch through the harness launcher: an absolute Windows PowerShell 5.1
    # path plus a controlled PSModulePath. Running a bare ``powershell.exe``
    # here would inherit pwsh's module path through the Python grandchild and
    # silently hide Get-FileHash, which the generated helper uses for identity.
    proc = harness.run_powershell_script(
        helper,
        cwd=Path(tempfile.gettempdir()),
        timeout=300,
    )
    outcome = json.loads(status.read_text("utf-8")) if status.is_file() else {}
    if status.is_file():
        shutil.copy2(
            status, case.env.evidence / f"product-helper-{tag}{digest}-status.json"
        )
    if log.is_file():
        shutil.copy2(log, case.env.evidence / f"product-helper-{tag}{digest}.log")

    # Read-only diagnosis: if the helper reports a surviving record, record the
    # exact paths and quarantine contents instead of guessing which one remains.
    state = {
        "marker_exists": case.marker_path().is_file(),
        "claim_exists": case.claim_path().is_file(),
        "quarantine": sorted(item.name for item in case.quarantine()),
        "payload_exists": case.payload_exists(),
        "registry_version": harness.registry_version(),
    }
    harness.write_file(
        case.env.evidence / f"product-helper-{tag}{digest}-state.json",
        json.dumps(state, indent=2, sort_keys=True).encode("utf-8"),
    )
    record["case_state"] = state

    record.update(
        helper_exit=proc.returncode,
        helper_outcome=outcome.get("outcome"),
        helper_detail=outcome.get("detail"),
        helper_script=f"product-helper-{tag}{digest}.ps1",
        helper_script_sha256=helper_sha,
    )
    return proc, outcome


def _quarantined(case: harness.Case, prefix: str) -> Path:
    matches = [item for item in case.quarantine() if item.name.startswith(prefix)]
    assert len(matches) == 1, [item.name for item in case.quarantine()]
    return matches[0]


def test_generated_helper_writes_utf16_claim_and_installs(make_case, record):
    case = make_case(claim=False, marker=False)

    proc, outcome = _run_generated_helper(case, record)

    assert proc.returncode == 0, (proc.stderr, outcome)
    assert outcome.get("outcome") == "installed", outcome
    assert case.payload_bytes() == harness.PAYLOAD
    assert harness.registry_version() == harness.TARGET_VERSION
    assert not case.marker_path().exists()
    assert not case.claim_path().exists()

    claim_file = _quarantined(case, "setup-claim.")
    raw = claim_file.read_bytes()
    assert not raw.startswith(b"\xff\xfe"), "the helper must not write a BOM"
    text = raw.decode("utf-16-le")
    lines = text.split("\r\n")
    assert lines[0] == "clipper-setup-claim/1"
    assert len(lines[1]) == 32
    assert lines[3] == harness.TARGET_VERSION
    assert lines[6] == str(case.install)

    marker_file = _quarantined(case, "setup-interlock.")
    marker = json.loads(marker_file.read_text("utf-8"))
    assert marker["claim_id"] == lines[1]
    assert marker["setup_interlock_protocol"] == 1


@pytest.mark.parametrize("attempt", (1, 2, 3))
def test_generated_helper_repeated_fast_success_quarantines_records(
    make_case, record, attempt
):
    # A very fast successful Setup quarantines both records itself. The helper
    # used to rewrite the marker PID after the handoff and could recreate it in
    # that window (run 48628373834: 2/3 runs returned exit 96). Repeat the exact
    # happy path so the post-handoff invariant is exercised, not sampled once.
    case = make_case(claim=False, marker=False)

    proc, outcome = _run_generated_helper(
        case, record, evidence_tag=f"repeat-{attempt}"
    )

    assert proc.returncode == 0, (proc.stderr, outcome)
    assert outcome.get("outcome") == "installed", outcome
    assert case.payload_bytes() == harness.PAYLOAD
    assert harness.registry_version() == harness.TARGET_VERSION
    assert not case.marker_path().exists(), "a successful Setup removed the marker"
    assert not case.claim_path().exists(), "a successful Setup removed the claim"
    assert len(case.quarantine()) >= 2, [item.name for item in case.quarantine()]
    marker = json.loads(_quarantined(case, "setup-interlock.").read_text("utf-8"))
    # Setup is the sole writer after the handoff; the helper may not add a PID.
    assert "setup_pid" not in marker
    assert marker["phase"] == "starting"


def test_generated_helper_clears_own_records_on_exit7(make_case, record):
    case = make_case(claim=False, marker=False)
    install_before, _ = case.snapshot()

    proc, outcome = _run_generated_helper(case, record, claim_target="0.9.98")

    assert proc.returncode == 91, (proc.stderr, outcome)
    assert outcome.get("outcome") == "installer-failed", outcome
    assert "7" in str(outcome.get("detail"))
    assert not case.payload_exists()
    assert case.snapshot()[0] == install_before
    assert not case.marker_path().exists(), "a proven pre-write refusal may clear own records"
    assert not case.claim_path().exists()


def test_generated_helper_keeps_records_on_late_exit8(make_case, record):
    case = make_case(
        claim=False,
        marker=False,
        skip_registry_version=True,
        registry_value=harness.BASE_VERSION,
    )

    proc, outcome = _run_generated_helper(case, record)

    assert proc.returncode == 91, (proc.stderr, outcome)
    assert outcome.get("outcome") == "installer-failed", outcome
    assert "8" in str(outcome.get("detail"))
    assert case.payload_exists(), "exit 8 is late: the payload already ran"
    assert case.marker_path().is_file()
    assert case.claim_path().is_file()


def test_generated_helper_refuses_an_existing_marker(make_case, record):
    case = make_case(marker=True, claim=False)
    marker_before = case.marker_path().read_bytes()

    proc, outcome = _run_generated_helper(case, record)

    assert proc.returncode == 95, (proc.stderr, outcome)
    assert outcome.get("outcome") == "interlock-failed", outcome
    assert case.marker_path().read_bytes() == marker_before
    assert not case.claim_path().exists()
    assert not case.payload_exists()


def test_generated_helper_archives_terminal_rolled_back_journal(make_case, record):
    case = make_case(claim=False, marker=False)
    journal = harness.write_journal(
        case.root,
        case.install,
        "rolled_back",
        target_manifest_sha256=TARGET_MANIFEST,
    )
    journal_before = journal.read_bytes()
    journal_sha = harness.sha256_file(journal)

    proc, outcome = _run_generated_helper(case, record, journal_sha256=journal_sha)

    assert proc.returncode == 0, (proc.stderr, outcome)
    assert outcome.get("outcome") == "installed", outcome
    assert not journal.exists()
    archived = _quarantined(case, "activation.")
    assert archived.read_bytes() == journal_before
    assert case.payload_bytes() == harness.PAYLOAD
