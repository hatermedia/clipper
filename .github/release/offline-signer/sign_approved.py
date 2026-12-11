#!/usr/bin/env python3
"""Explicit one-shot `sign-approved` runner for a verified Clipper request.

This is the only local path that may cause the existing memory-only DPAPI
bridge to sign. It is deliberately not scheduled, not a service, and not
reachable from any workflow. It:

  1. loads an isolated local config whose paths are absolute, reviewed, and
     reparse-free (python/git runtime, bridge plus its pinned sibling
     `dpapi.py`, the blob path, checkout, dirs);
  2. re-runs the full read-only GitHub verification at this moment;
  3. independently binds the stored operator-carried request zip to the freshly
     verified artifact bytes and the approved request/commit/version/sums pins;
  4. reserves single-use version / request-ID / checksums markers before any
     key use;
  5. materializes the exact public checksum bytes in a fresh private temp dir;
  6. invokes only the pinned bridge (`960b878d...705d`) and its pinned
     `dpapi.py` (`a204dce2...f6485`) with the blob path and the pinned clean
     checkout, never opening or parsing the blob itself;
  7. validates the canonical 129-byte signature with the pinned checkout's
     independent verifier, re-binds the checksum bytes, and publishes the sums,
     signature, and result record to a local create-exclusive outbox.

No credential is written, no upload/dispatch happens, and no scheduled task is
registered. Refusals and crashes leave the reservation consumed: reruns fail
closed rather than retrying with ambiguous state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import signer_contract as contract
import verify

SCHEMA = 1
CONFIG_KIND = "clipper-offline-signer-config"
RESULT_KIND = "clipper-offline-sign-result"
MARKER_KIND = "clipper-offline-sign-reservation"

REVIEWED_BRIDGE_SHA256 = "960b878d1f65403e6ada73c0449d2954b27cbfe9a3fdc890d8a40f832516705d"
REVIEWED_DPAPI_SHA256 = "a204dce2851dee107784c4fa2b11ae0b4fe11cbde25b8d5bb62947f34afd6485"
REVIEWED_CHECKOUT_COMMIT = "309de5d655b2f286d57aca9c5f71a85a5069f78b"
REVIEWED_PUBLIC_KEY = "6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b"
REPOSITORY = contract.REPOSITORY

MAX_CONFIG_BYTES = 64 * 1024
MAX_CREDENTIAL_BYTES = 1024 * 1024
MAX_BRIDGE_OUTPUT_BYTES = 64 * 1024
SIGNATURE_BYTES = 129
SIGNATURE_RE = re.compile(rb"^[0-9a-f]{128}\n$")
BRIDGE_TIMEOUT_SECONDS = 180
VERIFIER_TIMEOUT_SECONDS = 180
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FIXED_BRIDGE_FLAGS = (
    "sign",
    "--blob",
    "--sums",
    "--expected-sums-sha256",
    "--version",
    "--repo-root",
    "--expected-public-key",
    "--final-frozen",
)

CONFIG_KEYS = (
    "schema",
    "kind",
    "runtime",
    "bridge",
    "credential",
    "checkout",
    "temp_root",
    "journal_dir",
    "outbox_dir",
)
RUNTIME_KEYS = ("python", "python_sha256", "git", "git_sha256")
BRIDGE_KEYS = ("path", "sha256", "dpapi_path", "dpapi_sha256")
CREDENTIAL_KEYS = ("path",)
CHECKOUT_KEYS = ("path", "commit", "public_key")


class Refusal(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and bool(contract.HEX64_RE.fullmatch(value))


def _require(condition: bool, code: str, detail: str = "") -> None:
    if not condition:
        raise Refusal(code, detail)


def _absolute(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise Refusal("config_bad_path")
    path = Path(value)
    if not path.is_absolute():
        raise Refusal("config_relative_path", value)
    return str(path)


def validate_config(value: object) -> dict:
    _require(type(value) is dict, "config_not_object")
    assert isinstance(value, dict)
    _require(set(value) == set(CONFIG_KEYS), "config_keys", ",".join(sorted(set(value) ^ set(CONFIG_KEYS))))
    _require(type(value.get("schema")) is int and value["schema"] == SCHEMA, "config_bad_schema")
    _require(value.get("kind") == CONFIG_KIND, "config_bad_kind")

    for key, child_keys in (
        ("runtime", RUNTIME_KEYS),
        ("bridge", BRIDGE_KEYS),
        ("credential", CREDENTIAL_KEYS),
        ("checkout", CHECKOUT_KEYS),
    ):
        child = value.get(key)
        _require(type(child) is dict, f"config_bad_{key}")
        assert isinstance(child, dict)
        _require(set(child) == set(child_keys), f"config_{key}_keys")

    runtime = value["runtime"]
    for key in ("python", "git"):
        _absolute(runtime.get(key))
    for key in ("python_sha256", "git_sha256"):
        _require(_is_hex64(runtime.get(key)), f"config_bad_{key}")

    bridge = value["bridge"]
    _absolute(bridge.get("path"))
    _absolute(bridge.get("dpapi_path"))
    _require(bridge.get("sha256") == REVIEWED_BRIDGE_SHA256, "config_bridge_mismatch")
    _require(bridge.get("dpapi_sha256") == REVIEWED_DPAPI_SHA256, "config_dpapi_mismatch")

    credential = value["credential"]
    _absolute(credential.get("path"))

    checkout = value["checkout"]
    _absolute(checkout.get("path"))
    _require(checkout.get("commit") == REVIEWED_CHECKOUT_COMMIT, "config_checkout_mismatch")
    _require(checkout.get("public_key") == REVIEWED_PUBLIC_KEY, "config_public_key_mismatch")

    for key in ("temp_root", "journal_dir", "outbox_dir"):
        _absolute(value.get(key))

    dirs = [os.path.normcase(str(Path(value[key]).resolve())) for key in ("temp_root", "journal_dir", "outbox_dir")]
    _require(len(set(dirs)) == len(dirs), "config_dirs_overlap")
    return dict(value)


def _no_reparse(path: Path, label: str) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise Refusal(f"{label}_missing") from exc
    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
        raise Refusal(f"{label}_reparse")
    for parent in path.resolve().parents:
        try:
            parent_info = parent.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(parent_info.st_mode) or (
            getattr(parent_info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise Refusal(f"{label}_reparse_parent")
        if parent == parent.parent:
            break
    return info


def _require_dir(path: Path, label: str) -> None:
    info = _no_reparse(path, label)
    _require(stat.S_ISDIR(info.st_mode), f"{label}_not_directory")


def _require_file(path: Path, label: str) -> os.stat_result:
    info = _no_reparse(path, label)
    _require(stat.S_ISREG(info.st_mode), f"{label}_not_regular")
    return info


def _sha256_file(path: Path, *, limit: int | None = None) -> str:
    """Stream one file as opaque bytes. Never decodes or parses content."""
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if limit is not None and total > limit:
                raise Refusal("file_too_large")
            digest.update(chunk)
    return digest.hexdigest()


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def load_config(path: Path, repo_root: Path) -> tuple[dict, str]:
    _require(path.is_absolute(), "config_relative_path")
    _no_reparse(path, "config")
    info = _require_file(path, "config")
    _require(info.st_size <= MAX_CONFIG_BYTES, "config_too_large")
    _require(not _is_within(path, repo_root), "config_inside_repository")
    raw = path.read_bytes()
    try:
        value = contract.parse_json(raw, "config", MAX_CONFIG_BYTES)
    except contract.Refusal as exc:
        raise Refusal(f"config_{exc.code.split('_', 1)[-1]}", exc.detail) from exc
    return validate_config(value), contract.sha256_hex(raw)


def _env(temp_dir: Path) -> dict[str, str]:
    env = {
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    for name in ("SYSTEMROOT", "WINDIR"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


def _run(argv: list[str], *, cwd: Path, timeout: int, env: dict[str, str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise Refusal("runtime_missing", argv[0]) from exc
    except subprocess.TimeoutExpired as exc:
        raise Refusal("runtime_timeout") from exc


def _git_head(checkout: Path, git: Path) -> str:
    proc = _run([str(git), "-C", str(checkout), "rev-parse", "HEAD"], cwd=checkout, timeout=60, env=_env(checkout))
    if proc.returncode != 0:
        raise Refusal("checkout_git_failed")
    return proc.stdout.decode("utf-8", "replace").strip().lower()


def _git_status(checkout: Path, git: Path) -> str:
    proc = _run([str(git), "-C", str(checkout), "status", "--porcelain"], cwd=checkout, timeout=60, env=_env(checkout))
    if proc.returncode != 0:
        raise Refusal("checkout_git_failed")
    return proc.stdout.decode("utf-8", "replace").strip()


def assert_runtime(config: dict, repo_root: Path, *, git_head=_git_head, git_status=_git_status) -> dict:
    """Validate the isolated runtime and pins. Returns hash-only facts."""
    _require_dir(repo_root, "repo_root")
    checkout = Path(config["checkout"]["path"])
    _require_dir(checkout, "checkout")
    bridge = Path(config["bridge"]["path"])
    dpapi = Path(config["bridge"]["dpapi_path"])
    credential = Path(config["credential"]["path"])
    python = Path(config["runtime"]["python"])
    git = Path(config["runtime"]["git"])
    temp_root = Path(config["temp_root"])
    journal_dir = Path(config["journal_dir"])
    outbox_dir = Path(config["outbox_dir"])

    for path, label in (
        (checkout, "checkout"),
        (bridge, "bridge"),
        (dpapi, "dpapi_module"),
        (credential, "credential"),
        (python, "python"),
        (git, "git"),
    ):
        _require(not _is_within(path, repo_root), f"{label}_inside_repository")
    for path, label in ((temp_root, "temp_root"), (journal_dir, "journal_dir"), (outbox_dir, "outbox_dir")):
        _require(not _is_within(path, repo_root), f"{label}_inside_repository")
        _require(not _is_within(path, checkout), f"{label}_inside_checkout")
        _require_dir(path, label)
    _require(not _is_within(checkout, repo_root) and checkout.resolve() != repo_root.resolve(), "checkout_overlaps_repository")
    _require(not _is_within(repo_root, checkout), "checkout_overlaps_repository")
    _require(not _is_within(bridge, checkout), "bridge_inside_checkout")
    _require(not _is_within(dpapi, checkout), "dpapi_module_inside_checkout")
    _require(not _is_within(credential, checkout), "credential_inside_checkout")
    for path, label in ((python, "python"), (git, "git")):
        _require(not _is_within(path, checkout), f"{label}_inside_checkout")
    for path, label in ((bridge, "bridge"), (dpapi, "dpapi_module"), (credential, "credential")):
        for directory, dir_label in ((temp_root, "temp_root"), (journal_dir, "journal_dir"), (outbox_dir, "outbox_dir")):
            _require(not _is_within(path, directory), f"{label}_inside_{dir_label}")
    _require(bridge.resolve() != dpapi.resolve(), "bridge_is_dpapi")
    _require(credential.resolve() not in {bridge.resolve(), dpapi.resolve()}, "credential_is_code")

    python_info = _require_file(python, "python")
    git_info = _require_file(git, "git")
    python_sha = _sha256_file(python)
    git_sha = _sha256_file(git)
    _require(python_sha == config["runtime"]["python_sha256"], "python_digest_mismatch")
    _require(git_sha == config["runtime"]["git_sha256"], "git_digest_mismatch")
    _require(python_info.st_size > 0 and git_info.st_size > 0, "runtime_empty")

    bridge_info = _require_file(bridge, "bridge")
    bridge_sha = _sha256_file(bridge)
    _require(bridge_info.st_size > 0 and bridge_sha == REVIEWED_BRIDGE_SHA256, "bridge_digest_mismatch")
    _require(bridge.suffix.lower() == ".py", "bridge_not_python")

    dpapi_info = _require_file(dpapi, "dpapi_module")
    dpapi_sha = _sha256_file(dpapi)
    _require(dpapi_info.st_size > 0 and dpapi_sha == REVIEWED_DPAPI_SHA256, "dpapi_digest_mismatch")
    _require(dpapi.name == "dpapi.py", "dpapi_name")
    _require(dpapi.parent.resolve() == bridge.parent.resolve(), "dpapi_not_sibling")

    # The DPAPI blob itself is never opened, hashed, copied, or parsed: only its
    # location and type are checked. Unprotection happens inside the bridge.
    credential_info = _require_file(credential, "credential")
    _require(0 < credential_info.st_size <= MAX_CREDENTIAL_BYTES, "credential_size")

    verifier = checkout / "packaging" / "sign_release.py"
    _require_file(verifier, "checkout_verifier")
    verifier_sha = _sha256_file(verifier)

    _require(git_head(checkout, git) == REVIEWED_CHECKOUT_COMMIT, "checkout_commit_mismatch")
    _require(git_status(checkout, git) == "", "checkout_not_clean")

    return {
        "config_sha256": None,
        "python_sha256": python_sha,
        "git_sha256": git_sha,
        "bridge_sha256": bridge_sha,
        "dpapi_module_sha256": dpapi_sha,
        "verifier_sha256": verifier_sha,
        "checkout_commit": REVIEWED_CHECKOUT_COMMIT,
    }


def read_stored_zip(path: Path, repo_root: Path) -> tuple[bytes, dict, str]:
    _require(path.is_absolute(), "request_zip_relative")
    _no_reparse(path, "request_zip")
    info = _require_file(path, "request_zip")
    _require(not _is_within(path, repo_root), "request_zip_inside_repository")
    _require(0 < info.st_size <= contract.MAX_ZIP_BYTES, "request_zip_size")
    raw = path.read_bytes()
    _require(len(raw) == info.st_size, "request_zip_changed")
    try:
        stored = contract.inspect_zip(raw)
    except contract.Refusal as exc:
        raise Refusal(f"request_zip_{exc.code}", exc.detail) from exc
    return raw, stored, contract.sha256_hex(raw)


def bind_stored_bytes(
    *,
    stored_raw: bytes,
    stored: dict,
    fresh: dict,
    report: dict,
    args: argparse.Namespace,
) -> dict:
    """Independently bind the stored operator bytes to the fresh verification."""
    fresh_artifact = fresh.get("artifact") or {}
    fresh_files = fresh_artifact.get("files") or {}
    _require(report.get("decision") == "verified" and not report.get("failures"), "verification_rejected")
    _require(report.get("repository") == REPOSITORY, "verification_repository_mismatch")
    _require(report.get("public_key") == REVIEWED_PUBLIC_KEY, "verification_public_key_mismatch")
    _require(report.get("source_commit") == args.source_commit, "verification_source_mismatch")
    _require((report.get("run") or {}).get("id") == args.run_id, "verification_run_mismatch")
    _require((report.get("run") or {}).get("attempt") == args.run_attempt, "verification_attempt_mismatch")
    _require(report.get("version") == args.version, "verification_version_mismatch")
    approval = fresh.get("approval") or {}
    _require(approval.get("request_id") == report.get("request_id"), "approval_request_id_mismatch")
    _require(approval.get("checksums_sha256") == (report.get("checksums") or {}).get("sha256"), "approval_checksums_mismatch")
    _require(args.request_id == approval.get("request_id"), "approved_request_id_mismatch")
    _require(args.checksums_sha256 == approval.get("checksums_sha256"), "approved_checksums_mismatch")
    _require(stored_raw == (fresh_artifact.get("zip_bytes") or b""), "stored_zip_mismatch")

    expected_size = fresh_artifact.get("zip_size")
    expected_sha = fresh_artifact.get("zip_sha256")
    _require(len(stored_raw) == expected_size, "stored_zip_size_mismatch")
    _require(contract.sha256_hex(stored_raw) == expected_sha, "stored_zip_digest_mismatch")
    _require((report.get("request_artifact") or {}).get("digest") == expected_sha, "verification_artifact_mismatch")

    stored_files = stored.get("files") or {}
    request_bytes = stored_files.get("request.json")
    _require(isinstance(request_bytes, (bytes, bytearray)), "stored_request_missing")
    assert isinstance(request_bytes, bytes)
    _require(request_bytes == (fresh_files.get("request.json") or b""), "stored_request_mismatch")
    _require(contract.sha256_hex(request_bytes) == report.get("request_id"), "stored_request_id_mismatch")

    request = contract.validate_request(request_bytes)
    _require(request["version"] == args.version, "stored_version_mismatch")
    _require(request["version"] == report.get("version"), "verification_version_mismatch")
    _require(approval.get("unsigned_artifact_id") == request["unsigned_artifact_id"], "approval_unsigned_artifact_id_mismatch")
    _require(approval.get("unsigned_artifact_digest") == request["unsigned_artifact_digest"], "approval_unsigned_artifact_digest_mismatch")

    sums = report.get("checksums") or {}
    sums_name = sums.get("name")
    _require(isinstance(sums_name, str) and sums_name in stored_files, "stored_checksums_missing")
    stored_sums = stored_files[sums_name]
    fresh_sums = fresh_files.get(sums_name)
    _require(isinstance(fresh_sums, (bytes, bytearray)), "verification_checksums_missing")
    _require(stored_sums == fresh_sums, "stored_checksums_mismatch")
    _require(len(stored_sums) == sums.get("size"), "stored_checksums_size_mismatch")
    _require(contract.sha256_hex(stored_sums) == sums.get("sha256"), "stored_checksums_digest_mismatch")
    _require(args.checksums_sha256 == sums.get("sha256"), "approved_checksums_mismatch")
    _require(sums.get("sha256") == request["checksums_sha256"], "checksums_pin_mismatch")
    _require(len(stored_sums) == request["checksums_size"], "checksums_size_pin_mismatch")
    contract.parse_checksums(stored_sums, request["version"])

    bundle = contract.ATTESTATION_BUNDLE_NAME
    _require(stored_files.get(bundle) == fresh_files.get(bundle), "stored_bundle_mismatch")

    return {
        "request_id": report["request_id"],
        "version": request["version"],
        "mode": request["mode"],
        "release_tag": request["release_tag"],
        "source_commit": report["source_commit"],
        "run_id": request["run_id"],
        "run_attempt": request["run_attempt"],
        "sums_name": sums_name,
        "sums_sha256": sums["sha256"],
        "sums_size": sums["size"],
        "sums_bytes": bytes(stored_sums),
        "zip_sha256": expected_sha,
        "zip_size": expected_size,
        "approval_sha256": report.get("approval_sha256"),
        "verification_report_sha256": contract.sha256_hex(contract.report_bytes(report)),
    }


def _create_exclusive(path: Path, payload: bytes) -> None:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(path), flags, 0o600)
    except FileExistsError as exc:
        raise Refusal("already_consumed", path.name) from exc
    except OSError as exc:
        raise Refusal("journal_unavailable", path.name) from exc
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def _reservation_paths(journal_dir: Path, binding: dict) -> list[Path]:
    return [
        journal_dir / f"version-{binding['version']}.reserve",
        journal_dir / f"request-{binding['request_id']}.reserve",
        journal_dir / f"sums-{binding['sums_sha256']}.reserve",
    ]


def _assert_not_reserved(journal_dir: Path, binding: dict) -> None:
    for marker in _reservation_paths(journal_dir, binding):
        _require(not marker.exists(), "already_consumed", marker.name)


def reserve(journal_dir: Path, binding: dict, config_sha: str) -> list[Path]:
    """Reserve version, request ID, and checksum SHA before any key use."""
    record = {
        "schema": SCHEMA,
        "kind": MARKER_KIND,
        "version": binding["version"],
        "request_id": binding["request_id"],
        "checksums_sha256": binding["sums_sha256"],
        "config_sha256": config_sha,
    }
    payload = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
    markers = _reservation_paths(journal_dir, binding)
    for marker in markers:
        _create_exclusive(marker, payload)
    return markers


def materialize_sums(temp_root: Path, sums_name: str, sums_bytes: bytes, sums_sha256: str) -> tuple[Path, Path]:
    _require(
        sums_name.startswith("SHA256SUMS-")
        and sums_name.endswith(".txt")
        and "/" not in sums_name
        and "\\" not in sums_name,
        "checksums_name_invalid",
    )
    directory = Path(tempfile.mkdtemp(prefix="clipper-sign-approved-", dir=str(temp_root)))
    try:
        _require_dir(directory, "temp_dir")
        target = directory / sums_name
        _create_exclusive(target, sums_bytes)
        written = target.read_bytes()
        _require(len(written) == len(sums_bytes) and contract.sha256_hex(written) == sums_sha256, "temp_checksums_mismatch")
        _require(not (directory / f"{sums_name}.sig").exists(), "temp_signature_exists")
        return directory, target
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def _bridge_argv(config: dict, sums_path: Path, sums_sha256: str, version: str) -> list[str]:
    return [
        config["runtime"]["python"],
        config["bridge"]["path"],
        "sign",
        "--blob",
        config["credential"]["path"],
        "--sums",
        str(sums_path),
        "--expected-sums-sha256",
        sums_sha256,
        "--version",
        version,
        "--repo-root",
        config["checkout"]["path"],
        "--expected-public-key",
        REVIEWED_PUBLIC_KEY,
        "--final-frozen",
    ]


def invoke_bridge(config: dict, sums_path: Path, sums_sha256: str, version: str, private_dir: Path) -> dict:
    argv = _bridge_argv(config, sums_path, sums_sha256, version)
    proc = _run(argv, cwd=private_dir, timeout=BRIDGE_TIMEOUT_SECONDS, env=_env(private_dir))
    _require(proc.returncode == 0, "bridge_refused", f"exit {proc.returncode}")
    if len(proc.stdout) > MAX_BRIDGE_OUTPUT_BYTES:
        raise Refusal("bridge_output_large")
    try:
        result = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Refusal("bridge_output_invalid") from exc
    _require(type(result) is dict, "bridge_output_invalid")
    return result


def _check_bridge_claim(result: dict, *, binding: dict) -> None:
    expected = {
        "ok": True,
        "version": binding["version"],
        "sums_name": binding["sums_name"],
        "sums_sha256": binding["sums_sha256"],
        "public_key": REVIEWED_PUBLIC_KEY,
        "signature_name": f"{binding['sums_name']}.sig",
        "signature_bytes": SIGNATURE_BYTES,
        "signature_hex_chars": 128,
        "verified": True,
    }
    for key, value in expected.items():
        _require(result.get(key) == value, f"bridge_claim_{key}")


def verify_signature(config: dict, sums_path: Path, sig_path: Path, private_dir: Path) -> dict:
    _require(sig_path.name == f"{sums_path.name}.sig", "signature_name_mismatch")
    info = _require_file(sig_path, "signature")
    _require(info.st_size == SIGNATURE_BYTES, "signature_size")
    signature = sig_path.read_bytes()
    _require(bool(SIGNATURE_RE.fullmatch(signature)), "signature_format")
    verifier = Path(config["checkout"]["path"]) / "packaging" / "sign_release.py"
    proc = _run(
        [config["runtime"]["python"], str(verifier), "verify", str(sums_path), "--public-key", REVIEWED_PUBLIC_KEY],
        cwd=private_dir,
        timeout=VERIFIER_TIMEOUT_SECONDS,
        env=_env(private_dir),
    )
    _require(proc.returncode == 0, "signature_not_verified", f"exit {proc.returncode}")
    return {
        "name": sig_path.name,
        "size": len(signature),
        "sha256": contract.sha256_hex(signature),
        "hex_chars": 128,
        "bytes": signature,
    }


def _outbox_paths(outbox_dir: Path, binding: dict) -> list[Path]:
    return [
        outbox_dir / binding["sums_name"],
        outbox_dir / f"{binding['sums_name']}.sig",
        outbox_dir / f"{binding['version']}-{binding['request_id']}.sign-result.json",
    ]


def _assert_outbox_free(outbox_dir: Path, binding: dict) -> None:
    for path in _outbox_paths(outbox_dir, binding):
        _require(not path.exists(), "outbox_conflict", path.name)


def publish(outbox_dir: Path, binding: dict, signature: dict, result: dict) -> list[Path]:
    paths = _outbox_paths(outbox_dir, binding)
    _create_exclusive(paths[0], binding["sums_bytes"])
    _create_exclusive(paths[1], signature["bytes"])
    _create_exclusive(paths[2], (json.dumps(result, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return paths


def _fresh_verification(args: argparse.Namespace) -> tuple[dict, dict]:
    collected = verify.collect(args)
    findings, report = contract.decide(
        approval=collected["approval"],
        pins=collected["pins"],
        artifact=collected["artifact"],
        obs=collected["obs"],
        attestation=collected["attestation"],
        approval_sha256=collected["approval_sha256"],
    )
    return collected, report


def execute(
    args: argparse.Namespace,
    *,
    verifier=_fresh_verification,
    git_head=_git_head,
    git_status=_git_status,
    bridge_runner=invoke_bridge,
    signature_verifier=verify_signature,
) -> dict:
    _require(bool(args.confirm_one_shot), "not_confirmed")
    _require(_is_hex64(args.request_id), "approved_request_id_invalid")
    _require(_is_hex64(args.checksums_sha256), "approved_checksums_invalid")
    repo_root = Path(args.repo_root)
    _require(repo_root.is_absolute(), "repo_root_relative")
    config, config_sha = load_config(Path(args.config), repo_root)
    facts = assert_runtime(config, repo_root, git_head=git_head, git_status=git_status)
    facts["config_sha256"] = config_sha

    stored_raw, stored, stored_sha = read_stored_zip(Path(args.request_zip), repo_root)
    collected, report = verifier(args)
    binding = bind_stored_bytes(
        stored_raw=stored_raw,
        stored=stored,
        fresh=collected,
        report=report,
        args=args,
    )
    _require(binding["zip_sha256"] == stored_sha, "stored_zip_digest_mismatch")
    _assert_not_reserved(Path(config["journal_dir"]), binding)
    _assert_outbox_free(Path(config["outbox_dir"]), binding)

    reserve(Path(config["journal_dir"]), binding, config_sha)

    private_dir = None
    try:
        private_dir, sums_path = materialize_sums(
            Path(config["temp_root"]), binding["sums_name"], binding["sums_bytes"], binding["sums_sha256"]
        )
        bridge_result = bridge_runner(config, sums_path, binding["sums_sha256"], binding["version"], private_dir)
        _check_bridge_claim(bridge_result, binding=binding)
        signature = signature_verifier(config, sums_path, private_dir / f"{binding['sums_name']}.sig", private_dir)
        _require(isinstance(bridge_result.get("signature_sha256"), str), "bridge_claim_signature_sha256")
        _require(signature.get("sha256") == bridge_result.get("signature_sha256"), "signature_digest_mismatch")
        _require(sums_path.read_bytes() == binding["sums_bytes"], "checksums_changed_while_signing")

        result = {
            "schema": SCHEMA,
            "kind": RESULT_KIND,
            "status": "signed-local",
            "repository": REPOSITORY,
            "version": binding["version"],
            "mode": binding["mode"],
            "release_tag": binding["release_tag"],
            "source_commit": binding["source_commit"],
            "run_id": binding["run_id"],
            "run_attempt": binding["run_attempt"],
            "request_id": binding["request_id"],
            "approval_sha256": binding["approval_sha256"],
            "verification_report_sha256": binding["verification_report_sha256"],
            "environment": report.get("environment"),
            "environment_proof": report.get("environment_proof"),
            "config_sha256": config_sha,
            "request_artifact": {"size": binding["zip_size"], "sha256": binding["zip_sha256"]},
            "checksums": {"name": binding["sums_name"], "size": binding["sums_size"], "sha256": binding["sums_sha256"]},
            "signature": {
                "name": signature["name"],
                "size": signature["size"],
                "sha256": signature["sha256"],
                "hex_chars": signature["hex_chars"],
            },
            "public_key": REVIEWED_PUBLIC_KEY,
            "signing_checkout_commit": facts["checkout_commit"],
            "verifier_sha256": facts["verifier_sha256"],
            "bridge_sha256": facts["bridge_sha256"],
            "dpapi_module_sha256": facts["dpapi_module_sha256"],
        }
        _assert_outbox_free(Path(config["outbox_dir"]), binding)
        publish(Path(config["outbox_dir"]), binding, signature, result)
        return result
    finally:
        if private_dir is not None:
            shutil.rmtree(private_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Explicit one-shot local signing runner (never scheduled)")
    parser.add_argument("--config", required=True, help="absolute isolated local config outside the repository")
    parser.add_argument("--repo-root", required=True, help="read-only verification checkout (distinct from the pinned signing checkout in config)")
    parser.add_argument("--approval", required=True)
    parser.add_argument("--request-zip", required=True, help="operator-carried exact request artifact zip")
    parser.add_argument("--request-id", required=True, help="approved SHA-256 of the exact request.json bytes")
    parser.add_argument("--checksums-sha256", required=True, help="approved SHA-256 of the exact signed-input checksums")
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--run-attempt", required=True, type=int)
    parser.add_argument("--workflow-path", required=True)
    parser.add_argument("--public-key", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--work-dir", default="")
    parser.add_argument("--confirm-one-shot", action="store_true")
    args = parser.parse_args(argv)

    try:
        result = execute(args)
    except Refusal as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}))
        return 2
    except contract.Refusal as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}))
        return 2
    except verify.CollectionError as exc:
        print(json.dumps({"ok": False, "error": "verification_unavailable", "detail": str(exc)[:200]}))
        return 3
    except OSError:
        print(json.dumps({"ok": False, "error": "io_error"}))
        return 3
    except Exception as exc:  # noqa: BLE001 - never print locals or paths
        print(json.dumps({"ok": False, "error": "internal_error", "detail": type(exc).__name__}))
        return 4

    print(
        json.dumps(
            {
                "ok": True,
                "status": result["status"],
                "version": result["version"],
                "request_id": result["request_id"],
                "signature_sha256": result["signature"]["sha256"],
                "outbox": "published",
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
