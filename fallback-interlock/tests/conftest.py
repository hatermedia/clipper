"""Fixtures and safety gates for the fallback-interlock lane.

Safety: tests that execute the compiled Setup are opt-in through
``CLIPPER_INTERLOCK_QA_ALLOW=1``. The hosted workflow sets it. Without it a
developer host runs only the static/journal lanes, so an installer is never
launched by accident on a user machine.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
FALLBACK_ROOT = HERE.parent
sys.path.insert(0, str(FALLBACK_ROOT / "scripts"))
sys.path.insert(0, str(HERE))

import build_fixture  # noqa: E402
import harness  # noqa: E402

ALLOW_ENV = "CLIPPER_INTERLOCK_QA_ALLOW"
_RESULTS: list[dict] = []


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "installer: executes the compiled synthetic Setup (opt-in, Windows only)",
    )
    config.addinivalue_line(
        "markers",
        "product_helper: executes the generated src/clipper/update.py helper",
    )


def pytest_sessionstart(session):
    """Fail before collection if the opt-in lane has no usable 5.1 launcher.

    This is a hard gate, not a skip: a missing/broken Get-FileHash must never
    look like a product failure or be papered over by another hash API.
    """

    if os.name != "nt" or os.environ.get(ALLOW_ENV) != "1":
        return
    try:
        runtime = harness.powershell_preflight()
    except harness.PowerShellPreflightError as exc:
        pytest.exit(
            "Windows PowerShell 5.1 launcher preflight failed before the "
            f"installer lane: {exc}",
            returncode=4,
        )
    evidence = os.environ.get("CLIPPER_QA_EVIDENCE")
    if evidence:
        folder = Path(evidence)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "powershell-launcher.json").write_text(
            json.dumps(runtime.as_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )


def pytest_collection_modifyitems(config, items):
    if os.name != "nt":
        skip = pytest.mark.skip(reason="fallback-interlock lane is Windows-only")
        for item in items:
            item.add_marker(skip)
        return
    if os.environ.get(ALLOW_ENV) == "1":
        return
    skip = pytest.mark.skip(
        reason=f"installer execution is opt-in; set {ALLOW_ENV}=1 "
        "(the hosted fallback-interlock workflow sets it)"
    )
    for item in items:
        if "installer" in item.keywords:
            item.add_marker(skip)


def pytest_runtest_logreport(report):
    if report.when == "call":
        _RESULTS.append(
            {
                "nodeid": report.nodeid,
                "outcome": report.outcome,
                "duration_seconds": round(report.duration, 3),
                "wasxfail": getattr(report, "wasxfail", None),
            }
        )


def pytest_sessionfinish(session, exitstatus):
    evidence = os.environ.get("CLIPPER_QA_EVIDENCE")
    if not evidence:
        return
    folder = Path(evidence)
    folder.mkdir(parents=True, exist_ok=True)
    summary = {
        "schema": 1,
        "lane": "fallback-interlock",
        "note": (
            "fixture lane: synthetic payload compiled from the candidate's gated "
            "interlock functions; product-helper lane: generated update.py helper; "
            "neither is a signed release build"
        ),
        "exitstatus": int(exitstatus),
        "runner_environment": os.environ.get("RUNNER_ENVIRONMENT", ""),
        "runner_os": os.environ.get("RUNNER_OS", ""),
        "candidate_sha": os.environ.get("CANDIDATE_SHA", ""),
        "qa_commit": os.environ.get("QA_HEAD", ""),
        "python": sys.version.split()[0],
        "results": _RESULTS,
        "passed": sum(1 for item in _RESULTS if item["outcome"] == "passed"),
        "failed": sum(1 for item in _RESULTS if item["outcome"] == "failed"),
        "skipped": sum(1 for item in _RESULTS if item["outcome"] == "skipped"),
    }
    by_lane: dict[str, dict[str, int]] = {}
    for item in _RESULTS:
        lane = "product-helper" if "test_product_helper" in item["nodeid"] else "fixture-interlock"
        counts = by_lane.setdefault(lane, {"passed": 0, "failed": 0, "skipped": 0})
        counts[item["outcome"]] = counts.get(item["outcome"], 0) + 1
    summary["by_lane"] = by_lane
    (folder / "session.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8"
    )
    lane_tag = re.sub(r"[^A-Za-z0-9_-]+", "-", os.environ.get("CLIPPER_QA_LANE", ""))
    if lane_tag:
        (folder / f"session-{lane_tag}.json").write_text(
            json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8"
        )


@pytest.fixture(scope="session")
def env() -> harness.Env:
    try:
        return harness.Env.discover()
    except RuntimeError as exc:
        if os.environ.get("CLIPPER_SOURCE_ROOT"):
            pytest.fail(str(exc))
        pytest.skip(str(exc))


@pytest.fixture
def record(env, request):
    module = request.node.module.__name__ if request.node.module else ""
    lane = "product-helper" if "product_helper" in module else "fixture-interlock"
    data = {
        "schema": 1,
        "nodeid": request.node.nodeid,
        "lane": lane,
        "product_evidence": True,
        "release_build": False,
    }
    yield data
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", request.node.nodeid).strip("-")[-120:]
    (env.evidence / f"{slug}.json").write_text(
        json.dumps(data, indent=2, sort_keys=True), encoding="utf-8"
    )


@pytest.fixture
def make_case(env, tmp_path):
    def _make(
        *,
        prior=True,
        complete_install=True,
        create_root=True,
        marker=True,
        claim=True,
        claim_encoding="utf-16-le",
        journal=False,
        variant="claim",
        hold_ms=0,
        version=harness.TARGET_VERSION,
        skip_registry_version=False,
        clipper_claim_id=harness.CLAIM_ID,
        claim_id=harness.CLAIM_ID,
        claim_target=None,
        claimed_install_root=None,
        claimed_transaction_root=None,
        transaction_root=None,
        transaction_root_trailing=False,
        install_name="install",
        root_name="state",
        registry_value="0.0.0-qa-sentinel",
        seed_lock=b"\xA5",
    ) -> harness.Case:
        case_dir = Path(tempfile.mkdtemp(prefix="case-", dir=str(tmp_path)))
        root = case_dir / root_name
        install = case_dir / install_name
        envelope = case_dir / "envelope.json"
        harness.write_file(envelope, b'{"qa":"envelope"}\n')

        root_define = str(transaction_root or root)
        if transaction_root_trailing:
            root_define = root_define.rstrip("\\") + "\\"
        if create_root:
            root.mkdir(parents=True, exist_ok=True)
        if prior:
            harness.seed_install(install, complete=complete_install)
        elif prior is not None:
            install.mkdir(parents=True, exist_ok=True)

        built = env.build(
            transaction_root=root_define,
            version=version,
            variant=variant,
            hold_ms=hold_ms,
            skip_registry_version=skip_registry_version,
        )

        if create_root and seed_lock is not None:
            harness.write_file(root / "transaction.lock", seed_lock)
        marker_data = harness.write_marker(root, target=version) if (create_root and marker) else None
        claim_data = None
        if create_root and claim:
            claim_data = harness.claim_bytes(
                claim_id=claim_id,
                target=claim_target or version,
                installer_sha=harness.sha256_file(built.exe),
                envelope_sha=harness.sha256_file(envelope),
                install_root=harness.normalise(claimed_install_root or install),
                transaction_root=harness.normalise(claimed_transaction_root or root_define),
                encoding=claim_encoding,
            )
            harness.write_file(root / "setup-claim.txt", claim_data)
        journal_path = (
            harness.write_journal(root, install, "prepared")
            if (create_root and journal)
            else None
        )

        if registry_value is not None:
            harness.seed_registry(registry_value, str(install))
        else:
            harness.clear_registry()

        return harness.Case(
            env=env,
            tmp=case_dir,
            root=root,
            install=install,
            exe=built.exe,
            envelope=envelope,
            claim_id=clipper_claim_id,
            claim_data=claim_data,
            marker_data=marker_data,
            journal_path=journal_path,
            registry_before=harness.registry_version(),
            provenance=built.provenance,
        )

    return _make
