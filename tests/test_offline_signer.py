"""Synthetic, offline contracts for the Clipper offline signing request verifier.

Everything here is built in memory: tiny zips, fake GitHub records, dummy
digests. No test contacts GitHub, reads a real key, imports artifact content,
runs the bridge, builds, signs, or installs anything. The only process use is a
throwaway `git init/commit` repository for the handoff separation check.
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIGNER_DIR = ROOT / ".github" / "release" / "offline-signer"
if str(SIGNER_DIR) not in sys.path:
    sys.path.insert(0, str(SIGNER_DIR))

import handoff  # noqa: E402
import sign_approved  # noqa: E402
import signer_contract as contract  # noqa: E402

COMMIT = "1" * 40
VERSION = "1.2.3"
KEY = "2" * 64
UNSIGNED_DIGEST = "3" * 64
WORKFLOW = ".github/workflows/release-future.yml"
ATTESTATION = contract.ATTESTATION_BUNDLE_NAME
ENVIRONMENT = contract.SIGN_REQUEST_ENVIRONMENT
MAINTAINER = "release-maintainer"
DISPATCH_NONCE = "0123456789abcdef0123456789abcdef"
RUN_ID = 9001
RUN_ATTEMPT = 1
WORKFLOW_BYTES = b"name: offline sign request\non:\n  workflow_dispatch:\n"
BUNDLE_BYTES = b'{"mediaType":"application/vnd.dev.sigstore.bundle+json;version=0.3"}\n'
DEFAULT_SUMS = (
    f"{'a' * 64}  ClipperSetup-{VERSION}.exe\n"
    f"{'b' * 64}  ClipperManifest-{VERSION}.json\n"
    f"{'c' * 64}  clipper-{VERSION}-windows-x64-native.zip\n"
).encode("ascii")


def make_request_bytes(*, commit: str = COMMIT, sums: bytes = DEFAULT_SUMS, public_key: str = KEY, overrides: dict | None = None) -> bytes:
    request = {
        "schema": 1,
        "kind": contract.REQUEST_KIND,
        "repository": contract.REPOSITORY,
        "source_commit": commit,
        "workflow_path": WORKFLOW,
        "run_id": RUN_ID,
        "run_attempt": RUN_ATTEMPT,
        "version": VERSION,
        "mode": "full-only",
        "release_tag": f"v{VERSION}",
        "public_key": public_key,
        "plan_sha256": "4" * 64,
        "build_report_sha256": "5" * 64,
        "unsigned_artifact_id": 4242,
        "unsigned_artifact_digest": UNSIGNED_DIGEST,
        "checksums_name": contract.checksums_name(VERSION),
        "checksums_size": len(sums),
        "checksums_sha256": contract.sha256_hex(sums),
    }
    if overrides:
        request.update(overrides)
    return (json.dumps(request, indent=2) + "\n").encode("utf-8")


def make_zip(request: bytes, sums: bytes, bundle: bytes = BUNDLE_BYTES) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("request.json", request)
        archive.writestr(contract.checksums_name(VERSION), sums)
        archive.writestr(ATTESTATION, bundle)
    return buffer.getvalue()


@dataclass
class Fixture:
    approval: dict
    request: bytes
    sums: bytes
    bundle: bytes
    zip_bytes: bytes
    artifact: dict
    obs: dict
    attestation: dict


def build_fixture(*, commit: str = COMMIT, public_key: str = KEY) -> Fixture:
    request = make_request_bytes(commit=commit, public_key=public_key)
    sums = DEFAULT_SUMS
    zip_bytes = make_zip(request, sums)
    inspected = contract.inspect_zip(zip_bytes)
    artifact = {
        "request_bytes": inspected["files"]["request.json"],
        "zip_bytes": zip_bytes,
        "zip_size": len(zip_bytes),
        "zip_sha256": contract.sha256_hex(zip_bytes),
        "zip_error": None,
        "entries": inspected["entries"],
        "files": inspected["files"],
    }
    approval = {
        "schema": 1,
        "kind": contract.APPROVAL_KIND,
        "decision": "approve",
        "repository": contract.REPOSITORY,
        "source_commit": commit,
        "workflow_path": WORKFLOW,
        "workflow_sha256": contract.sha256_hex(WORKFLOW_BYTES),
        "run_id": RUN_ID,
        "run_attempt": RUN_ATTEMPT,
        "version": VERSION,
        "mode": "full-only",
        "release_tag": f"v{VERSION}",
        "public_key": public_key,
        "environment_name": ENVIRONMENT,
        "maintainer_login": MAINTAINER,
        "dispatch_nonce": DISPATCH_NONCE,
        "request_id": contract.sha256_hex(request),
        "checksums_sha256": contract.sha256_hex(sums),
        "unsigned_artifact_id": 4242,
        "unsigned_artifact_digest": UNSIGNED_DIGEST,
        "approved_by": "synthetic-operator",
        "approved_at_utc": "2026-12-11T18:00:00Z",
    }
    obs = {
        "main": {"sha": commit},
        "main_contains": {"status": "identical", "merge_base_commit": {"sha": commit}},
        "workflow": {"path": WORKFLOW, "raw": WORKFLOW_BYTES},
        "init_py": f'__version__ = "{VERSION}"\n'.encode(),
        "pyproject": f'[project]\nversion = "{VERSION}"\n'.encode(),
        "update_py": (
            "UPDATE_PUBLIC_KEYS: tuple[str, ...] = (\n"
            f'    "{public_key}",\n'
            ")\n"
        ).encode(),
        "notes": {"exists": True},
        "run": {
            "id": RUN_ID,
            "run_attempt": RUN_ATTEMPT,
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "success",
            "head_branch": "main",
            "head_sha": commit,
            "path": WORKFLOW,
            "previous_attempt_url": None,
            "display_title": f"Clipper release request {DISPATCH_NONCE}",
            "actor": {"login": MAINTAINER},
            "triggering_actor": {"login": MAINTAINER},
            "repository": {"full_name": contract.REPOSITORY},
        },
        "jobs": [
            {
                "id": 7001,
                "name": "produce-request",
                "status": "completed",
                "conclusion": "success",
            }
        ],
        "environment": {
            "name": ENVIRONMENT,
            "can_admins_bypass": False,
            "protection_rules": [],
            "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
        },
        "branch_policies": [{"id": 1, "name": "main", "type": "branch"}],
        "deployments": [
            {
                "id": 90001,
                "environment": ENVIRONMENT,
                "ref": "main",
                "sha": commit,
                "task": "deploy",
            }
        ],
        "deployment_statuses": {
            "90001": [
                {
                    "state": "queued",
                    "environment": ENVIRONMENT,
                    "log_url": "",
                },
                {
                    "state": "in_progress",
                    "environment": ENVIRONMENT,
                    "log_url": f"https://github.com/{contract.REPOSITORY}/actions/runs/{RUN_ID}/job/7001",
                },
                {
                    "state": "success",
                    "environment": ENVIRONMENT,
                    "log_url": f"https://github.com/{contract.REPOSITORY}/actions/runs/{RUN_ID}/job/7001",
                    "target_url": f"https://github.com/{contract.REPOSITORY}/actions/runs/{RUN_ID}/job/7001",
                },
            ]
        },
        "latest_release": {"tag_name": "v1.2.2"},
        "tag_ref": None,
        "release_by_tag": None,
        "request_artifacts": [
            {
                "id": 555,
                "name": contract.artifact_name(RUN_ID, RUN_ATTEMPT),
                "size_in_bytes": len(zip_bytes),
                "digest": f"sha256:{contract.sha256_hex(zip_bytes)}",
                "expired": False,
                "workflow_run": {"id": RUN_ID, "head_sha": commit},
            }
        ],
        "unsigned_artifact": {
            "id": 4242,
            "name": f"clipper-unsigned-{VERSION}",
            "size_in_bytes": 1048576,
            "digest": f"sha256:{UNSIGNED_DIGEST}",
            "expired": False,
            "workflow_run": {"id": 8000, "head_sha": commit},
        },
    }
    attestation = {
        "ok": True,
        "subject_digest": contract.sha256_hex(request),
        "source_digest": commit,
        "signer_digest": commit,
        "signer_workflow": WORKFLOW,
        "source_ref": "refs/heads/main",
        "deployment_environment": ENVIRONMENT,
        "bundle_sha256": contract.sha256_hex(BUNDLE_BYTES),
    }
    return Fixture(approval, request, sums, BUNDLE_BYTES, zip_bytes, artifact, obs, attestation)


def run_decide(fixture: Fixture, *, pins: dict | None = None, approval: dict | None = None, artifact: dict | None = None, obs: dict | None = None, attestation: dict | None = None):
    approval = fixture.approval if approval is None else approval
    pins = approval if pins is None else pins
    artifact = fixture.artifact if artifact is None else artifact
    obs = fixture.obs if obs is None else obs
    attestation = fixture.attestation if attestation is None else attestation
    findings, report = contract.decide(
        approval=approval,
        pins=pins,
        artifact=artifact,
        obs=obs,
        attestation=attestation,
        approval_sha256=contract.sha256_hex(json.dumps(approval, sort_keys=True).encode()),
    )
    return findings, report


def codes(report: dict) -> set[str]:
    return {entry["code"] for entry in report["failures"]}


def test_valid_request_verifies_deterministically() -> None:
    fixture = build_fixture()
    findings, report = run_decide(fixture)

    assert findings.failures == []
    assert report["decision"] == "verified"
    assert report["request_id"] == contract.sha256_hex(fixture.request)
    assert report["checksums"] == {
        "name": contract.checksums_name(VERSION),
        "size": len(DEFAULT_SUMS),
        "sha256": contract.sha256_hex(DEFAULT_SUMS),
    }
    assert report["request_artifact"]["digest"] == contract.sha256_hex(fixture.zip_bytes)
    assert "request_schema" in report["checks_passed"]
    assert "checksums_shape" in report["checks_passed"]

    _, again = run_decide(build_fixture())
    assert contract.report_bytes(report) == contract.report_bytes(again)
    json.loads(contract.report_bytes(report).decode("utf-8"))


def test_request_id_hashes_raw_request_bytes() -> None:
    fixture = build_fixture()
    spaced = json.dumps(json.loads(fixture.request), indent=4).encode() + b"\n"
    artifact = dict(fixture.artifact, request_bytes=spaced)
    _, report = run_decide(fixture, artifact=artifact)
    assert report["request_id"] == contract.sha256_hex(spaced)
    assert report["request_id"] != contract.sha256_hex(fixture.request)


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda obj: obj.update({"extra": 1}), "request_extra_fields"),
        (lambda obj: obj.pop("mode"), "request_missing_fields"),
        (lambda obj: obj.update({"schema": 2}), "request_bad_schema"),
        (lambda obj: obj.update({"kind": "clipper-release-plan"}), "request_bad_kind"),
        (lambda obj: obj.update({"repository": "attacker/clipper"}), "request_bad_repository"),
        (lambda obj: obj.update({"source_commit": "ABC"}), "request_bad_source_commit"),
        (lambda obj: obj.update({"workflow_path": "../evil.yml"}), "request_bad_workflow_path"),
        (lambda obj: obj.update({"workflow_path": ".github/workflows/release.yml"}), "request_bad_workflow_path"),
        (lambda obj: obj.update({"run_id": "9001"}), "request_bad_run_id"),
        (lambda obj: obj.update({"run_attempt": 0}), "request_bad_run_attempt"),
        (lambda obj: obj.update({"version": "1.2"}), "request_bad_version"),
        (lambda obj: obj.update({"mode": "incremental"}), "request_bad_mode"),
        (lambda obj: obj.update({"release_tag": "v9.9.9"}), "request_bad_release_tag"),
        (lambda obj: obj.update({"public_key": "f" * 63}), "request_bad_public_key"),
        (lambda obj: obj.update({"plan_sha256": "../"}), "request_bad_plan_sha256"),
        (lambda obj: obj.update({"unsigned_artifact_id": True}), "request_bad_unsigned_artifact_id"),
        (lambda obj: obj.update({"unsigned_artifact_digest": "sha256:" + UNSIGNED_DIGEST}), "request_bad_unsigned_artifact_digest"),
        (lambda obj: obj.update({"checksums_name": "SHA256SUMS.txt"}), "request_bad_checksums_name"),
        (lambda obj: obj.update({"checksums_size": 0}), "request_bad_checksums_size"),
        (lambda obj: obj.update({"checksums_sha256": "5" * 65}), "request_bad_checksums_sha256"),
    ],
)
def test_request_schema_is_strict(mutate, expected: str) -> None:
    value = json.loads(make_request_bytes())
    mutate(value)
    raw = (json.dumps(value) + "\n").encode()
    with pytest.raises(contract.Refusal) as excinfo:
        contract.validate_request(raw)
    assert excinfo.value.code == expected


def test_request_parser_rejects_bom_duplicate_keys_and_trailing_garbage() -> None:
    value = json.loads(make_request_bytes())
    bom = b"\xef\xbb\xbf" + make_request_bytes()
    with pytest.raises(contract.Refusal) as excinfo:
        contract.validate_request(bom)
    assert excinfo.value.code == "request_bom"

    duplicated = b'{"schema": 1, "schema": 1}\n'
    with pytest.raises(contract.Refusal) as excinfo:
        contract.validate_request(duplicated)
    assert excinfo.value.code == "json_duplicate_key"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.validate_request(make_request_bytes().rstrip() + b" trailing")
    assert excinfo.value.code == "request_json"

    extra_after_object = make_request_bytes().rstrip() + b"\n{}\n"
    with pytest.raises(contract.Refusal) as excinfo:
        contract.validate_request(extra_after_object)
    assert excinfo.value.code == "request_json"


def test_request_must_match_pins_not_self_claims() -> None:
    fixture = build_fixture()
    forged_pins = dict(fixture.approval, run_id=RUN_ID + 1, source_commit="9" * 40)
    findings, report = run_decide(fixture, pins=forged_pins)
    found = codes(report)
    assert "request_run_mismatch" in found
    assert "request_source_commit_mismatch" in found
    assert findings.failures
    assert report["decision"] == "rejected"


def test_rerun_non_main_and_failed_run_are_refused() -> None:
    base = build_fixture()

    rerun = copy.deepcopy(base)
    rerun.obs["run"]["run_attempt"] = 2
    rerun.obs["run"]["previous_attempt_url"] = "https://example.invalid/attempt/1"
    _, report = run_decide(base, obs=rerun.obs)
    assert {"run_attempt_mismatch", "run_attempt_not_first", "run_rerun_detected"} <= codes(report)

    branch = copy.deepcopy(base)
    branch.obs["run"]["head_branch"] = "release/next"
    _, report = run_decide(base, obs=branch.obs)
    assert "run_head_branch_not_main" in codes(report)

    failed = copy.deepcopy(base)
    failed.obs["run"]["conclusion"] = "failure"
    failed.obs["jobs"][0]["conclusion"] = "failure"
    _, report = run_decide(base, obs=failed.obs)
    assert {"run_not_success", "job_failed"} <= codes(report)


def test_run_identity_requires_the_single_maintainer_dispatch_nonce() -> None:
    base = build_fixture()
    findings, report = run_decide(base)
    assert findings.failures == []
    assert report["maintainer_login"] == MAINTAINER
    assert report["dispatch_nonce"] == DISPATCH_NONCE

    for field, expected in (
        ("actor", "run_actor_mismatch"),
        ("triggering_actor", "run_triggering_actor_mismatch"),
    ):
        forged = copy.deepcopy(base)
        forged.obs["run"][field] = {"login": "someone-else"}
        _, report = run_decide(base, obs=forged.obs)
        assert expected in codes(report), field

        missing = copy.deepcopy(base)
        missing.obs["run"].pop(field)
        _, report = run_decide(base, obs=missing.obs)
        assert expected in codes(report), field

        not_a_dict = copy.deepcopy(base)
        not_a_dict.obs["run"][field] = "someone-else"
        _, report = run_decide(base, obs=not_a_dict.obs)
        assert expected in codes(report), field

    # GitHub logins are case-insensitive; the exact nonce and title bytes are not.
    folded_case = copy.deepcopy(base)
    folded_case.obs["run"]["actor"] = {"login": MAINTAINER.upper()}
    folded_case.obs["run"]["triggering_actor"] = {"login": MAINTAINER.upper()}
    findings, _ = run_decide(base, obs=folded_case.obs)
    assert findings.failures == []

    folded_pin = copy.deepcopy(base)
    folded_pin.approval["maintainer_login"] = MAINTAINER.upper()
    findings, _ = run_decide(base, approval=folded_pin.approval)
    assert findings.failures == []

    for title in (
        f"Clipper release {DISPATCH_NONCE}",
        f"Clipper release request  {DISPATCH_NONCE}",
        f"Clipper release request {DISPATCH_NONCE.upper()}",
        f"Clipper release request {DISPATCH_NONCE} extra",
        f"clipper release request {DISPATCH_NONCE}",
        None,
    ):
        forged = copy.deepcopy(base)
        forged.obs["run"]["display_title"] = title
        _, report = run_decide(base, obs=forged.obs)
        assert "run_display_title_mismatch" in codes(report), title

    # The approval must pin the exact nonce; a different nonce is a refusal even
    # when actor and triggering actor still match.
    wrong_nonce = copy.deepcopy(base)
    wrong_nonce.approval["dispatch_nonce"] = "f" * 32
    _, report = run_decide(base, approval=wrong_nonce.approval)
    assert "run_display_title_mismatch" in codes(report)


def test_source_must_be_independently_approved_main_commit() -> None:
    base = build_fixture()
    stale = copy.deepcopy(base)
    stale.obs["main"]["sha"] = "8" * 40
    _, report = run_decide(base, obs=stale.obs)
    assert "source_not_main_tip" in codes(report)

    wrong_version = copy.deepcopy(base)
    wrong_version.obs["init_py"] = b'__version__ = "9.9.9"\n'
    _, report = run_decide(base, obs=wrong_version.obs)
    assert "source_version_mismatch" in codes(report)

    broad_key = copy.deepcopy(base)
    broad_key.obs["update_py"] = (
        "UPDATE_PUBLIC_KEYS: tuple[str, ...] = (\n"
        f'    "{KEY}",\n    "{"f" * 64}",\n'
        ")\n"
    ).encode()
    _, report = run_decide(base, obs=broad_key.obs)
    assert "source_key_set_not_single" in codes(report)

    wrong_workflow = copy.deepcopy(base)
    wrong_workflow.obs["workflow"] = {"path": WORKFLOW, "raw": WORKFLOW_BYTES + b"# changed\n"}
    _, report = run_decide(base, obs=wrong_workflow.obs)
    assert "workflow_file_digest_mismatch" in codes(report)


def test_unsigned_artifact_mismatch_and_request_artifact_binding() -> None:
    base = build_fixture()

    mismatch = copy.deepcopy(base)
    mismatch.obs["unsigned_artifact"]["digest"] = "sha256:" + "7" * 64
    mismatch.obs["unsigned_artifact"]["id"] = 1
    mismatch.obs["unsigned_artifact"]["workflow_run"]["head_sha"] = "7" * 40
    _, report = run_decide(base, obs=mismatch.obs)
    assert {"unsigned_artifact_id_mismatch", "unsigned_artifact_digest_mismatch", "unsigned_artifact_head_mismatch"} <= codes(report)

    ambiguous = copy.deepcopy(base)
    ambiguous.obs["request_artifacts"].append(copy.deepcopy(base.obs["request_artifacts"][0]))
    _, report = run_decide(base, obs=ambiguous.obs)
    assert "request_artifact_ambiguous" in codes(report)

    wrong_digest = copy.deepcopy(base)
    wrong_digest.obs["request_artifacts"][0]["digest"] = "sha256:" + "6" * 64
    _, report = run_decide(base, obs=wrong_digest.obs)
    assert "request_artifact_digest_mismatch" in codes(report)

    expired = copy.deepcopy(base)
    expired.obs["request_artifacts"][0]["expired"] = True
    _, report = run_decide(base, obs=expired.obs)
    assert "request_artifact_expired" in codes(report)


def test_zip_rejects_duplicate_traversal_extra_and_directories() -> None:
    sums_name = contract.checksums_name(VERSION)

    traversal = io.BytesIO()
    with zipfile.ZipFile(traversal, "w") as archive:
        archive.writestr("request.json", b"{}")
        archive.writestr(sums_name, DEFAULT_SUMS)
        archive.writestr("../attestation.jsonl", BUNDLE_BYTES)
    with pytest.raises(contract.Refusal) as excinfo:
        contract.inspect_zip(traversal.getvalue())
    assert excinfo.value.code == "zip_path_traversal"

    duplicate = io.BytesIO()
    with zipfile.ZipFile(duplicate, "w") as archive:
        archive.writestr("request.json", b"{}")
        archive.writestr(sums_name, DEFAULT_SUMS)
        archive.writestr(ATTESTATION, BUNDLE_BYTES)
        archive.writestr(ATTESTATION.upper(), BUNDLE_BYTES)
    with pytest.raises(contract.Refusal) as excinfo:
        contract.inspect_zip(duplicate.getvalue())
    assert excinfo.value.code in {"zip_entry_count", "zip_duplicate_entry"}

    extra = io.BytesIO()
    with zipfile.ZipFile(extra, "w") as archive:
        archive.writestr("request.json", b"{}")
        archive.writestr(sums_name, DEFAULT_SUMS)
        archive.writestr(ATTESTATION, BUNDLE_BYTES)
        archive.writestr("payload.exe", b"MZ")
    with pytest.raises(contract.Refusal) as excinfo:
        contract.inspect_zip(extra.getvalue())
    assert excinfo.value.code == "zip_entry_count"

    with_dir = io.BytesIO()
    with zipfile.ZipFile(with_dir, "w") as archive:
        archive.writestr("request.json", b"{}")
        archive.writestr("sub/", b"")
        archive.writestr(ATTESTATION, BUNDLE_BYTES)
    with pytest.raises(contract.Refusal) as excinfo:
        contract.inspect_zip(with_dir.getvalue())
    assert excinfo.value.code in {"zip_entry_count", "zip_dir_entry"}

    with pytest.raises(contract.Refusal) as excinfo:
        contract.inspect_zip(b"not a zip")
    assert excinfo.value.code == "zip_unreadable"


def test_zip_contract_failures_reach_the_decision() -> None:
    base = build_fixture()
    broken = dict(base.artifact, zip_error="zip_path_traversal", entries=[], files={})
    _, report = run_decide(base, artifact=broken)
    assert "zip_path_traversal" in codes(report)

    missing_bundle = dict(
        base.artifact,
        entries=["request.json", contract.checksums_name(VERSION)],
        files={k: v for k, v in base.artifact["files"].items() if k != ATTESTATION},
    )
    _, report = run_decide(base, artifact=missing_bundle)
    assert {"zip_missing_bundle", "attestation_bundle_missing"} <= codes(report)

    renamed = io.BytesIO()
    with zipfile.ZipFile(renamed, "w") as archive:
        archive.writestr("request.json", base.request)
        archive.writestr(contract.checksums_name(VERSION), DEFAULT_SUMS)
        archive.writestr("bundle.jsonl", BUNDLE_BYTES)
    renamed_bytes = renamed.getvalue()
    inspected = contract.inspect_zip(renamed_bytes)
    artifact = dict(
        base.artifact,
        zip_bytes=renamed_bytes,
        zip_size=len(renamed_bytes),
        zip_sha256=contract.sha256_hex(renamed_bytes),
        entries=inspected["entries"],
        files=inspected["files"],
    )
    _, report = run_decide(base, artifact=artifact)
    assert "zip_bundle_name" in codes(report)


def test_checksum_bytes_must_be_exact() -> None:
    base = build_fixture()
    sums_name = contract.checksums_name(VERSION)

    tampered = dict(base.artifact)
    files = dict(base.artifact["files"])
    files[sums_name] = DEFAULT_SUMS.replace(b"a" * 64, b"d" * 64, 1) + b"\n"
    tampered["files"] = files
    _, report = run_decide(base, artifact=tampered)
    assert {"checksums_size_mismatch", "checksums_digest_mismatch"} <= codes(report)

    resized = dict(base.artifact)
    files = dict(base.artifact["files"])
    files[sums_name] = DEFAULT_SUMS + b"\n"
    resized["files"] = files
    _, report = run_decide(base, artifact=resized)
    assert "checksums_size_mismatch" in codes(report)


def test_checksum_shape_refusals() -> None:
    name = f"ClipperSetup-{VERSION}.exe"
    with pytest.raises(contract.Refusal) as excinfo:
        contract.parse_checksums(f"{'a' * 64}  {name}\n{'a' * 64}  {name}\n".encode(), VERSION)
    assert excinfo.value.code == "checksum_duplicate"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.parse_checksums(f"{'a' * 64}  ../{name}\n".encode(), VERSION)
    assert excinfo.value.code == "checksum_line_invalid"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.parse_checksums(b"5" * 64 + b" " + name.encode() + b"\n", VERSION)
    assert excinfo.value.code == "checksum_line_invalid"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.parse_checksums(f"{'a' * 64}  SHA256SUMS-{VERSION}.txt\n".encode(), VERSION)
    assert excinfo.value.code == "checksum_self_reference"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.parse_checksums(f"{'a' * 64}  other.exe\n".encode(), VERSION)
    assert excinfo.value.code == "checksum_missing_installer"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.parse_checksums(f"{'a' * 64}  .hidden.exe\n".encode(), VERSION)
    assert excinfo.value.code == "checksum_path_invalid"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.parse_checksums(f"{'a' * 64}  C:evil.exe\n".encode(), VERSION)
    assert excinfo.value.code == "checksum_path_invalid"

    parsed = contract.parse_checksums(DEFAULT_SUMS.replace(b"\n", b"\r\n"), VERSION)
    assert name in parsed


def test_release_state_must_be_new_and_absent() -> None:
    base = build_fixture()

    same = copy.deepcopy(base)
    same.obs["latest_release"] = {"tag_name": f"v{VERSION}"}
    _, report = run_decide(base, obs=same.obs)
    assert "version_not_newer" in codes(report)

    newer = copy.deepcopy(base)
    newer.obs["latest_release"] = {"tag_name": "v2.0.0"}
    _, report = run_decide(base, obs=newer.obs)
    assert "version_not_newer" in codes(report)

    unknown = copy.deepcopy(base)
    unknown.obs["latest_release"] = {}
    _, report = run_decide(base, obs=unknown.obs)
    assert "latest_release_unavailable" in codes(report)

    tag = copy.deepcopy(base)
    tag.obs["tag_ref"] = {"ref": f"refs/tags/v{VERSION}"}
    _, report = run_decide(base, obs=tag.obs)
    assert "tag_exists" in codes(report)

    release = copy.deepcopy(base)
    release.obs["release_by_tag"] = {"tag_name": f"v{VERSION}"}
    _, report = run_decide(base, obs=release.obs)
    assert "release_exists" in codes(report)


def test_request_must_match_local_approval_pins() -> None:
    base = build_fixture()

    for key, value, expected in (
        ("request_id", "9" * 64, "request_id_pin_mismatch"),
        ("checksums_sha256", "9" * 64, "request_checksums_mismatch"),
        ("unsigned_artifact_id", 1111, "request_unsigned_artifact_id_mismatch"),
        ("unsigned_artifact_digest", "9" * 64, "request_unsigned_artifact_digest_mismatch"),
        ("maintainer_login", "someone-else", "run_actor_mismatch"),
        ("dispatch_nonce", "f" * 32, "run_display_title_mismatch"),
    ):
        approval = copy.deepcopy(base.approval)
        approval[key] = value
        _, report = run_decide(base, approval=approval, pins=approval)
        assert expected in codes(report), key
        assert report["decision"] == "rejected"


def test_attestation_absence_and_every_binding_mismatch_refused() -> None:
    base = build_fixture()

    _, report = run_decide(base, attestation={})
    assert "attestation_missing" in codes(report)

    failed = dict(base.attestation, ok=False, error="no attestations found")
    _, report = run_decide(base, attestation=failed)
    assert "attestation_failed" in codes(report)

    # The producer attests request.json, never the artifact zip digest.
    zip_subject = dict(base.attestation, subject_digest=base.artifact["zip_sha256"])
    _, report = run_decide(base, attestation=zip_subject)
    assert "attestation_subject_mismatch" in codes(report)

    for field, value, expected in (
        ("subject_digest", "9" * 64, "attestation_subject_mismatch"),
        ("source_digest", "9" * 40, "attestation_source_mismatch"),
        ("signer_digest", "9" * 40, "attestation_signer_digest_mismatch"),
        ("signer_workflow", ".github/workflows/other.yml", "attestation_workflow_mismatch"),
        ("source_ref", "refs/heads/release", "attestation_ref_mismatch"),
        ("deployment_environment", "unprotected", "attestation_environment_mismatch"),
        ("bundle_sha256", "9" * 64, "attestation_bundle_digest_mismatch"),
    ):
        mutated = dict(base.attestation, **{field: value})
        _, report = run_decide(base, attestation=mutated)
        assert expected in codes(report), field

    no_bundle = dict(base.artifact)
    no_bundle["files"] = {k: v for k, v in base.artifact["files"].items() if not k.endswith(".jsonl")}
    _, report = run_decide(base, artifact=no_bundle)
    assert "attestation_bundle_missing" in codes(report)


def test_environment_proof_uses_real_deployment_and_protection() -> None:
    base = build_fixture()

    # The jobs API has no environment field; the proof must still pass.
    assert all("environment" not in job for job in base.obs["jobs"])
    findings, report = run_decide(base)
    assert findings.failures == []
    assert report["environment_proof"] == {
        "deployment_id": 90001,
        "deployment_state": "success",
        "job_id": 7001,
        "maintainer_login": MAINTAINER,
        "required_reviewers": False,
        "protection_rule_types": [],
        "branch_policy_rules": 0,
        "can_admins_bypass": False,
        "branch_policies": ["main"],
    }

    # A duplicated implicit branch_policy marker is refused.
    duplicate_branch_policy = copy.deepcopy(base)
    duplicate_branch_policy.obs["environment"]["protection_rules"] = [
        {"type": "branch_policy", "id": 1},
        {"type": "branch_policy", "id": 2},
    ]
    _, report = run_decide(base, obs=duplicate_branch_policy.obs)
    assert "environment_branch_policy_rule" in codes(report)

    # The marker is never trusted on its own: without the independently verified
    # custom main-only policy the request is refused.
    marker_without_policy = copy.deepcopy(base)
    marker_without_policy.obs["environment"]["protection_rules"] = [{"type": "branch_policy", "id": 1}]
    marker_without_policy.obs["environment"]["deployment_branch_policy"] = {
        "protected_branches": True,
        "custom_branch_policies": False,
    }
    _, report = run_decide(base, obs=marker_without_policy.obs)
    assert {"environment_branch_policy", "environment_branch_policy_unverified"} <= codes(report)

    marker_extra_branch = copy.deepcopy(base)
    marker_extra_branch.obs["environment"]["protection_rules"] = [{"type": "branch_policy", "id": 1}]
    marker_extra_branch.obs["branch_policies"].append({"id": 2, "name": "develop", "type": "branch"})
    _, report = run_decide(base, obs=marker_extra_branch.obs)
    assert {"environment_branch_policy", "environment_branch_policy_unverified"} <= codes(report)

    # Reviewers remain a hard refusal even alongside the implicit marker.
    reviewers_with_marker = copy.deepcopy(base)
    reviewers_with_marker.obs["environment"]["protection_rules"] = [
        {"type": "branch_policy", "id": 1},
        {"type": "required_reviewers", "reviewers": [{"type": "User", "reviewer": {"login": MAINTAINER}}]},
    ]
    _, report = run_decide(base, obs=reviewers_with_marker.obs)
    assert "environment_required_reviewers" in codes(report)
    assert "environment_unknown_protection_rule" not in codes(report)

    unknown_with_marker = copy.deepcopy(base)
    unknown_with_marker.obs["environment"]["protection_rules"] = [
        {"type": "branch_policy", "id": 1},
        {"type": "future_rule", "value": 1},
    ]
    _, report = run_decide(base, obs=unknown_with_marker.obs)
    assert "environment_unknown_protection_rule" in codes(report)

    no_deployment = copy.deepcopy(base)
    no_deployment.obs["deployments"] = []
    no_deployment.obs["deployment_statuses"] = {}
    _, report = run_decide(base, obs=no_deployment.obs)
    assert "environment_deployment_missing" in codes(report)

    wrong_sha = copy.deepcopy(base)
    wrong_sha.obs["deployments"][0]["sha"] = "8" * 40
    _, report = run_decide(base, obs=wrong_sha.obs)
    assert "environment_deployment_missing" in codes(report)

    # Live deployment shape: literal "main", with a fully qualified ref also
    # accepted for clients that send it. Tags and other branches are refused.
    qualified_ref = copy.deepcopy(base)
    qualified_ref.obs["deployments"][0]["ref"] = "refs/heads/main"
    findings, _ = run_decide(base, obs=qualified_ref.obs)
    assert findings.failures == []

    for ref in ("refs/tags/v1.2.3", "v1.2.3", "refs/heads/release/next", "release/next", "main "):
        wrong_ref = copy.deepcopy(base)
        wrong_ref.obs["deployments"][0]["ref"] = ref
        _, report = run_decide(base, obs=wrong_ref.obs)
        assert "environment_deployment_missing" in codes(report), ref

    wrong_environment = copy.deepcopy(base)
    wrong_environment.obs["deployments"][0]["environment"] = "unprotected"
    _, report = run_decide(base, obs=wrong_environment.obs)
    assert "environment_deployment_missing" in codes(report)

    run_only_url = copy.deepcopy(base)
    run_only_url.obs["deployment_statuses"]["90001"][2]["log_url"] = (
        f"https://github.com/{contract.REPOSITORY}/actions/runs/{RUN_ID}"
    )
    findings, report = run_decide(base, obs=run_only_url.obs)
    assert findings.failures == []
    assert report["environment_proof"]["job_id"] is None

    wrong_run = copy.deepcopy(base)
    wrong_run.obs["deployment_statuses"]["90001"][2]["log_url"] = (
        f"https://github.com/{contract.REPOSITORY}/actions/runs/{RUN_ID + 1}/job/7001"
    )
    _, report = run_decide(base, obs=wrong_run.obs)
    assert "environment_deployment_status_missing" in codes(report)

    forged_host = copy.deepcopy(base)
    forged_host.obs["deployment_statuses"]["90001"][2]["log_url"] = (
        f"https://github.example/{contract.REPOSITORY}/actions/runs/{RUN_ID}/job/7001"
    )
    _, report = run_decide(base, obs=forged_host.obs)
    assert "environment_deployment_status_missing" in codes(report)

    wrong_job = copy.deepcopy(base)
    wrong_job.obs["deployment_statuses"]["90001"][2]["log_url"] = (
        f"https://github.com/{contract.REPOSITORY}/actions/runs/{RUN_ID}/job/7999"
    )
    _, report = run_decide(base, obs=wrong_job.obs)
    assert "environment_deployment_status_missing" in codes(report)

    failed_job = copy.deepcopy(base)
    failed_job.obs["deployment_statuses"]["90001"][2]["state"] = "failure"
    _, report = run_decide(base, obs=failed_job.obs)
    assert "environment_deployment_status_missing" in codes(report)

    # Job mapped by the deployment status must itself be completed/successful.
    failed_target_job = copy.deepcopy(base)
    failed_target_job.obs["jobs"][0]["conclusion"] = "failure"
    _, report = run_decide(base, obs=failed_target_job.obs)
    assert {"job_failed", "environment_deployment_status_missing"} <= codes(report)

    # A zero wait timer is tolerated: it cannot gate the maintainer approval.
    zero_wait_timer = copy.deepcopy(base)
    zero_wait_timer.obs["environment"]["protection_rules"] = [{"type": "wait_timer", "wait_timer": 0}]
    findings, report = run_decide(base, obs=zero_wait_timer.obs)
    assert findings.failures == []
    assert report["environment_proof"]["protection_rule_types"] == ["wait_timer"]

    # Single-maintainer policy: a required_reviewers rule is refused outright.
    required_reviewers = copy.deepcopy(base)
    required_reviewers.obs["environment"]["protection_rules"] = [
        {
            "type": "required_reviewers",
            "prevent_self_review": True,
            "reviewers": [{"type": "User", "reviewer": {"login": MAINTAINER}}],
        }
    ]
    _, report = run_decide(base, obs=required_reviewers.obs)
    assert "environment_required_reviewers" in codes(report)
    assert report["environment_proof"]["required_reviewers"] is True
    assert report["environment_proof"]["protection_rule_types"] == ["required_reviewers"]

    # Unknown rule types and non-zero wait timers fail closed.
    for rule in (
        {"type": "required_deployments", "required_deployment_environments": ["prod"]},
        {"type": "future_rule", "value": 1},
    ):
        unknown_rule = copy.deepcopy(base)
        unknown_rule.obs["environment"]["protection_rules"] = [rule]
        _, report = run_decide(base, obs=unknown_rule.obs)
        assert "environment_unknown_protection_rule" in codes(report), rule

    blocking_wait_timer = copy.deepcopy(base)
    blocking_wait_timer.obs["environment"]["protection_rules"] = [{"type": "wait_timer", "wait_timer": 30}]
    _, report = run_decide(base, obs=blocking_wait_timer.obs)
    assert "environment_wait_timer" in codes(report)

    malformed_rule = copy.deepcopy(base)
    malformed_rule.obs["environment"]["protection_rules"] = ["not-a-rule", {"type": 7}]
    _, report = run_decide(base, obs=malformed_rule.obs)
    assert "environment_unknown_protection_rule" in codes(report)

    admin_bypass = copy.deepcopy(base)
    admin_bypass.obs["environment"]["can_admins_bypass"] = True
    _, report = run_decide(base, obs=admin_bypass.obs)
    assert "environment_admin_bypass" in codes(report)

    admin_bypass_unknown = copy.deepcopy(base)
    admin_bypass_unknown.obs["environment"].pop("can_admins_bypass")
    _, report = run_decide(base, obs=admin_bypass_unknown.obs)
    assert "environment_admin_bypass" in codes(report)

    protected_branches = copy.deepcopy(base)
    protected_branches.obs["environment"]["deployment_branch_policy"] = {
        "protected_branches": True,
        "custom_branch_policies": False,
    }
    _, report = run_decide(base, obs=protected_branches.obs)
    assert "environment_branch_policy" in codes(report)

    extra_branch = copy.deepcopy(base)
    extra_branch.obs["branch_policies"] = [
        {"id": 1, "name": "main", "type": "branch"},
        {"id": 2, "name": "develop", "type": "branch"},
    ]
    _, report = run_decide(base, obs=extra_branch.obs)
    assert "environment_branch_policy" in codes(report)

    tag_policy = copy.deepcopy(base)
    tag_policy.obs["branch_policies"] = [{"id": 1, "name": "main", "type": "tag"}]
    _, report = run_decide(base, obs=tag_policy.obs)
    assert "environment_branch_policy" in codes(report)

    environment_missing = copy.deepcopy(base)
    environment_missing.obs["environment"] = {}
    _, report = run_decide(base, obs=environment_missing.obs)
    assert {
        "environment_name_mismatch",
        "environment_admin_bypass",
        "environment_branch_policy",
    } <= codes(report)


def test_live_environment_shape_with_implicit_branch_policy_rule() -> None:
    """Fixture mirrors observed live GET /repos/.../environments/<name> shape."""
    base = build_fixture()
    live = copy.deepcopy(base)
    live.obs["environment"]["can_admins_bypass"] = False
    live.obs["environment"]["deployment_branch_policy"] = {
        "protected_branches": False,
        "custom_branch_policies": True,
    }
    live.obs["environment"]["protection_rules"] = [{"type": "branch_policy", "id": 46216377}]
    live.obs["branch_policies"] = [{"id": 99001, "name": "main", "type": "branch"}]

    findings, report = run_decide(base, obs=live.obs)
    assert findings.failures == []
    assert report["decision"] == "verified"
    assert report["environment_proof"] == {
        "deployment_id": 90001,
        "deployment_state": "success",
        "job_id": 7001,
        "maintainer_login": MAINTAINER,
        "required_reviewers": False,
        "protection_rule_types": ["branch_policy"],
        "branch_policy_rules": 1,
        "can_admins_bypass": False,
        "branch_policies": ["main"],
    }

    # The same live shape with a tolerated zero wait timer also verifies.
    live_with_wait = copy.deepcopy(live)
    live_with_wait.obs["environment"]["protection_rules"] = [
        {"type": "wait_timer", "wait_timer": 0},
        {"type": "branch_policy", "id": 46216377},
    ]
    findings, report = run_decide(base, obs=live_with_wait.obs)
    assert findings.failures == []
    assert report["environment_proof"]["protection_rule_types"] == ["branch_policy", "wait_timer"]


def _der_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _der_length(len(content)) + content


def _der_sequence(*items: bytes) -> bytes:
    return _tlv(0x30, b"".join(items))


def _der_set(*items: bytes) -> bytes:
    return _tlv(0x31, b"".join(items))


def _der_integer(value: int) -> bytes:
    raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    return _tlv(0x02, raw)


def _der_boolean(value: bool) -> bytes:
    return _tlv(0x01, b"\xff" if value else b"\x00")


def _der_utf8(value: str) -> bytes:
    return _tlv(0x0C, value.encode("utf-8"))


def _der_octet(value: bytes) -> bytes:
    return _tlv(0x04, value)


def _der_bitstring(value: bytes) -> bytes:
    return _tlv(0x03, b"\x00" + value)


def _der_oid(value: str) -> bytes:
    arcs = [int(part) for part in value.split(".")]
    encoded = bytes([arcs[0] * 40 + arcs[1]])
    for arc in arcs[2:]:
        chunk = [arc & 0x7F]
        arc >>= 7
        while arc:
            chunk.append(0x80 | (arc & 0x7F))
            arc >>= 7
        encoded += bytes(reversed(chunk))
    return _tlv(0x06, encoded)


def _synthetic_der_certificate(environment: str | None = ENVIRONMENT, *, duplicate: bool = False, bad_value: bool = False) -> bytes:
    def name(value: str) -> bytes:
        return _der_sequence(_der_set(_der_sequence(_der_oid("2.5.4.3"), _der_utf8(value))))

    extensions = [
        _der_sequence(_der_oid("2.5.29.19"), _der_boolean(True), _der_octet(_der_sequence(_der_boolean(True)))),
    ]
    if environment is not None:
        value = _der_sequence(_der_boolean(True)) if bad_value else _der_utf8(environment)
        extension = _der_sequence(_der_oid(contract.DEPLOYMENT_ENVIRONMENT_OID), _der_octet(value))
        extensions.append(extension)
        if duplicate:
            extensions.append(extension)
    tbs = _der_sequence(
        _tlv(0xA0, _der_integer(2)),
        _der_integer(0x1234),
        _der_sequence(_der_oid("1.2.840.113549.1.1.11"), b"\x05\x00"),
        name("synthetic-issuer"),
        _der_sequence(_tlv(0x17, b"260101000000Z"), _tlv(0x17, b"270101000000Z")),
        name("synthetic-subject"),
        _der_sequence(_der_sequence(_der_oid("1.2.840.113549.1.1.1"), b"\x05\x00"), _der_bitstring(b"\x11" * 32)),
        _tlv(0xA3, _der_sequence(*extensions)),
    )
    return _der_sequence(
        tbs,
        _der_sequence(_der_oid("1.2.840.113549.1.1.11"), b"\x05\x00"),
        _der_bitstring(b"\x22" * 64),
    )


def test_fulcio_der_deployment_environment_extraction() -> None:
    certificate = _synthetic_der_certificate()
    assert contract.extract_deployment_environment(certificate) == ENVIRONMENT

    with pytest.raises(contract.Refusal) as excinfo:
        contract.extract_deployment_environment(_synthetic_der_certificate(None))
    assert excinfo.value.code == "certificate_extension_missing"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.extract_deployment_environment(_synthetic_der_certificate(duplicate=True))
    assert excinfo.value.code == "certificate_extension_ambiguous"

    with pytest.raises(contract.Refusal) as excinfo:
        contract.extract_deployment_environment(_synthetic_der_certificate(bad_value=True))
    assert excinfo.value.code == "certificate_environment_invalid"

    valid = _synthetic_der_certificate()
    for malformed in (valid[:-1], valid + b"\x00", b"\x30\x80", b"\x30\x03\x02\x01"):
        with pytest.raises(contract.Refusal) as excinfo:
            contract.extract_deployment_environment(malformed)
        assert excinfo.value.code == "certificate_der_invalid"


def test_attestation_certificate_environment_schema(monkeypatch, tmp_path: Path) -> None:
    import base64
    import verify

    subject = tmp_path / "request.json"
    subject.write_bytes(b"{}")
    actual_subject_digest = contract.sha256_hex(subject.read_bytes())
    bundle = tmp_path / "request.attestation.jsonl"
    bundle.write_bytes(BUNDLE_BYTES)
    statement = {
        "subject": [{"digest": {"sha256": actual_subject_digest}}],
        "predicate": {
            "buildDefinition": {
                "resolvedDependencies": [
                    {"uri": f"git+https://github.com/{contract.REPOSITORY}@refs/heads/main", "digest": {"gitCommit": COMMIT}}
                ],
                "externalParameters": {"workflow": {"path": WORKFLOW, "ref": "refs/heads/main"}},
            }
        },
    }
    decoy_statement = {
        "subject": [{"digest": {"sha256": "0" * 64}}],
        "predicate": {"buildDefinition": {"externalParameters": {"workflow": {"path": ".github/workflows/other.yml"}}}},
    }
    raw_bytes = base64.b64encode(_synthetic_der_certificate()).decode("ascii")
    entry = {
        "attestation": {"bundle": {"verificationMaterial": {"certificate": {"rawBytes": raw_bytes}}}},
        "verificationResult": {"statement": statement},
    }
    decoy = {
        "attestation": {
            "bundle": {"verificationMaterial": {"certificate": {"rawBytes": base64.b64encode(_synthetic_der_certificate("decoy")).decode()}}}
        },
        "verificationResult": {"statement": decoy_statement},
    }
    captured: list[list[str]] = []

    def fake_run(argv):
        captured.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps([decoy, entry]).encode(), stderr=b"")

    monkeypatch.setattr(verify, "_run", fake_run)
    evidence = verify._attestation_evidence(subject, bundle, repo=contract.REPOSITORY, workflow_path=WORKFLOW, commit=COMMIT)
    assert evidence["ok"] is True
    assert evidence["deployment_environment"] == ENVIRONMENT
    assert evidence["subject_digest"] == actual_subject_digest
    assert evidence["signer_digest"] == COMMIT
    assert evidence["signer_workflow"] == WORKFLOW
    assert "--signer-digest" in captured[0]
    assert captured[0][captured[0].index("--signer-digest") + 1] == COMMIT
    assert captured[0][captured[0].index("--source-digest") + 1] == COMMIT

    # Summary-only DeploymentEnvironment is never trusted and never a fallback.
    summary_only = {
        "attestation": {"bundle": {"verificationMaterial": {}}},
        "verificationResult": {
            "signature": {"certificate": {"DeploymentEnvironment": ENVIRONMENT}},
            "statement": statement,
        },
    }
    monkeypatch.setattr(
        verify,
        "_run",
        lambda argv: subprocess.CompletedProcess(argv, 0, stdout=json.dumps([summary_only]).encode(), stderr=b""),
    )
    evidence = verify._attestation_evidence(subject, bundle, repo=contract.REPOSITORY, workflow_path=WORKFLOW, commit=COMMIT)
    assert evidence["ok"] is False

    # Exactly one cryptographically verified result may match the request digest.
    monkeypatch.setattr(
        verify,
        "_run",
        lambda argv: subprocess.CompletedProcess(argv, 0, stdout=json.dumps([entry, entry]).encode(), stderr=b""),
    )
    evidence = verify._attestation_evidence(subject, bundle, repo=contract.REPOSITORY, workflow_path=WORKFLOW, commit=COMMIT)
    assert evidence["ok"] is False

    # Invalid base64 and a valid certificate without the extension both fail closed.
    bad_entry = {
        "attestation": {"bundle": {"verificationMaterial": {"certificate": {"rawBytes": "not-base64"}}}},
        "verificationResult": {"statement": statement},
    }
    missing_extension = {
        "attestation": {
            "bundle": {
                "verificationMaterial": {"certificate": {"rawBytes": base64.b64encode(_synthetic_der_certificate(None)).decode()}}
            }
        },
        "verificationResult": {"statement": statement},
    }
    for bad in (bad_entry, missing_extension):
        monkeypatch.setattr(
            verify,
            "_run",
            lambda argv, bad=bad: subprocess.CompletedProcess(argv, 0, stdout=json.dumps([bad]).encode(), stderr=b""),
        )
        evidence = verify._attestation_evidence(subject, bundle, repo=contract.REPOSITORY, workflow_path=WORKFLOW, commit=COMMIT)
        assert evidence["ok"] is False


def test_approval_json_schema_replaces_reviewers_with_maintainer_and_nonce() -> None:
    assert contract.APPROVAL_KEYS == (
        "schema",
        "kind",
        "decision",
        "repository",
        "source_commit",
        "workflow_path",
        "workflow_sha256",
        "run_id",
        "run_attempt",
        "version",
        "mode",
        "release_tag",
        "public_key",
        "environment_name",
        "maintainer_login",
        "dispatch_nonce",
        "request_id",
        "checksums_sha256",
        "unsigned_artifact_id",
        "unsigned_artifact_digest",
        "approved_by",
        "approved_at_utc",
    )
    assert "reviewer_logins" not in contract.APPROVAL_KEYS
    assert contract.SIGN_REQUEST_ENVIRONMENT == "clipper-release-sign-request"
    assert contract.DISPATCH_TITLE_PREFIX == "Clipper release request "
    assert contract.NONCE_RE.pattern == r"^[0-9a-f]{32}$"


def test_approval_record_is_strict_and_hashed() -> None:
    fixture = build_fixture()
    raw = (json.dumps(fixture.approval) + "\n").encode()
    approval, digest = contract.load_approval(raw)
    assert approval["decision"] == "approve"
    assert digest == contract.sha256_hex(raw)

    for mutate, expected in (
        (lambda obj: obj.update({"decision": "deny"}), "approval_not_approved"),
        (lambda obj: obj.pop("environment_name"), "approval_missing_fields"),
        (lambda obj: obj.pop("request_id"), "approval_missing_fields"),
        (lambda obj: obj.update({"workflow_path": "offline.yml"}), "approval_bad_workflow_path"),
        (lambda obj: obj.update({"workflow_path": ".github/workflows/release.yml"}), "approval_bad_workflow_path"),
        (lambda obj: obj.update({"approved_at_utc": "yesterday"}), "approval_bad_approved_at"),
        (lambda obj: obj.update({"extra": True}), "approval_extra_fields"),
        (lambda obj: obj.update({"reviewer_logins": ["release-reviewer"]}), "approval_extra_fields"),
        (lambda obj: obj.pop("maintainer_login"), "approval_missing_fields"),
        (lambda obj: obj.update({"maintainer_login": ""}), "approval_bad_maintainer"),
        (lambda obj: obj.update({"maintainer_login": "bad reviewer"}), "approval_bad_maintainer"),
        (lambda obj: obj.update({"maintainer_login": "a" * 40}), "approval_bad_maintainer"),
        (lambda obj: obj.update({"dispatch_nonce": "not-a-nonce"}), "approval_bad_dispatch_nonce"),
        (lambda obj: obj.update({"dispatch_nonce": "A" * 32}), "approval_bad_dispatch_nonce"),
        (lambda obj: obj.update({"dispatch_nonce": "0" * 31}), "approval_bad_dispatch_nonce"),
        (lambda obj: obj.update({"environment_name": "clipper-offline-sign-approval"}), "approval_bad_environment"),
        (lambda obj: obj.update({"request_id": "x"}), "approval_bad_request_id"),
        (lambda obj: obj.update({"checksums_sha256": "x"}), "approval_bad_checksums_sha256"),
        (lambda obj: obj.update({"unsigned_artifact_id": 0}), "approval_bad_unsigned_artifact_id"),
        (lambda obj: obj.update({"unsigned_artifact_digest": "x"}), "approval_bad_unsigned_artifact_digest"),
    ):
        value = copy.deepcopy(fixture.approval)
        mutate(value)
        with pytest.raises(contract.Refusal) as excinfo:
            contract.validate_approval(value)
        assert excinfo.value.code == expected

    findings, report = run_decide(fixture)
    assert findings.failures == []


def test_schema_file_matches_contract_keys() -> None:
    schema = json.loads((SIGNER_DIR / "request.schema.json").read_text(encoding="utf-8"))
    assert schema["additionalProperties"] is False
    assert tuple(schema["required"]) == contract.REQUEST_KEYS
    assert tuple(schema["properties"]) == contract.REQUEST_KEYS
    assert schema["properties"]["schema"]["const"] == contract.SCHEMA
    assert schema["properties"]["kind"]["const"] == contract.REQUEST_KIND
    assert schema["properties"]["repository"]["const"] == contract.REPOSITORY
    assert contract.PRODUCER_WORKFLOW_PATH == ".github/workflows/release-future.yml"
    assert contract.PRODUCER_WORKFLOW_PATH == WORKFLOW


def test_cli_collects_read_only_and_writes_report(tmp_path: Path, monkeypatch, capsys) -> None:
    import verify

    fixture = build_fixture()
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    approval_path = tmp_path / "approval.json"
    approval_path.write_bytes(json.dumps(fixture.approval, indent=2).encode() + b"\n")
    out = tmp_path / "report.json"

    def fake_json(path: str, optional: bool = False):
        if path.endswith("/commits/main"):
            return fixture.obs["main"]
        if "/deployments/" in path and path.endswith("/statuses?per_page=100"):
            deployment_id = path.split("/deployments/")[1].split("/")[0]
            return fixture.obs["deployment_statuses"][deployment_id]
        if "/deployments?" in path:
            return fixture.obs["deployments"]
        if "/actions/runs/" in path and path.endswith("/jobs?per_page=100"):
            return {"total_count": 1, "jobs": fixture.obs["jobs"]}
        if "/actions/runs/" in path:
            return fixture.obs["run"]
        if "/environments/" in path and path.endswith("/deployment-branch-policies"):
            return {"total_count": len(fixture.obs["branch_policies"]), "branch_policies": fixture.obs["branch_policies"]}
        if "/environments/" in path:
            return fixture.obs["environment"]
        if path.endswith("/releases/latest"):
            return fixture.obs["latest_release"]
        if "/git/ref/tags/" in path:
            return None
        if "/releases/tags/" in path:
            return None
        if "/actions/artifacts?" in path:
            return {"total_count": 1, "artifacts": fixture.obs["request_artifacts"]}
        if "/actions/artifacts/4242" in path:
            return fixture.obs["unsigned_artifact"]
        raise AssertionError(f"unexpected gh path {path}")

    def fake_contents(repo: str, path: str, commit: str):
        mapping = {
            WORKFLOW: WORKFLOW_BYTES,
            "src/clipper/__init__.py": fixture.obs["init_py"],
            "pyproject.toml": fixture.obs["pyproject"],
            "src/clipper/update.py": fixture.obs["update_py"],
            f"docs/RELEASE_NOTES_v{VERSION}.md": b"notes\n",
        }
        return mapping.get(path)

    def fake_api(method: str, path: str, raw: bool = False, optional: bool = False):
        if "/deployments/" in path and path.endswith("/statuses?per_page=100"):
            deployment_id = path.split("/deployments/")[1].split("/")[0]
            return json.dumps(fixture.obs["deployment_statuses"][deployment_id]).encode()
        if "/deployments?" in path:
            return json.dumps(fixture.obs["deployments"]).encode()
        return fixture.zip_bytes

    monkeypatch.setattr(verify, "_api_json", fake_json)
    monkeypatch.setattr(verify, "_contents", fake_contents)
    monkeypatch.setattr(verify, "_api", fake_api)
    monkeypatch.setattr(verify, "_attestation_evidence", lambda *args, **kwargs: dict(fixture.attestation))

    argv = [
        "--approval", str(approval_path),
        "--repo-root", str(repo_root),
        "--out", str(out),
        "--source-commit", COMMIT,
        "--version", VERSION,
        "--run-id", str(RUN_ID),
        "--run-attempt", str(RUN_ATTEMPT),
        "--workflow-path", WORKFLOW,
        "--public-key", KEY,
        "--environment", ENVIRONMENT,
    ]
    assert verify.main(argv) == 0
    result = json.loads(capsys.readouterr().out.strip())
    assert result["ok"] is True and result["decision"] == "verified"
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["request_id"] == contract.sha256_hex(fixture.request)
    assert report["approval_sha256"] == contract.sha256_hex(approval_path.read_bytes())

    assert verify.main(argv) == 2
    assert "report_exists" in capsys.readouterr().out

    mismatch = list(argv)
    mismatch[mismatch.index("--public-key") + 1] = "9" * 64
    mismatch[mismatch.index("--out") + 1] = str(tmp_path / "second.json")
    assert verify.main(mismatch) == 3
    assert "does not match the local approval record" in capsys.readouterr().out


def test_request_and_archive_digests_are_distinct_and_independently_bound() -> None:
    base = build_fixture()
    request_digest = contract.sha256_hex(base.request)
    archive_digest = contract.sha256_hex(base.zip_bytes)

    assert request_digest != archive_digest
    assert contract.HEX64_RE.fullmatch(request_digest) and contract.HEX64_RE.fullmatch(archive_digest)

    _, report = run_decide(base)
    assert report["request_id"] == request_digest
    assert report["request_artifact"]["digest"] == archive_digest
    assert report["attestation"]["subject_digest"] == request_digest
    assert report["attestation"]["subject_digest"] != report["request_artifact"]["digest"]

    # Changing request bytes invalidates the attested subject (the request ID),
    # even though the archive upload digest is untouched.
    changed = json.loads(base.request)
    changed["mode"] = "compact"
    artifact = dict(base.artifact, request_bytes=(json.dumps(changed) + "\n").encode())
    _, report = run_decide(base, artifact=artifact)
    assert "attestation_subject_mismatch" in codes(report)

    # Changing the archive bytes/digest is refused by the artifact API binding,
    # while the attestation still matches the unchanged request.json bytes.
    archive = dict(base.artifact, zip_sha256="9" * 64, zip_size=len(base.zip_bytes) + 1)
    _, report = run_decide(base, artifact=archive)
    assert {"request_artifact_digest_mismatch", "request_artifact_size_mismatch"} <= codes(report)
    assert "attestation_subject_mismatch" not in codes(report)


def test_static_source_is_read_only_and_keyless() -> None:
    contract_src = (SIGNER_DIR / "signer_contract.py").read_text(encoding="utf-8")
    verify_src = (SIGNER_DIR / "verify.py").read_text(encoding="utf-8")
    handoff_src = (SIGNER_DIR / "handoff.py").read_text(encoding="utf-8")
    readme = (SIGNER_DIR / "README.md").read_text(encoding="utf-8")

    for forbidden in ("subprocess", "socket", "urllib", "tempfile", "os."):
        assert forbidden not in contract_src

    for method in ('"POST"', '"PUT"', '"PATCH"', '"DELETE"', "--input"):
        assert method not in verify_src
    assert '"--method", "GET"' in verify_src
    assert '"attestation",' in verify_src and '"verify",' in verify_src
    assert "--bundle" in verify_src and "--source-digest" in verify_src and "--source-ref" in verify_src
    assert "--deny-self-hosted-runners" in verify_src
    assert "--signer-digest" in verify_src
    assert "/deployments?" in verify_src and "/statuses?" in verify_src
    assert 'job.get("environment")' not in contract_src
    assert "environment_deployment_missing" in contract_src
    assert contract.DEPLOYMENT_REFS == ("main", "refs/heads/main")
    assert contract.SIGN_REQUEST_ENVIRONMENT == "clipper-release-sign-request"
    assert contract.TOLERATED_PROTECTION_RULE_TYPES == ("branch_policy", "wait_timer")
    assert "reviewer_logins" not in contract_src
    assert "maintainer_login" in contract_src and "dispatch_nonce" in contract_src
    assert "display_title" in contract_src and "triggering_actor" in contract_src
    assert "environment_required_reviewers" in contract_src
    assert "environment_unknown_protection_rule" in contract_src
    assert "environment_branch_policy_rule" in contract_src
    assert "environment_branch_policy_unverified" in contract_src
    assert "environment_reviewer_set_mismatch" not in contract_src
    assert 'findings.equal(attestation.get("source_ref"), "refs/heads/main"' in contract_src
    assert "verificationMaterial" in verify_src and "rawBytes" in verify_src
    assert "DeploymentEnvironment" not in verify_src
    assert "extract_deployment_environment" in verify_src
    assert contract.DEPLOYMENT_ENVIRONMENT_OID == "1.3.6.1.4.1.57264.1.23"
    assert "http.server" not in verify_src and "socket" not in verify_src
    assert "extractall" not in verify_src and "ZipFile" not in verify_src
    assert "zipfile" not in verify_src

    for source in (contract_src, verify_src, handoff_src):
        assert "CLIPPER_SIGNING_KEY" not in source
        assert "CryptUnprotect" not in source
        assert "http.server" not in source
        assert "socket." not in source

    assert "sys.executable" in handoff_src
    assert '"git"' in handoff_src
    assert "executed\": False" in handoff_src
    assert "bridge_bytes" in handoff_src
    assert not __import__("re").search(r"subprocess\.run\(\[[^\]]*bridge", handoff_src)

    assert "no inbound listener" in readme
    assert "never imports" in readme
    assert "read-only" in readme
    assert "gh attestation verify" in readme
    assert "create-exclusive" in readme
    assert "single-maintainer" in readme
    assert "maintainer_login" in readme and "dispatch_nonce" in readme
    assert "Clipper release request" in readme
    assert "no second reviewer" in readme


def _git_repo(tmp_path: Path) -> tuple[Path, str]:
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    repo = tmp_path / "repo"
    repo.parent.mkdir(parents=True, exist_ok=True)
    repo.mkdir()
    (repo / "README.md").write_text("synthetic\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "synthetic"],
        check=True,
    )
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    return repo, head


def _handoff_inputs(tmp_path: Path) -> dict:
    repo, head = _git_repo(tmp_path)
    fixture = build_fixture(commit=head)
    approval_path = tmp_path / "approval.json"
    approval_path.write_bytes(json.dumps(fixture.approval, indent=2).encode() + b"\n")
    approval_sha256 = contract.sha256_hex(approval_path.read_bytes())

    findings, report = contract.decide(
        approval=fixture.approval,
        pins=fixture.approval,
        artifact=fixture.artifact,
        obs=fixture.obs,
        attestation=fixture.attestation,
        approval_sha256=approval_sha256,
    )
    assert findings.failures == []
    report_path = tmp_path / "verification.json"
    report_path.write_bytes(contract.report_bytes(report))

    checksums_path = tmp_path / contract.checksums_name(VERSION)
    checksums_path.write_bytes(fixture.sums)
    bridge_path = tmp_path / "bridge.py"
    bridge_path.write_bytes(b"#!/usr/bin/env python3\n# reviewed memory-only bridge placeholder\n")

    return {
        "approval": approval_path,
        "verification": report_path,
        "verification_sha256": contract.sha256_hex(report_path.read_bytes()),
        "repo": repo,
        "checksums": checksums_path,
        "bridge": bridge_path,
        "bridge_sha256": contract.sha256_hex(bridge_path.read_bytes()),
        "journal": tmp_path / "journal",
        "outbox": tmp_path / "outbox",
    }


def _handoff_args(inputs: dict, **overrides) -> list[str]:
    args = [
        "--approval", str(inputs["approval"]),
        "--verification", str(inputs["verification"]),
        "--verification-sha256", inputs["verification_sha256"],
        "--repo-root", str(inputs["repo"]),
        "--checksums", str(inputs["checksums"]),
        "--bridge", str(inputs["bridge"]),
        "--bridge-sha256", inputs["bridge_sha256"],
        "--journal-dir", str(inputs["journal"]),
        "--outbox-dir", str(inputs["outbox"]),
    ]
    args.extend(f"--{key.replace('_', '-')}" for key in overrides.get("flags", []))
    return args


def test_handoff_is_one_shot_and_never_executes(tmp_path: Path, capsys) -> None:
    inputs = _handoff_inputs(tmp_path)
    assert handoff.main(_handoff_args(inputs, flags=["authorize-signing-handoff"])) == 0
    result = json.loads(capsys.readouterr().out.strip())
    assert result["ok"] is True
    assert result["executed"] is False

    request_id = result["request_id"]
    journal = inputs["journal"] / f"{request_id}.json"
    outbox = inputs["outbox"] / f"{VERSION}-{request_id}.json"
    assert journal.is_file() and outbox.is_file()

    record = json.loads(outbox.read_text(encoding="utf-8"))
    assert record["kind"] == "clipper-sign-request-handoff"
    assert record["status"] == "awaiting-operator-execution"
    assert "<operator-supplied-currentuser-dpapi-blob>" in record["invocation"]
    assert record["checksums_sha256"] == contract.sha256_hex(inputs["checksums"].read_bytes())
    assert record["bridge"]["sha256"] == inputs["bridge_sha256"]
    assert "secret" not in json.dumps(record).lower()

    assert handoff.main(_handoff_args(inputs, flags=["authorize-signing-handoff"])) == 2
    assert "already_consumed" in capsys.readouterr().out


def test_handoff_refuses_without_authorization(tmp_path: Path, capsys) -> None:
    inputs = _handoff_inputs(tmp_path)
    assert handoff.main(_handoff_args(inputs)) == 2
    assert "not_authorized" in capsys.readouterr().out
    assert not inputs["journal"].exists()


def test_handoff_refuses_bad_report_bridge_and_checksums(tmp_path: Path, capsys) -> None:
    inputs = _handoff_inputs(tmp_path)

    wrong_pin = _handoff_args(inputs, flags=["authorize-signing-handoff"])
    index = wrong_pin.index("--verification-sha256") + 1
    wrong_pin[index] = "0" * 64
    assert handoff.main(wrong_pin) == 2
    assert "verification_digest_mismatch" in capsys.readouterr().out

    bad_bridge = _handoff_args(inputs, flags=["authorize-signing-handoff"])
    bad_bridge[bad_bridge.index("--bridge-sha256") + 1] = "0" * 64
    assert handoff.main(bad_bridge) == 2
    assert "bridge_digest_mismatch" in capsys.readouterr().out

    inputs["checksums"].write_bytes(DEFAULT_SUMS + b"\n")
    bad_checksums = _handoff_args(inputs, flags=["authorize-signing-handoff"])
    assert handoff.main(bad_checksums) == 2
    assert "checksums_size_mismatch" in capsys.readouterr().out
    assert not (inputs["journal"]).exists()


def test_handoff_refuses_unverified_report_and_dirty_repo(tmp_path: Path, capsys) -> None:
    inputs = _handoff_inputs(tmp_path)
    report = json.loads(inputs["verification"].read_text(encoding="utf-8"))
    report["decision"] = "rejected"
    report["failures"] = [{"code": "run_not_success", "detail": ""}]
    inputs["verification"].write_bytes(contract.report_bytes(report))
    inputs["verification_sha256"] = contract.sha256_hex(inputs["verification"].read_bytes())
    assert handoff.main(_handoff_args(inputs, flags=["authorize-signing-handoff"])) == 2
    assert "verification_not_verified" in capsys.readouterr().out
    assert not inputs["journal"].exists()

    clean = _handoff_inputs(tmp_path / "second")
    (clean["repo"] / "untracked.txt").write_text("dirty\n", encoding="utf-8")
    assert handoff.main(_handoff_args(clean, flags=["authorize-signing-handoff"])) == 2
    assert "repo_not_clean" in capsys.readouterr().out
    assert not clean["journal"].exists()

# --- sign-approved runner (synthetic signer only) -------------------------

SYNTHETIC_SIGNATURE = "ab" * 64 + "\n"

_BRIDGE_TEMPLATE = '''import argparse, hashlib, json, os, sys
p = argparse.ArgumentParser()
p.add_argument("command")
p.add_argument("--blob")
p.add_argument("--sums")
p.add_argument("--expected-sums-sha256")
p.add_argument("--version")
p.add_argument("--repo-root")
p.add_argument("--expected-public-key")
p.add_argument("--final-frozen", action="store_true")
a = p.parse_args()
if a.command != "sign" or not a.final_frozen:
    print(json.dumps({"ok": False, "error_code": "precondition"}))
    sys.exit(2)
data = open(a.sums, "rb").read()
if hashlib.sha256(data).hexdigest() != a.expected_sums_sha256:
    print(json.dumps({"ok": False, "error_code": "sums_mismatch"}))
    sys.exit(2)
SIGNATURE = __SIGNATURE__
with open(a.sums + ".sig", "x", encoding="ascii", newline="") as handle:
    handle.write(SIGNATURE)
print(json.dumps({
    "ok": True,
    "version": a.version,
    "sums_name": os.path.basename(a.sums),
    "sums_sha256": hashlib.sha256(data).hexdigest(),
    "signature_name": os.path.basename(a.sums) + ".sig",
    "signature_bytes": len(SIGNATURE),
    "signature_sha256": hashlib.sha256(SIGNATURE.encode("ascii")).hexdigest(),
    "signature_hex_chars": len(SIGNATURE) - 1,
    "public_key": a.expected_public_key,
    "verified": True,
}))
'''

_VERIFIER_TEMPLATE = '''import os, sys
EXPECTED = __SIGNATURE__
EXIT_ON_BAD = __EXIT__
if len(sys.argv) < 3 or sys.argv[1] != "verify":
    print("signature INVALID")
    sys.exit(EXIT_ON_BAD)
sums = sys.argv[2]
try:
    text = open(sums + ".sig", "r", encoding="ascii").read()
    size = os.path.getsize(sums + ".sig")
except OSError:
    text = ""
    size = 0
ok = size == 129 and text == EXPECTED
print("signature OK" if ok else "signature INVALID")
sys.exit(0 if ok else EXIT_ON_BAD)
'''


def _script(template: str, *, signature: str = SYNTHETIC_SIGNATURE, exit_on_bad: int = 1) -> str:
    return template.replace("__SIGNATURE__", repr(signature)).replace("__EXIT__", str(exit_on_bad))


def _approval_bytes(fixture: Fixture) -> bytes:
    return (json.dumps(fixture.approval, indent=2) + "\n").encode("utf-8")


def _signer_env(
    tmp_path: Path,
    monkeypatch,
    *,
    bridge_script: str | None = None,
    verifier_script: str | None = None,
    verifier_exit: int = 1,
) -> dict:
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    secure = tmp_path / "secure"
    secure.mkdir()
    temp_root = tmp_path / "private-temp"
    temp_root.mkdir()
    journal = tmp_path / "journal"
    journal.mkdir()
    outbox = tmp_path / "outbox"
    outbox.mkdir()

    python_path = Path(sys.executable).resolve()
    python_sha = contract.sha256_hex(python_path.read_bytes())

    bridge = secure / "bridge.py"
    bridge.write_text(bridge_script or _script(_BRIDGE_TEMPLATE), encoding="utf-8")
    bridge_sha = contract.sha256_hex(bridge.read_bytes())

    dpapi_module = secure / "dpapi.py"
    dpapi_module.write_text("# synthetic dpapi module placeholder\n", encoding="utf-8")
    dpapi_sha = contract.sha256_hex(dpapi_module.read_bytes())

    blob = secure / "release-key.dpapi"
    blob.write_bytes(b"\x01\x00synthetic-dpapi-blob-not-a-key" + bytes(range(16)))

    monkeypatch.setattr(sign_approved, "REVIEWED_BRIDGE_SHA256", bridge_sha)
    monkeypatch.setattr(sign_approved, "REVIEWED_DPAPI_SHA256", dpapi_sha)

    checkout = tmp_path / "checkout"
    (checkout / "packaging").mkdir(parents=True)
    (checkout / "packaging" / "sign_release.py").write_text(
        verifier_script or _script(_VERIFIER_TEMPLATE, exit_on_bad=verifier_exit), encoding="utf-8"
    )

    config = {
        "schema": 1,
        "kind": sign_approved.CONFIG_KIND,
        "runtime": {
            "python": str(python_path),
            "python_sha256": python_sha,
            "git": str(python_path),
            "git_sha256": python_sha,
        },
        "bridge": {
            "path": str(bridge),
            "sha256": bridge_sha,
            "dpapi_path": str(dpapi_module),
            "dpapi_sha256": dpapi_sha,
        },
        "credential": {"path": str(blob)},
        "checkout": {
            "path": str(checkout),
            "commit": sign_approved.REVIEWED_CHECKOUT_COMMIT,
            "public_key": sign_approved.REVIEWED_PUBLIC_KEY,
        },
        "temp_root": str(temp_root),
        "journal_dir": str(journal),
        "outbox_dir": str(outbox),
    }
    config_path = tmp_path / "signer-config.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return {
        "repo": repo,
        "secure": secure,
        "temp_root": temp_root,
        "journal": journal,
        "outbox": outbox,
        "bridge": bridge,
        "blob": blob,
        "checkout": checkout,
        "config": config,
        "config_path": config_path,
        "approval_path": tmp_path / "approval.json",
        "request_zip": tmp_path / "carried-request.zip",
    }


def _signer_fixture() -> Fixture:
    return build_fixture(public_key=sign_approved.REVIEWED_PUBLIC_KEY)


def _write_signer_inputs(env: dict, fixture: Fixture) -> None:
    env["approval_path"].write_bytes(_approval_bytes(fixture))
    env["request_zip"].write_bytes(fixture.zip_bytes)


def _signer_verifier(fixture: Fixture, obs: dict | None = None, approval: dict | None = None):
    def verifier(args):
        approval_value = fixture.approval if approval is None else approval
        collected = {
            "approval": approval_value,
            "approval_sha256": contract.sha256_hex((json.dumps(approval_value, indent=2) + "\n").encode()),
            "pins": approval_value,
            "artifact": fixture.artifact,
            "obs": fixture.obs if obs is None else obs,
            "attestation": fixture.attestation,
        }
        findings, report = contract.decide(
            approval=collected["approval"],
            pins=collected["pins"],
            artifact=collected["artifact"],
            obs=collected["obs"],
            attestation=collected["attestation"],
            approval_sha256=collected["approval_sha256"],
        )
        return collected, report

    return verifier


def _signer_args(
    env: dict,
    *,
    confirm: bool = True,
    version: str = VERSION,
    request_id: str | None = None,
    checksums_sha256: str | None = None,
) -> argparse.Namespace:
    if request_id is None:
        request_id = contract.sha256_hex(make_request_bytes(public_key=sign_approved.REVIEWED_PUBLIC_KEY))
    if checksums_sha256 is None:
        checksums_sha256 = contract.sha256_hex(DEFAULT_SUMS)
    return argparse.Namespace(
        config=str(env["config_path"]),
        repo_root=str(env["repo"]),
        approval=str(env["approval_path"]),
        request_zip=str(env["request_zip"]),
        request_id=request_id,
        checksums_sha256=checksums_sha256,
        source_commit=COMMIT,
        version=version,
        run_id=RUN_ID,
        run_attempt=RUN_ATTEMPT,
        workflow_path=WORKFLOW,
        public_key=sign_approved.REVIEWED_PUBLIC_KEY,
        environment=ENVIRONMENT,
        work_dir="",
        confirm_one_shot=confirm,
    )


def _head(checkout, git) -> str:
    return sign_approved.REVIEWED_CHECKOUT_COMMIT


def _clean(checkout, git) -> str:
    return ""


def test_sign_approved_synthetic_end_to_end(tmp_path: Path, monkeypatch) -> None:
    env = _signer_env(tmp_path, monkeypatch)
    fixture = _signer_fixture()
    _write_signer_inputs(env, fixture)

    result = sign_approved.execute(
        _signer_args(env),
        verifier=_signer_verifier(fixture),
        git_head=_head,
        git_status=_clean,
    )

    signature_bytes = SYNTHETIC_SIGNATURE.encode("ascii")
    request_id = contract.sha256_hex(fixture.request)
    sums_name = contract.checksums_name(VERSION)
    outbox_sums = env["outbox"] / sums_name
    outbox_sig = env["outbox"] / f"{sums_name}.sig"
    outbox_result = env["outbox"] / f"{VERSION}-{request_id}.sign-result.json"

    assert result["status"] == "signed-local"
    assert result["request_id"] == request_id
    assert outbox_sums.read_bytes() == fixture.sums
    assert outbox_sig.read_bytes() == signature_bytes
    assert result["signature"]["sha256"] == contract.sha256_hex(signature_bytes)
    assert result["signature"]["size"] == 129
    assert result["checksums"]["sha256"] == contract.sha256_hex(fixture.sums)
    assert result["signing_checkout_commit"] == sign_approved.REVIEWED_CHECKOUT_COMMIT
    assert result["public_key"] == sign_approved.REVIEWED_PUBLIC_KEY
    assert result["bridge_sha256"] == env["config"]["bridge"]["sha256"]
    assert result["dpapi_module_sha256"] == env["config"]["bridge"]["dpapi_sha256"]
    assert "credential_sha256" not in result

    assert len(list(env["journal"].glob("*.reserve"))) == 3
    assert list(env["temp_root"].iterdir()) == []
    record = json.loads(outbox_result.read_text(encoding="utf-8"))
    assert record["kind"] == sign_approved.RESULT_KIND
    assert record["status"] == "signed-local"
    text = outbox_result.read_text(encoding="utf-8")
    assert str(tmp_path) not in text
    assert str(env["blob"]) not in text
    assert env["blob"].name not in text
    assert "credential" not in text.lower()


def test_sign_approved_replay_is_refused_before_key_use(tmp_path: Path, monkeypatch) -> None:
    env = _signer_env(tmp_path, monkeypatch)
    fixture = _signer_fixture()
    _write_signer_inputs(env, fixture)

    calls: list[str] = []

    def counting_bridge(config, sums_path, sums_sha256, version, private_dir):
        calls.append(version)
        return sign_approved.invoke_bridge(config, sums_path, sums_sha256, version, private_dir)

    args = _signer_args(env)
    sign_approved.execute(args, verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean, bridge_runner=counting_bridge)
    assert calls == [VERSION]

    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(args, verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean, bridge_runner=counting_bridge)
    assert excinfo.value.code == "already_consumed"
    assert calls == [VERSION]
    assert list(env["temp_root"].iterdir()) == []


def test_sign_approved_refuses_unverified_tampered_and_misbound_bytes(tmp_path: Path, monkeypatch) -> None:
    env = _signer_env(tmp_path, monkeypatch)
    fixture = _signer_fixture()
    _write_signer_inputs(env, fixture)

    failed_obs = copy.deepcopy(fixture.obs)
    failed_obs["run"]["conclusion"] = "failure"
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(
            _signer_args(env), verifier=_signer_verifier(fixture, failed_obs), git_head=_head, git_status=_clean
        )
    assert excinfo.value.code == "verification_rejected"
    assert list(env["journal"].iterdir()) == []

    tampered = make_zip(fixture.request, DEFAULT_SUMS, BUNDLE_BYTES + b" ")
    env["request_zip"].write_bytes(tampered)
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(_signer_args(env), verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean)
    assert excinfo.value.code == "stored_zip_mismatch"
    assert list(env["journal"].iterdir()) == []

    env["request_zip"].write_bytes(fixture.zip_bytes)

    def changed_report_verifier(args):
        collected, report = _signer_verifier(fixture)(args)
        report["checksums"] = dict(report["checksums"], sha256="9" * 64)
        return collected, report

    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(
            _signer_args(env), verifier=changed_report_verifier, git_head=_head, git_status=_clean
        )
    assert excinfo.value.code in {"approval_checksums_mismatch", "checksums_pin_mismatch", "stored_checksums_digest_mismatch"}
    assert list(env["journal"].iterdir()) == []


def test_sign_approved_bad_signature_bridge_failure_and_verifier_failure_fail_closed(tmp_path: Path, monkeypatch) -> None:
    bad_env = _signer_env(tmp_path / "bad-sig", monkeypatch, bridge_script=_script(_BRIDGE_TEMPLATE, signature="AB" * 64 + "\n"))
    fixture = _signer_fixture()
    _write_signer_inputs(bad_env, fixture)
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(_signer_args(bad_env), verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean)
    assert excinfo.value.code == "signature_format"
    assert len(list(bad_env["journal"].glob("*.reserve"))) == 3
    assert list(bad_env["outbox"].iterdir()) == []
    assert list(bad_env["temp_root"].iterdir()) == []

    verify_env = _signer_env(
        tmp_path / "bad-verify",
        monkeypatch,
        verifier_script=_script(_VERIFIER_TEMPLATE, signature="cd" * 64 + "\n"),
    )
    _write_signer_inputs(verify_env, fixture)
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(_signer_args(verify_env), verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean)
    assert excinfo.value.code == "signature_not_verified"
    assert list(verify_env["outbox"].iterdir()) == []

    refused_env = _signer_env(
        tmp_path / "bridge-refused",
        monkeypatch,
        bridge_script="import sys\nsys.exit(2)\n",
    )
    _write_signer_inputs(refused_env, fixture)
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(_signer_args(refused_env), verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean)
    assert excinfo.value.code == "bridge_refused"
    assert list(refused_env["outbox"].iterdir()) == []
    assert len(list(refused_env["journal"].glob("*.reserve"))) == 3

    crash_env = _signer_env(tmp_path / "crash", monkeypatch)
    _write_signer_inputs(crash_env, fixture)

    def crashing_bridge(*args, **kwargs):
        raise RuntimeError("synthetic crash")

    with pytest.raises(RuntimeError):
        sign_approved.execute(
            _signer_args(crash_env),
            verifier=_signer_verifier(fixture),
            git_head=_head,
            git_status=_clean,
            bridge_runner=crashing_bridge,
        )
    assert len(list(crash_env["journal"].glob("*.reserve"))) == 3
    assert list(crash_env["outbox"].iterdir()) == []
    assert list(crash_env["temp_root"].iterdir()) == []


def test_sign_approved_requires_confirmation_and_free_outbox(tmp_path: Path, monkeypatch) -> None:
    env = _signer_env(tmp_path, monkeypatch)
    fixture = _signer_fixture()
    _write_signer_inputs(env, fixture)

    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(_signer_args(env, confirm=False), verifier=_signer_verifier(fixture))
    assert excinfo.value.code == "not_confirmed"
    assert list(env["journal"].iterdir()) == []

    request_id = contract.sha256_hex(fixture.request)
    (env["outbox"] / f"{VERSION}-{request_id}.sign-result.json").write_text("{}", encoding="utf-8")
    calls: list[str] = []

    def counting_bridge(config, sums_path, sums_sha256, version, private_dir):
        calls.append(version)
        return sign_approved.invoke_bridge(config, sums_path, sums_sha256, version, private_dir)

    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(
            _signer_args(env), verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean, bridge_runner=counting_bridge
        )
    assert excinfo.value.code == "outbox_conflict"
    assert calls == []
    assert list(env["journal"].iterdir()) == []


def test_sign_approved_requires_approved_request_and_checksum_pins(tmp_path: Path, monkeypatch) -> None:
    env = _signer_env(tmp_path, monkeypatch)
    fixture = _signer_fixture()
    _write_signer_inputs(env, fixture)

    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(
            _signer_args(env, request_id="0" * 64),
            verifier=_signer_verifier(fixture),
            git_head=_head,
            git_status=_clean,
        )
    assert excinfo.value.code == "approved_request_id_mismatch"
    assert list(env["journal"].iterdir()) == []

    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(
            _signer_args(env, checksums_sha256="0" * 64),
            verifier=_signer_verifier(fixture),
            git_head=_head,
            git_status=_clean,
        )
    assert excinfo.value.code == "approved_checksums_mismatch"
    assert list(env["journal"].iterdir()) == []


def test_sign_approved_wrong_local_approval_pins_refuse_before_signing(tmp_path: Path, monkeypatch) -> None:
    env = _signer_env(tmp_path, monkeypatch)
    fixture = _signer_fixture()
    _write_signer_inputs(env, fixture)

    for key, value in (
        ("request_id", "9" * 64),
        ("checksums_sha256", "9" * 64),
        ("unsigned_artifact_id", 1111),
        ("unsigned_artifact_digest", "9" * 64),
    ):
        approval = copy.deepcopy(fixture.approval)
        approval[key] = value
        with pytest.raises(sign_approved.Refusal) as excinfo:
            sign_approved.execute(
                _signer_args(env),
                verifier=_signer_verifier(fixture, approval=approval),
                git_head=_head,
                git_status=_clean,
            )
        assert excinfo.value.code == "verification_rejected"
        assert list(env["journal"].iterdir()) == []
        assert list(env["outbox"].iterdir()) == []


def _valid_sign_config(tmp_path: Path) -> dict:
    base = tmp_path
    return {
        "schema": 1,
        "kind": sign_approved.CONFIG_KIND,
        "runtime": {
            "python": str((base / "python.exe").resolve()),
            "python_sha256": "1" * 64,
            "git": str((base / "git.exe").resolve()),
            "git_sha256": "2" * 64,
        },
        "bridge": {
            "path": str((base / "bridge.py").resolve()),
            "sha256": sign_approved.REVIEWED_BRIDGE_SHA256,
            "dpapi_path": str((base / "dpapi.py").resolve()),
            "dpapi_sha256": sign_approved.REVIEWED_DPAPI_SHA256,
        },
        "credential": {"path": str((base / "release.dpapi").resolve())},
        "checkout": {
            "path": str((base / "checkout").resolve()),
            "commit": sign_approved.REVIEWED_CHECKOUT_COMMIT,
            "public_key": sign_approved.REVIEWED_PUBLIC_KEY,
        },
        "temp_root": str((base / "temp").resolve()),
        "journal_dir": str((base / "journal").resolve()),
        "outbox_dir": str((base / "outbox").resolve()),
    }


def test_sign_approved_config_is_isolated_and_pinned(tmp_path: Path) -> None:
    config = _valid_sign_config(tmp_path)
    assert sign_approved.validate_config(config)["bridge"]["sha256"] == sign_approved.REVIEWED_BRIDGE_SHA256

    cases = [
        (lambda value: value["runtime"].update({"python": "relative/python.exe"}), "config_relative_path"),
        (lambda value: value.update({"extra": True}), "config_keys"),
        (lambda value: value["bridge"].update({"sha256": "0" * 64}), "config_bridge_mismatch"),
        (lambda value: value["bridge"].update({"dpapi_sha256": "0" * 64}), "config_dpapi_mismatch"),
        (lambda value: value["checkout"].update({"commit": "0" * 40}), "config_checkout_mismatch"),
        (lambda value: value["checkout"].update({"public_key": "0" * 64}), "config_public_key_mismatch"),
        (lambda value: value.update({"outbox_dir": value["journal_dir"]}), "config_dirs_overlap"),
    ]
    for mutate, expected in cases:
        value = copy.deepcopy(config)
        mutate(value)
        with pytest.raises(sign_approved.Refusal) as excinfo:
            sign_approved.validate_config(value)
        assert excinfo.value.code == expected

    inside_repo = tmp_path / "repo"
    inside_repo.mkdir()
    config_path = inside_repo / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.load_config(config_path, inside_repo)
    assert excinfo.value.code == "config_inside_repository"


def test_sign_approved_config_schema_matches_contract(tmp_path: Path) -> None:
    schema = json.loads((SIGNER_DIR / "signer-config.schema.json").read_text(encoding="utf-8"))
    assert tuple(schema["required"]) == sign_approved.CONFIG_KEYS
    assert tuple(schema["properties"]["runtime"]["required"]) == sign_approved.RUNTIME_KEYS
    assert tuple(schema["properties"]["bridge"]["required"]) == sign_approved.BRIDGE_KEYS
    assert tuple(schema["properties"]["credential"]["required"]) == sign_approved.CREDENTIAL_KEYS
    assert tuple(schema["properties"]["checkout"]["required"]) == sign_approved.CHECKOUT_KEYS
    assert schema["properties"]["bridge"]["properties"]["sha256"]["const"] == sign_approved.REVIEWED_BRIDGE_SHA256
    assert schema["properties"]["bridge"]["properties"]["dpapi_sha256"]["const"] == sign_approved.REVIEWED_DPAPI_SHA256
    assert schema["properties"]["checkout"]["properties"]["commit"]["const"] == sign_approved.REVIEWED_CHECKOUT_COMMIT
    assert schema["properties"]["checkout"]["properties"]["public_key"]["const"] == sign_approved.REVIEWED_PUBLIC_KEY
    assert "sha256" not in schema["properties"]["credential"]["properties"]
    assert _valid_sign_config(tmp_path)["checkout"]["commit"] == sign_approved.REVIEWED_CHECKOUT_COMMIT


def test_sign_approved_runtime_tamper_refusals(tmp_path: Path, monkeypatch) -> None:
    fixture = _signer_fixture()

    bridge_env = _signer_env(tmp_path / "bridge-tamper", monkeypatch)
    _write_signer_inputs(bridge_env, fixture)
    with bridge_env["bridge"].open("ab") as handle:
        handle.write(b"\n# tampered\n")
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(_signer_args(bridge_env), verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean)
    assert excinfo.value.code == "bridge_digest_mismatch"
    assert list(bridge_env["journal"].iterdir()) == []

    blob_env = _signer_env(tmp_path / "dpapi-tamper", monkeypatch)
    _write_signer_inputs(blob_env, fixture)
    with blob_env["secure"].joinpath("dpapi.py").open("ab") as handle:
        handle.write(b"# tampered\n")
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(_signer_args(blob_env), verifier=_signer_verifier(fixture), git_head=_head, git_status=_clean)
    assert excinfo.value.code == "dpapi_digest_mismatch"
    assert list(blob_env["journal"].iterdir()) == []

    clean_env = _signer_env(tmp_path / "dirty", monkeypatch)
    _write_signer_inputs(clean_env, fixture)
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(
            _signer_args(clean_env),
            verifier=_signer_verifier(fixture),
            git_head=_head,
            git_status=lambda checkout, git: " M packaging/sign_release.py",
        )
    assert excinfo.value.code == "checkout_not_clean"

    head_env = _signer_env(tmp_path / "head", monkeypatch)
    _write_signer_inputs(head_env, fixture)
    with pytest.raises(sign_approved.Refusal) as excinfo:
        sign_approved.execute(
            _signer_args(head_env),
            verifier=_signer_verifier(fixture),
            git_head=lambda checkout, git: "0" * 40,
            git_status=_clean,
        )
    assert excinfo.value.code == "checkout_commit_mismatch"


def test_sign_approved_static_contract_is_fixed_and_keyless() -> None:
    source = (SIGNER_DIR / "sign_approved.py").read_text(encoding="utf-8")
    readme = (SIGNER_DIR / "README.md").read_text(encoding="utf-8")

    assert "shell=True" not in source
    assert '["gh"' not in source and '"gh"' not in source
    assert "upload" not in source.split('"""', 2)[2].lower()
    assert "schtasks" not in source.lower()
    assert "TaskScheduler" not in source
    assert "ctypes" not in source
    assert "CryptUnprotect" not in source
    assert "_read_blob" not in source
    assert "FIXED_BRIDGE_FLAGS" in source
    for flag in ("--blob", "--sums", "--expected-sums-sha256", "--version", "--repo-root", "--expected-public-key", "--final-frozen"):
        assert flag in source, flag
    assert "PYTHONDONTWRITEBYTECODE" in source
    assert "already_consumed" in source
    assert "config_relative_path" in source
    assert "dpapi_module_sha256" in source
    assert "_sha256_file(credential" not in source
    assert "credential_read" not in source
    assert "signed-local" in source
    assert "sign-approved" in readme
    assert "sign_approved.py" in readme
