#!/usr/bin/env python3
"""Read-only local verifier for one Clipper offline signing request.

Outbound calls are limited to deterministic GETs through `gh api` and the
official `gh attestation verify` command. This script never uploads, dispatches,
comments, listens, creates a PAT, or executes/imports artifact content. It only
reads the small request artifact as data and writes one local JSON report.

The trust root is the explicit local approval file plus the duplicated
`--source-commit/--version/...` expectations on the command line. Both must
agree with GitHub's own records; the request's self-claims are never trusted.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import shutil
import stat
import subprocess
import tempfile
import urllib.parse
from pathlib import Path

import signer_contract as contract

GH_TIMEOUT = 300


class CollectionError(Exception):
    """GitHub data could not be read at all; nothing can be decided."""


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, capture_output=True, timeout=GH_TIMEOUT, check=False)
    except FileNotFoundError as exc:
        raise CollectionError(f"required command not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CollectionError(f"command timed out: {argv[0]} {argv[1]}") from exc


def _api(method: str, path: str, *, raw: bool = False, optional: bool = False) -> bytes | None:
    if method != "GET":
        raise CollectionError("only GET is allowed")
    accept = "application/vnd.github.raw" if raw else "application/vnd.github+json"
    proc = _run(["gh", "api", "--method", "GET", "--header", f"Accept: {accept}", path])
    stdout = proc.stdout or b""
    stderr = proc.stderr or b""
    if proc.returncode != 0:
        if optional and b"HTTP 404" in stderr:
            return None
        detail = (stderr or stdout).decode("utf-8", "replace").strip().splitlines()
        raise CollectionError(f"gh api GET {path} failed: {detail[0] if detail else proc.returncode}")
    if raw:
        return stdout
    return stdout


def _api_json(path: str, *, optional: bool = False) -> dict | None:
    payload = _api("GET", path, optional=optional)
    if payload is None:
        return None
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CollectionError(f"gh api GET {path} returned non-JSON") from exc
    if not isinstance(value, dict):
        raise CollectionError(f"gh api GET {path} returned unexpected JSON")
    return value


def _api_list(path: str, *, optional: bool = False) -> list | None:
    payload = _api("GET", path, optional=optional)
    if payload is None:
        return None
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CollectionError(f"gh api GET {path} returned non-JSON") from exc
    if not isinstance(value, list):
        raise CollectionError(f"gh api GET {path} returned unexpected JSON")
    return value


def _contents(repo: str, path: str, commit: str) -> bytes | None:
    query = urllib.parse.urlencode({"ref": commit})
    data = _api("GET", f"/repos/{repo}/contents/{path}?{query}", raw=True, optional=True)
    if data is not None and len(data) > contract.MAX_TEXT_FILE_BYTES:
        raise CollectionError(f"contents {path} exceeds the text file cap")
    return data


def _artifact_records(repo: str, name: str) -> list:
    query = urllib.parse.urlencode({"name": name})
    payload = _api_json(f"/repos/{repo}/actions/artifacts?{query}")
    assert payload is not None
    records = payload.get("artifacts")
    return records if isinstance(records, list) else []


def _environment(repo: str, name: str) -> dict | None:
    encoded = urllib.parse.quote(name, safe="")
    return _api_json(f"/repos/{repo}/environments/{encoded}", optional=True)


def _branch_policies(repo: str, name: str) -> list:
    encoded = urllib.parse.quote(name, safe="")
    payload = _api_json(f"/repos/{repo}/environments/{encoded}/deployment-branch-policies", optional=True)
    if not payload:
        return []
    policies = payload.get("branch_policies")
    return policies if isinstance(policies, list) else []


def _attestation_evidence(subject_path: Path, bundle_path: Path, *, repo: str, workflow_path: str, commit: str) -> dict:
    bundle_sha256 = contract.sha256_hex(bundle_path.read_bytes())
    argv = [
        "gh",
        "attestation",
        "verify",
        str(subject_path),
        "--repo",
        repo,
        "--bundle",
        str(bundle_path),
        "--signer-workflow",
        f"{repo}/{workflow_path}",
        "--source-digest",
        commit,
        "--source-ref",
        "refs/heads/main",
        "--signer-digest",
        commit,
        "--deny-self-hosted-runners",
        "--format",
        "json",
    ]
    proc = _run(argv)
    stdout = proc.stdout or b""
    stderr = proc.stderr or b""
    if proc.returncode != 0:
        detail = (stderr or stdout).decode("utf-8", "replace").strip().splitlines()
        return {"ok": False, "error": detail[0] if detail else f"exit {proc.returncode}", "bundle_sha256": bundle_sha256}
    try:
        results = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"ok": False, "error": "attestation output is not JSON", "bundle_sha256": bundle_sha256}
    if not isinstance(results, list) or not results:
        return {"ok": False, "error": "attestation output is empty", "bundle_sha256": bundle_sha256}

    subject_sha256 = contract.sha256_hex(subject_path.read_bytes())
    matches = []
    for result in results:
        candidate = ((result or {}).get("verificationResult") or {}).get("statement") or {}
        subjects = candidate.get("subject") if isinstance(candidate.get("subject"), list) else []
        if any(
            isinstance(subject, dict) and ((subject.get("digest") or {}).get("sha256")) == subject_sha256
            for subject in subjects
        ):
            matches.append((result, candidate))
    if len(matches) != 1:
        return {
            "ok": False,
            "error": f"expected exactly one verified result for the request digest; found {len(matches)}",
            "bundle_sha256": bundle_sha256,
        }
    selected_result, statement = matches[0]
    subjects = statement.get("subject") if isinstance(statement.get("subject"), list) else []
    subject_digest = None
    if subjects and isinstance(subjects[0], dict):
        subject_digest = ((subjects[0].get("digest") or {}).get("sha256"))

    # The deployment environment must come from the DER certificate that was
    # part of the bundle this verification result attests. The human summary
    # fields are not reliable for this; no summary fallback is used.
    verification_material = (((selected_result or {}).get("attestation") or {}).get("bundle") or {}).get("verificationMaterial") or {}
    certificate = verification_material.get("certificate") if isinstance(verification_material, dict) else None
    raw_bytes = certificate.get("rawBytes") if isinstance(certificate, dict) else None
    if not isinstance(raw_bytes, str) or not raw_bytes or len(raw_bytes) > 96 * 1024:
        return {"ok": False, "error": "verified certificate rawBytes missing", "bundle_sha256": bundle_sha256}
    try:
        der = base64.b64decode(raw_bytes, validate=True)
    except (binascii.Error, ValueError):
        return {"ok": False, "error": "verified certificate rawBytes is not base64", "bundle_sha256": bundle_sha256}
    try:
        deployment_environment = contract.extract_deployment_environment(der)
    except contract.Refusal as exc:
        return {
            "ok": False,
            "error": f"verified certificate deployment environment: {exc.code}",
            "bundle_sha256": bundle_sha256,
        }
    predicate = statement.get("predicate") if isinstance(statement.get("predicate"), dict) else {}
    build = predicate.get("buildDefinition") if isinstance(predicate.get("buildDefinition"), dict) else {}
    dependencies = build.get("resolvedDependencies") if isinstance(build.get("resolvedDependencies"), list) else []
    source_digest = None
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            continue
        digest = (dependency.get("digest") or {}).get("gitCommit")
        uri = dependency.get("uri") if isinstance(dependency.get("uri"), str) else ""
        if not digest:
            continue
        if source_digest is None or f"github.com/{repo}".lower() in uri.lower():
            source_digest = digest
            if f"github.com/{repo}".lower() in uri.lower():
                break
    external = build.get("externalParameters") if isinstance(build.get("externalParameters"), dict) else {}
    workflow = external.get("workflow") if isinstance(external.get("workflow"), dict) else {}
    source_ref = workflow.get("ref")
    if not source_ref and dependencies and isinstance(dependencies[0], dict):
        uri = dependencies[0].get("uri")
        if isinstance(uri, str) and "@" in uri:
            source_ref = uri.rsplit("@", 1)[1]
    return {
        "ok": True,
        "subject_digest": subject_digest,
        "source_digest": source_digest,
        "signer_digest": commit,
        "signer_workflow": workflow.get("path"),
        "source_ref": source_ref,
        "deployment_environment": deployment_environment,
        "bundle_sha256": bundle_sha256,
    }


def _require_regular(path: Path, label: str) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise CollectionError(f"{label} is not accessible") from exc
    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
        raise CollectionError(f"{label} must not be a link or reparse point")
    if not stat.S_ISREG(info.st_mode):
        raise CollectionError(f"{label} must be a regular file")
    return info


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _load_trust(approval_path: Path, repo_root: Path) -> tuple[dict, str]:
    if _is_within(approval_path, repo_root):
        raise CollectionError("approval must be local data outside the repository")
    info = _require_regular(approval_path, "approval")
    if info.st_size > contract.MAX_REQUEST_BYTES:
        raise CollectionError("approval is larger than the allowed size")
    raw = approval_path.read_bytes()
    try:
        approval, approval_sha256 = contract.load_approval(raw)
    except contract.Refusal as exc:
        raise CollectionError(f"approval refused: {exc.code}") from exc
    return approval, approval_sha256


def _check_expectations(args: argparse.Namespace, approval: dict) -> None:
    pairs = (
        ("source_commit", args.source_commit),
        ("workflow_path", args.workflow_path),
        ("run_id", args.run_id),
        ("run_attempt", args.run_attempt),
        ("version", args.version),
        ("public_key", args.public_key),
        ("environment_name", args.environment),
    )
    for key, value in pairs:
        if approval.get(key) != value:
            raise CollectionError(f"explicit {key} does not match the local approval record")
    if approval.get("release_tag") != f"v{args.version}":
        raise CollectionError("explicit version does not match the local release tag pin")


def collect(args: argparse.Namespace) -> dict:
    approval, approval_sha256 = _load_trust(Path(args.approval), Path(args.repo_root))
    _check_expectations(args, approval)
    pins = dict(approval)
    repo = pins["repository"]
    commit = pins["source_commit"]

    obs: dict = {}
    obs["main"] = _api_json(f"/repos/{repo}/commits/main", optional=True)
    obs["workflow"] = {"path": pins["workflow_path"], "raw": _contents(repo, pins["workflow_path"], commit)}
    obs["init_py"] = _contents(repo, "src/clipper/__init__.py", commit)
    obs["pyproject"] = _contents(repo, "pyproject.toml", commit)
    obs["update_py"] = _contents(repo, "src/clipper/update.py", commit)
    notes = _contents(repo, f"docs/RELEASE_NOTES_v{pins['version']}.md", commit)
    if notes is None:
        notes = _contents(repo, f"docs/RELEASE_NOTES_{pins['version']}.md", commit)
    obs["notes"] = {"exists": notes is not None}

    run = _api_json(f"/repos/{repo}/actions/runs/{pins['run_id']}", optional=True) or {}
    obs["run"] = run
    jobs_payload = _api_json(f"/repos/{repo}/actions/runs/{pins['run_id']}/jobs?per_page=100", optional=True) or {}
    jobs = jobs_payload.get("jobs")
    if int(jobs_payload.get("total_count") or 0) > 100:
        raise CollectionError("run has more than 100 jobs; refusing an incomplete job view")
    obs["jobs"] = jobs if isinstance(jobs, list) else []

    environment = _environment(repo, pins["environment_name"]) or {}
    obs["environment"] = environment
    policy = environment.get("deployment_branch_policy") or {}
    if policy.get("custom_branch_policies") is True:
        obs["branch_policies"] = _branch_policies(repo, pins["environment_name"])
    else:
        obs["branch_policies"] = []

    # The jobs API has no environment field. The real proof is a deployment for
    # the approved environment at the approved ref/sha, plus a successful status
    # whose log URL is the exact run/job. Only candidate deployments are probed.
    env_query = urllib.parse.urlencode({"environment": pins["environment_name"], "per_page": 100})
    deployments = _api_list(f"/repos/{repo}/deployments?{env_query}", optional=True) or []
    if len(deployments) >= 100:
        raise CollectionError("deployment view is truncated; refusing an incomplete proof")
    obs["deployments"] = [item for item in deployments if isinstance(item, dict)]
    deployment_statuses: dict = {}
    for deployment in obs["deployments"]:
        if (
            deployment.get("environment") != pins["environment_name"]
            or deployment.get("ref") not in contract.DEPLOYMENT_REFS
            or deployment.get("sha") != commit
            or not isinstance(deployment.get("id"), int)
        ):
            continue
        statuses = _api_list(f"/repos/{repo}/deployments/{deployment['id']}/statuses?per_page=100", optional=True) or []
        if len(statuses) >= 100:
            raise CollectionError("deployment status view is truncated; refusing an incomplete proof")
        deployment_statuses[str(deployment["id"])] = [item for item in statuses if isinstance(item, dict)]
    obs["deployment_statuses"] = deployment_statuses

    obs["latest_release"] = _api_json(f"/repos/{repo}/releases/latest", optional=True) or {}
    tag = urllib.parse.quote(pins["release_tag"], safe="")
    obs["tag_ref"] = _api_json(f"/repos/{repo}/git/ref/tags/{tag}", optional=True)
    obs["release_by_tag"] = _api_json(f"/repos/{repo}/releases/tags/{tag}", optional=True)
    obs["request_artifacts"] = _artifact_records(repo, contract.artifact_name(pins["run_id"], pins["run_attempt"]))

    unsigned_id = None
    files: dict[str, bytes] = {}
    entries: list[str] = []
    zip_bytes = b""
    zip_error = None
    zip_sha256 = None

    artifact_id = None
    declared_size = None
    if len(obs["request_artifacts"]) == 1:
        record = obs["request_artifacts"][0]
        artifact_id = record.get("id") if isinstance(record.get("id"), int) else None
        declared_size = record.get("size_in_bytes")
    if artifact_id is None:
        zip_error = "request_artifact_missing"
    elif isinstance(declared_size, int) and declared_size > contract.MAX_ZIP_BYTES:
        zip_error = "zip_too_large"
    else:
        zip_bytes = _api("GET", f"/repos/{repo}/actions/artifacts/{artifact_id}/zip") or b""
        zip_sha256 = contract.sha256_hex(zip_bytes)
        try:
            inspected = contract.inspect_zip(zip_bytes)
            entries = inspected["entries"]
            files = inspected["files"]
        except contract.Refusal as exc:
            zip_error = exc.code

    request_bytes = files.get("request.json")
    unsigned_artifact = None
    if request_bytes is not None:
        try:
            request = contract.validate_request(request_bytes)
            unsigned_id = request["unsigned_artifact_id"]
        except contract.Refusal:
            unsigned_id = None
    if unsigned_id is not None:
        unsigned_artifact = _api_json(f"/repos/{repo}/actions/artifacts/{unsigned_id}", optional=True)
    obs["unsigned_artifact"] = unsigned_artifact or {}

    bundle_names = [name for name in entries if name == contract.ATTESTATION_BUNDLE_NAME]
    attestation: dict = {"ok": False, "error": "attestation bundle missing"}
    workdir = Path(tempfile.mkdtemp(prefix="clipper-sign-verify-", dir=args.work_dir or None))
    try:
        if request_bytes is not None and bundle_names and not zip_error:
            subject_path = workdir / "request.json"
            bundle_path = workdir / contract.ATTESTATION_BUNDLE_NAME
            subject_path.write_bytes(request_bytes)
            bundle_bytes = files.get(bundle_names[0], b"")
            if len(bundle_bytes) > contract.MAX_BUNDLE_BYTES:
                attestation = {"ok": False, "error": "attestation bundle too large"}
            else:
                bundle_path.write_bytes(bundle_bytes)
                attestation = _attestation_evidence(
                    subject_path,
                    bundle_path,
                    repo=repo,
                    workflow_path=pins["workflow_path"],
                    commit=commit,
                )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    artifact = {
        "request_bytes": request_bytes or b"",
        "zip_bytes": zip_bytes,
        "zip_size": len(zip_bytes) if zip_bytes else 0,
        "zip_sha256": zip_sha256,
        "zip_error": zip_error,
        "entries": entries,
        "files": files,
    }
    return {"approval": approval, "approval_sha256": approval_sha256, "pins": pins, "artifact": artifact, "obs": obs, "attestation": attestation}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify one Clipper offline signing request (read-only)")
    parser.add_argument("--approval", required=True, help="local approval record outside the repository")
    parser.add_argument("--repo-root", required=True, help="read-only verification checkout (not the pinned signing checkout)")
    parser.add_argument("--out", required=True, help="verification report path (must not exist)")
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--run-attempt", required=True, type=int)
    parser.add_argument("--workflow-path", required=True)
    parser.add_argument("--public-key", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--work-dir", default="")
    args = parser.parse_args(argv)

    out = Path(args.out)
    if out.exists():
        print(json.dumps({"ok": False, "error": "report_exists"}))
        return 2

    try:
        collected = collect(args)
    except (CollectionError, contract.Refusal) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 3
    except OSError:
        print(json.dumps({"ok": False, "error": "io_error"}))
        return 3

    findings, report = contract.decide(
        approval=collected["approval"],
        pins=collected["pins"],
        artifact=collected["artifact"],
        obs=collected["obs"],
        attestation=collected["attestation"],
        approval_sha256=collected["approval_sha256"],
    )
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        handle = out.open("xb")
        with handle:
            handle.write(contract.report_bytes(report))
    except OSError:
        print(json.dumps({"ok": False, "error": "report_write_failed"}))
        return 3

    print(json.dumps({"ok": not findings.failures, "decision": report["decision"], "request_id": report["request_id"], "report": str(out)}))
    return 0 if not findings.failures else 2


if __name__ == "__main__":
    raise SystemExit(main())
