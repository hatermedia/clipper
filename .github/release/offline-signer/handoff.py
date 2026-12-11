#!/usr/bin/env python3
"""Plan a one-shot handoff to an authorized local signing bridge.

This script never reads a key, never imports the bridge, and never executes it.
It only proves that the verified request, the local root pin, the exact checksum
bytes and the pinned bridge file still agree, then writes:

  * a create-exclusive journal entry keyed by request ID (one use only), and
  * a create-exclusive outbox record that an operator (or a separately
    authorized executor) can use to invoke the existing memory-only DPAPI
    bridge explicitly.

Both files are local data. Nothing is uploaded or dispatched.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import signer_contract as contract

HANDOFF_KIND = "clipper-sign-request-handoff"
JOURNAL_KIND = "clipper-sign-request-journal"
EXECUTOR_PLACEHOLDER = "<operator-supplied-currentuser-dpapi-blob>"


class HandoffError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def _read_json(path: Path, label: str, max_bytes: int) -> tuple[dict, bytes]:
    info = _require_regular(path, label)
    if info.st_size > max_bytes:
        raise HandoffError(f"{label}_too_large")
    raw = path.read_bytes()
    value = contract.parse_json(raw, label, max_bytes)
    if type(value) is not dict:
        raise HandoffError(f"{label}_not_object")
    return value, raw


def _require_regular(path: Path, label: str) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise HandoffError(f"{label}_missing") from exc
    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
        raise HandoffError(f"{label}_reparse_point")
    if not stat.S_ISREG(info.st_mode):
        raise HandoffError(f"{label}_not_regular")
    return info


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _git(repo_root: Path, *argv: str) -> str:
    try:
        proc = subprocess.run(["git", "-C", str(repo_root), *argv], capture_output=True, timeout=60, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise HandoffError("git_unavailable") from exc
    if proc.returncode != 0:
        raise HandoffError("git_failed", proc.stderr.decode("utf-8", "replace").strip()[:200])
    return proc.stdout.decode("utf-8", "replace").strip()


def _create_exclusive(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(path), flags, 0o600)
    except FileExistsError as exc:
        raise HandoffError("already_consumed", str(path)) from exc
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def plan(args: argparse.Namespace) -> dict:
    if not args.authorize_signing_handoff:
        raise HandoffError("not_authorized", "--authorize-signing-handoff is required")

    repo_root = Path(args.repo_root)
    journal_dir = Path(args.journal_dir)
    outbox_dir = Path(args.outbox_dir)

    approval, approval_raw = _read_json(Path(args.approval), "approval", contract.MAX_REQUEST_BYTES)
    try:
        contract.validate_approval(approval)
    except contract.Refusal as exc:
        raise HandoffError("approval_invalid", exc.code) from exc
    if _is_within(Path(args.approval), repo_root):
        raise HandoffError("approval_inside_repository")
    approval_sha256 = contract.sha256_hex(approval_raw)

    verification, verification_raw = _read_json(Path(args.verification), "verification", contract.MAX_REQUEST_BYTES)
    if contract.sha256_hex(verification_raw) != args.verification_sha256:
        raise HandoffError("verification_digest_mismatch")
    if verification.get("kind") != contract.REPORT_KIND or verification.get("decision") != "verified":
        raise HandoffError("verification_not_verified")
    if verification.get("failures"):
        raise HandoffError("verification_has_failures")
    if verification.get("approval_sha256") != approval_sha256:
        raise HandoffError("approval_digest_mismatch")

    for key in ("repository", "source_commit", "version", "release_tag", "public_key"):
        if verification.get(key) != approval.get(key):
            raise HandoffError(f"verification_{key}_mismatch")
    if verification.get("environment") != approval.get("environment_name"):
        raise HandoffError("verification_environment_mismatch")
    if (verification.get("workflow") or {}).get("path") != approval.get("workflow_path"):
        raise HandoffError("verification_workflow_path_mismatch")
    if (verification.get("workflow") or {}).get("sha256") != approval.get("workflow_sha256"):
        raise HandoffError("verification_workflow_digest_mismatch")
    if (verification.get("run") or {}).get("id") != approval.get("run_id") or (verification.get("run") or {}).get("attempt") != approval.get("run_attempt"):
        raise HandoffError("verification_run_mismatch")
    request_id = verification.get("request_id")
    if not isinstance(request_id, str) or not contract.HEX64_RE.fullmatch(request_id):
        raise HandoffError("verification_request_id_invalid")

    if _git(repo_root, "rev-parse", "HEAD").lower() != approval.get("source_commit"):
        raise HandoffError("repo_head_mismatch")
    if _git(repo_root, "status", "--porcelain"):
        raise HandoffError("repo_not_clean")

    checksums_path = Path(args.checksums)
    checksums_info = _require_regular(checksums_path, "checksums")
    checksums_bytes = checksums_path.read_bytes()
    checksums = verification.get("checksums") or {}
    if checksums_path.name != checksums.get("name"):
        raise HandoffError("checksums_name_mismatch")
    if len(checksums_bytes) != checksums.get("size"):
        raise HandoffError("checksums_size_mismatch")
    if contract.sha256_hex(checksums_bytes) != checksums.get("sha256"):
        raise HandoffError("checksums_digest_mismatch")
    try:
        contract.parse_checksums(checksums_bytes, approval["version"])
    except contract.Refusal as exc:
        raise HandoffError("checksums_shape_invalid", exc.code) from exc
    if checksums_info.st_size != len(checksums_bytes):
        raise HandoffError("checksums_changed_while_reading")

    bridge_path = Path(args.bridge)
    bridge_info = _require_regular(bridge_path, "bridge")
    if _is_within(bridge_path, repo_root):
        raise HandoffError("bridge_inside_repository")
    bridge_bytes = bridge_path.read_bytes()
    bridge_sha256 = contract.sha256_hex(bridge_bytes)
    if bridge_sha256 != args.bridge_sha256:
        raise HandoffError("bridge_digest_mismatch")
    if bridge_info.st_size != len(bridge_bytes):
        raise HandoffError("bridge_changed_while_reading")

    invocation = [
        sys.executable,
        str(bridge_path.resolve()),
        "sign",
        "--blob",
        EXECUTOR_PLACEHOLDER,
        "--sums",
        str(checksums_path.resolve()),
        "--expected-sums-sha256",
        checksums["sha256"],
        "--version",
        approval["version"],
        "--repo-root",
        str(repo_root.resolve()),
        "--expected-public-key",
        approval["public_key"],
        "--final-frozen",
    ]
    common = {
        "schema": 1,
        "request_id": request_id,
        "repository": approval["repository"],
        "source_commit": approval["source_commit"],
        "version": approval["version"],
        "release_tag": approval["release_tag"],
        "public_key": approval["public_key"],
        "run_id": approval["run_id"],
        "run_attempt": approval["run_attempt"],
        "checksums_name": checksums["name"],
        "checksums_size": checksums["size"],
        "checksums_sha256": checksums["sha256"],
        "approval_sha256": approval_sha256,
        "verification_sha256": args.verification_sha256,
        "bridge": {"path": str(bridge_path.resolve()), "sha256": bridge_sha256},
    }
    journal = dict(common, kind=JOURNAL_KIND, status="consumed")
    outbox = dict(
        common,
        kind=HANDOFF_KIND,
        status="awaiting-operator-execution",
        invocation=invocation,
        note="The protected blob is supplied only at execution time; this record holds no key material.",
    )

    journal_path = journal_dir / f"{request_id}.json"
    outbox_path = outbox_dir / f"{approval['version']}-{request_id}.json"
    journal_payload = (json.dumps(journal, indent=2, sort_keys=True) + "\n").encode("utf-8")
    outbox_payload = (json.dumps(outbox, indent=2, sort_keys=True) + "\n").encode("utf-8")

    _create_exclusive(journal_path, journal_payload)
    try:
        _create_exclusive(outbox_path, outbox_payload)
    except Exception:
        try:
            journal_path.unlink()
        except OSError:
            pass
        raise

    return {
        "ok": True,
        "request_id": request_id,
        "journal": str(journal_path),
        "outbox": str(outbox_path),
        "bridge_sha256": bridge_sha256,
        "checksums_sha256": checksums["sha256"],
        "executed": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan a one-shot offline signing handoff (no key access)")
    parser.add_argument("--approval", required=True)
    parser.add_argument("--verification", required=True)
    parser.add_argument("--verification-sha256", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--checksums", required=True)
    parser.add_argument("--bridge", required=True)
    parser.add_argument("--bridge-sha256", required=True)
    parser.add_argument("--journal-dir", required=True)
    parser.add_argument("--outbox-dir", required=True)
    parser.add_argument("--authorize-signing-handoff", action="store_true")
    args = parser.parse_args(argv)

    try:
        result = plan(args)
    except HandoffError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}))
        return 2
    except contract.Refusal as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}))
        return 2
    except OSError:
        print(json.dumps({"ok": False, "error": "io_error"}))
        return 3
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
