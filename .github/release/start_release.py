#!/usr/bin/env python3
"""One-command local driver for the single-maintainer no-key release pipeline.

The operator starts this once with the exact reviewed GitHub `main` commit,
version, mode, compact base pins and the reviewed workflow blob hashes. The
driver then:

  1. proves the local `gh` identity is the reviewed maintainer with admin or
     maintain permission on the repository, and that the pinned commit is the
     current `main` tip, the version is newer than the latest release, no tag or
     release exists yet, and both reviewed workflow files still hash to the
     supplied pins;
  2. dispatches only `release-future.yml --ref main` with a fresh 32-hex
     `dispatch_nonce` and the exact reviewed inputs;
  3. waits with a bounded deadline for the one run whose `display_title` is
     exactly `Clipper release request <nonce>`, then for it to finish
     successfully;
  4. binds the immutable request artifact by exact name, ID, API digest, size,
     run and head SHA, downloads it as data only, and proves the embedded
     `request.json`, checksum bytes and pins agree;
  5. writes one exact local approval record outside the repository using the
     verified maintainer identity and the request binding;
  6. invokes the existing local `sign_approved.py` once, which re-verifies
     everything against GitHub before any key use, and then reads only the
     detached `.sig` and its result record from the local outbox;
  7. dispatches only `release-sign-response.yml --ref main` with
     `build_run_id`, `request_sha256` and `signature_hex`, waits for the one run
     titled exactly `Clipper release response <build_run_id> <request_sha256>`,
     and requires its hosted static and packaged QA to succeed.

It deliberately cannot publish: no `release-publish.yml` dispatch, no tag,
release, secret, environment or settings mutation, no push, and no execution or
import of downloaded artifact content. It adds no token, daemon, schedule or
service. Every write is create-exclusive inside one new run directory outside
the repository; the signing key and its DPAPI blob are never opened, copied or
parsed here.

`--check` is a read-only preflight: it makes the same GitHub reads and local
shape checks, writes nothing, does not read the signing config's credential,
and dispatches nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA = 1
REPOSITORY = "hatermedia/clipper"
PRODUCER_WORKFLOW = ".github/workflows/release-future.yml"
RESPONSE_WORKFLOW = ".github/workflows/release-sign-response.yml"
REQUEST_ENVIRONMENT = "clipper-release-sign-request"
APPROVAL_KIND = "clipper-sign-request-approval"
REQUEST_KIND = "clipper-sign-request"
SIGN_RESULT_KIND = "clipper-offline-sign-result"
SIGNER_CONFIG_KIND = "clipper-offline-signer-config"
MODES = ("full-only", "compact")
ATTESTATION_BUNDLE_NAME = "request.attestation.jsonl"

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
ENVIRONMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
SIGNATURE_RE = re.compile(rb"^[0-9a-f]{128}\n$")

MAX_REQUEST_BYTES = 64 * 1024
MAX_CHECKSUMS_BYTES = 64 * 1024
MAX_ENTRY_BYTES = 4 * 1024 * 1024
MAX_ZIP_BYTES = 8 * 1024 * 1024
MAX_ZIP_FILES = 3
MAX_CONFIG_BYTES = 64 * 1024
MAX_BUNDLE_BYTES = 4 * 1024 * 1024

SIGNATURE_BYTES = 129
GH_TIMEOUT_SECONDS = 300
SIGNER_TIMEOUT_SECONDS = 1200
DEFAULT_DISCOVERY_TIMEOUT = 600.0
DEFAULT_RUN_TIMEOUT = 9000.0
DEFAULT_POLL_INTERVAL = 10.0
FILE_ATTRIBUTE_REPARSE_POINT = 0x400

REQUEST_KEYS = (
    "schema",
    "kind",
    "repository",
    "source_commit",
    "workflow_path",
    "run_id",
    "run_attempt",
    "version",
    "mode",
    "release_tag",
    "public_key",
    "plan_sha256",
    "build_report_sha256",
    "unsigned_artifact_id",
    "unsigned_artifact_digest",
    "checksums_name",
    "checksums_size",
    "checksums_sha256",
)

# The broker-side schema replaces the multi-reviewer `reviewer_logins` set with
# the one verified maintainer identity plus the run's dispatch nonce. The driver
# emits exactly these keys and nothing else.
APPROVAL_KEYS = (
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

PROFILE_KIND = "clipper-release-profile"
PROFILE_REQUIRED_KEYS = (
    "schema",
    "kind",
    "public_key",
    "maintainer",
    "producer_workflow_sha256",
    "response_workflow_sha256",
    "signer_config",
    "run_parent",
)
PROFILE_OPTIONAL_KEYS = ("runtime",)
PROFILE_RUNTIME_KEYS = ("python", "python_sha256")
PROFILE_DIR_PARTS = ("ClipperReleaseSigning", "single-maintainer", "release-profile.json")
MAX_PROFILE_BYTES = 64 * 1024


class Refusal(Exception):
    """A deterministic fail-closed refusal with a stable code."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


class GhError(Refusal):
    """A GitHub read or dispatch could not be completed."""


@dataclass(frozen=True)
class Pins:
    commit: str
    version: str
    mode: str
    public_key: str
    maintainer: str
    producer_workflow_sha256: str
    response_workflow_sha256: str
    base_version: str = ""
    base_release_tag: str = ""
    base_manifest_sha256: str = ""
    base_checksums_sha256: str = ""
    base_signature_sha256: str = ""
    base_portable_sha256: str = ""

    @property
    def release_tag(self) -> str:
        return f"v{self.version}"

    def validate(self) -> None:
        _require(bool(COMMIT_RE.fullmatch(self.commit)), "pin_bad_commit")
        _require(bool(VERSION_RE.fullmatch(self.version)), "pin_bad_version")
        _require(self.mode in MODES, "pin_bad_mode")
        _require(bool(HEX64_RE.fullmatch(self.public_key)), "pin_bad_public_key")
        _require(bool(LOGIN_RE.fullmatch(self.maintainer)), "pin_bad_maintainer")
        _require(bool(HEX64_RE.fullmatch(self.producer_workflow_sha256)), "pin_bad_producer_workflow_sha256")
        _require(bool(HEX64_RE.fullmatch(self.response_workflow_sha256)), "pin_bad_response_workflow_sha256")
        if self.mode == "compact":
            _require(bool(VERSION_RE.fullmatch(self.base_version)), "pin_bad_base_version")
            _require(self.base_release_tag == f"v{self.base_version}", "pin_bad_base_release_tag")
            for name in (
                "base_manifest_sha256",
                "base_checksums_sha256",
                "base_signature_sha256",
                "base_portable_sha256",
            ):
                _require(bool(HEX64_RE.fullmatch(getattr(self, name))), f"pin_bad_{name}")
        else:
            _require(
                not any(
                    (
                        self.base_version,
                        self.base_release_tag,
                        self.base_manifest_sha256,
                        self.base_checksums_sha256,
                        self.base_signature_sha256,
                        self.base_portable_sha256,
                    )
                ),
                "pin_base_set_for_full_only",
            )

    def build_inputs(self, nonce: str) -> dict[str, str]:
        """The exact `release-future` dispatch inputs, in workflow order."""
        return {
            "source_commit": self.commit,
            "version": self.version,
            "mode": self.mode,
            "release_tag": self.release_tag,
            "base_version": self.base_version,
            "base_release_tag": self.base_release_tag,
            "base_manifest_sha256": self.base_manifest_sha256,
            "base_checksums_sha256": self.base_checksums_sha256,
            "base_signature_sha256": self.base_signature_sha256,
            "base_portable_sha256": self.base_portable_sha256,
            "dispatch_nonce": nonce,
        }


@dataclass
class Deps:
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    poll_interval: float = DEFAULT_POLL_INTERVAL
    now_utc: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


@dataclass
class _Proc:
    returncode: int
    stdout: bytes
    stderr: bytes


def _require(condition: bool, code: str, detail: str = "") -> None:
    if not condition:
        raise Refusal(code, detail)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def version_tuple(value: object) -> tuple[int, int, int] | None:
    if not isinstance(value, str):
        return None
    match = TAG_RE.fullmatch(value.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def normalize_digest(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:") :]
    return text


def _first_line(proc: _Proc) -> str:
    raw = proc.stderr or proc.stdout or b""
    lines = raw.decode("utf-8", "replace").strip().splitlines()
    return lines[0][:200] if lines else f"exit {proc.returncode}"


def _is_not_found(proc: _Proc) -> bool:
    raw = (proc.stderr or b"") + (proc.stdout or b"")
    return b"HTTP 404" in raw or b"Not Found" in raw


def _default_gh_runner(argv: list[str]) -> _Proc:
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=GH_TIMEOUT_SECONDS, check=False)
    except FileNotFoundError as exc:
        raise GhError("gh_missing", argv[0]) from exc
    except subprocess.TimeoutExpired as exc:
        raise GhError("gh_timeout", argv[1] if len(argv) > 1 else argv[0]) from exc
    return _Proc(proc.returncode, proc.stdout or b"", proc.stderr or b"")


class Gh:
    """The only outbound surface: read-only `gh api` GETs plus two dispatches."""

    def __init__(self, runner: Callable[[list[str]], _Proc] | None = None):
        self._runner = runner or _default_gh_runner
        self.commands: list[list[str]] = []

    def _call(self, argv: list[str]) -> _Proc:
        self.commands.append(list(argv))
        return self._runner(argv)

    def _api(self, path: str, *, raw: bool, optional: bool) -> bytes | None:
        accept = "application/vnd.github.raw" if raw else "application/vnd.github+json"
        proc = self._call(["gh", "api", "--method", "GET", "--header", f"Accept: {accept}", path])
        if proc.returncode != 0:
            if optional and _is_not_found(proc):
                return None
            raise GhError("gh_api_failed", f"{path}: {_first_line(proc)}")
        return proc.stdout

    def api_json(self, path: str, *, optional: bool = False) -> dict[str, Any] | None:
        payload = self._api(path, raw=False, optional=optional)
        if payload is None:
            return None
        value = _parse_json_payload(payload, path)
        if not isinstance(value, dict):
            raise GhError("gh_api_not_object", path)
        return value

    def api_list(self, path: str, *, optional: bool = False) -> list[Any] | None:
        payload = self._api(path, raw=False, optional=optional)
        if payload is None:
            return None
        value = _parse_json_payload(payload, path)
        if not isinstance(value, list):
            raise GhError("gh_api_not_list", path)
        return value

    def api_bytes(self, path: str) -> bytes:
        payload = self._api(path, raw=True, optional=False)
        assert payload is not None
        return payload

    def contents(self, path: str, commit: str) -> bytes | None:
        import urllib.parse

        query = urllib.parse.urlencode({"ref": commit})
        return self._api(f"/repos/{REPOSITORY}/contents/{path}?{query}", raw=True, optional=True)

    def dispatch(self, workflow: str, ref: str, inputs: dict[str, str]) -> None:
        argv = ["gh", "workflow", "run", workflow, "--ref", ref]
        for key, value in inputs.items():
            _require("\n" not in value and "\r" not in value, "dispatch_input_newline", key)
            argv.extend(["-f", f"{key}={value}"])
        proc = self._call(argv)
        if proc.returncode != 0:
            raise GhError("gh_dispatch_failed", f"{workflow}: {_first_line(proc)}")


def _parse_json_payload(payload: bytes, path: str) -> Any:
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GhError("gh_api_invalid_json", path) from exc


def _lstat(path: Path, label: str) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise Refusal(f"{label}_missing") from exc
    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
        raise Refusal(f"{label}_reparse")
    return info


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _create_exclusive(path: Path, payload: bytes, *, label: str) -> None:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(path), flags, 0o600)
    except FileExistsError as exc:
        raise Refusal("state_exists", f"{label}:{path.name}") from exc
    except OSError as exc:
        raise Refusal("write_unavailable", f"{label}:{path.name}") from exc
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise Refusal("write_failed", f"{label}:{path.name}") from exc


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _run_dir_name(pins: Pins, nonce: str) -> str:
    return f"release-{pins.version}-{pins.mode}-{nonce}"


def _prepare_run_dir(work_dir: Path, repo_root: Path, pins: Pins, nonce: str) -> Path:
    _require(work_dir.is_absolute(), "work_dir_relative")
    _require(not _is_within(work_dir, repo_root), "work_dir_inside_repository")
    info = _lstat(work_dir, "work_dir")
    _require(stat.S_ISDIR(info.st_mode), "work_dir_not_directory")
    run_dir = work_dir / _run_dir_name(pins, nonce)
    _require(not run_dir.exists() and not run_dir.is_symlink(), "run_dir_exists")
    return run_dir


def _create_run_dir(run_dir: Path) -> None:
    try:
        os.mkdir(str(run_dir))
    except FileExistsError as exc:
        raise Refusal("run_dir_exists") from exc
    except OSError as exc:
        raise Refusal("write_unavailable", "run_dir") from exc


def _require_main_tip(gh: Gh, pins: Pins) -> None:
    main = gh.api_json(f"/repos/{REPOSITORY}/commits/main", optional=True)
    _require(bool(main), "source_unavailable", "main commit is not readable")
    assert main is not None
    _require(main.get("sha") == pins.commit, "source_not_main_tip", str(main.get("sha")))


def _inspect_signer_config(path: Path, repo_root: Path) -> dict[str, Any]:
    """Validate the isolated config as data. Never reads the credential blob."""
    _require(path.is_absolute(), "signer_config_relative")
    _require(not _is_within(path, repo_root), "signer_config_inside_repository")
    info = _lstat(path, "signer_config")
    _require(stat.S_ISREG(info.st_mode), "signer_config_not_regular")
    _require(0 < info.st_size <= MAX_CONFIG_BYTES, "signer_config_size")
    raw = path.read_bytes()
    value = _parse_json_payload(raw, "signer_config")
    _require(isinstance(value, dict), "signer_config_not_object")
    _require(set(value) == set(CONFIG_KEYS), "signer_config_keys")
    _require(value.get("schema") == SCHEMA and type(value.get("schema")) is int, "signer_config_schema")
    _require(value.get("kind") == SIGNER_CONFIG_KIND, "signer_config_kind")
    for key in ("temp_root", "journal_dir", "outbox_dir"):
        target = value.get(key)
        _require(isinstance(target, str) and bool(target), f"signer_config_{key}")
        target_path = Path(target)
        _require(target_path.is_absolute(), f"signer_config_{key}_relative")
        _require(not _is_within(target_path, repo_root), f"signer_config_{key}_inside_repository")
        _require(stat.S_ISDIR(_lstat(target_path, f"signer_config_{key}").st_mode), f"signer_config_{key}_not_directory")
    credential = value.get("credential")
    _require(isinstance(credential, dict) and isinstance(credential.get("path"), str), "signer_config_credential")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_runtime(path: Path, sha256: str, repo_root: Path) -> None:
    """Verify the optional pinned local interpreter. No key material involved."""
    _require(path.is_absolute(), "signer_runtime_relative")
    _require(not _is_within(path, repo_root), "signer_runtime_inside_repository")
    info = _lstat(path, "signer_runtime")
    _require(stat.S_ISREG(info.st_mode), "signer_runtime_not_regular")
    _require(info.st_size > 0, "signer_runtime_empty")
    _require(_sha256_file(path) == sha256, "signer_runtime_digest_mismatch")


def default_profile_path() -> Path | None:
    """The manager-provisioned local profile location, when it can be resolved."""
    local = os.environ.get("LOCALAPPDATA")
    if not isinstance(local, str) or not local:
        return None
    return Path(local).joinpath(*PROFILE_DIR_PARTS)


def load_profile(path: Path, repo_root: Path) -> tuple[dict[str, Any], str]:
    """Load one strict local-only defaults profile as data. Never a trust root.

    Every value is a reviewed constant that the driver re-verifies against
    GitHub and the signing config. A profile can supply defaults, never
    authority: it cannot choose the commit, version, mode, base pins or nonce.
    """
    _require(path.is_absolute(), "profile_relative")
    _require(not _is_within(path, repo_root), "profile_inside_repository")
    info = _lstat(path, "profile")
    _require(stat.S_ISREG(info.st_mode), "profile_not_regular")
    _require(0 < info.st_size <= MAX_PROFILE_BYTES, "profile_size")
    raw = path.read_bytes()
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_pairs, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise Refusal("profile_json") from exc
    _require(type(value) is dict, "profile_not_object")
    assert isinstance(value, dict)
    keys = set(value)
    _require(
        keys == set(PROFILE_REQUIRED_KEYS) or keys == set(PROFILE_REQUIRED_KEYS) | set(PROFILE_OPTIONAL_KEYS),
        "profile_keys",
        ",".join(sorted(keys ^ (set(PROFILE_REQUIRED_KEYS) | set(PROFILE_OPTIONAL_KEYS)))),
    )
    _require(type(value.get("schema")) is int and value["schema"] == SCHEMA, "profile_schema")
    _require(value.get("kind") == PROFILE_KIND, "profile_kind")
    _require(isinstance(value.get("public_key"), str) and bool(HEX64_RE.fullmatch(value["public_key"])), "profile_public_key")
    _require(isinstance(value.get("maintainer"), str) and bool(LOGIN_RE.fullmatch(value["maintainer"])), "profile_maintainer")
    for name in ("producer_workflow_sha256", "response_workflow_sha256"):
        _require(isinstance(value.get(name), str) and bool(HEX64_RE.fullmatch(value[name])), f"profile_{name}")
    for name in ("signer_config", "run_parent"):
        target = value.get(name)
        _require(isinstance(target, str) and bool(target), f"profile_{name}")
        _require(Path(target).is_absolute(), f"profile_{name}_relative")
    runtime = value.get("runtime")
    if runtime is not None:
        _require(type(runtime) is dict and set(runtime) == set(PROFILE_RUNTIME_KEYS), "profile_runtime_keys")
        assert isinstance(runtime, dict)
        _require(isinstance(runtime.get("python"), str) and Path(runtime["python"]).is_absolute(), "profile_runtime_python")
        _require(
            isinstance(runtime.get("python_sha256"), str) and bool(HEX64_RE.fullmatch(runtime["python_sha256"])),
            "profile_runtime_python_sha256",
        )
    return dict(value), sha256_hex(raw)


def _outbox_paths(outbox_dir: Path, pins: Pins, request_id: str) -> tuple[Path, Path, Path]:
    sums_name = f"SHA256SUMS-{pins.version}.txt"
    return (
        outbox_dir / sums_name,
        outbox_dir / f"{sums_name}.sig",
        outbox_dir / f"{pins.version}-{request_id}.sign-result.json",
    )


def _assert_signing_unused(config: dict[str, Any], pins: Pins) -> None:
    """Refuse before any key use when this version was already signed."""
    journal = Path(config["journal_dir"])
    marker = journal / f"version-{pins.version}.reserve"
    _require(not marker.exists(), "already_consumed", marker.name)
    outbox = Path(config["outbox_dir"])
    existing = sorted(path.name for path in outbox.glob(f"{pins.version}-*.sign-result.json"))
    _require(not existing, "already_consumed", ",".join(existing))
    _require(not (outbox / f"SHA256SUMS-{pins.version}.txt").exists(), "already_consumed", "outbox_sums")


def _zip_members(raw: bytes) -> dict[str, bytes]:
    """Read one small request zip as data. Never extracts to a path."""
    import io
    import zipfile

    _require(len(raw) <= MAX_ZIP_BYTES, "request_zip_too_large")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise Refusal("request_zip_unreadable") from exc
    with archive:
        infos = archive.infolist()
        _require(len(infos) == MAX_ZIP_FILES, "request_zip_entry_count", str(len(infos)))
        files: dict[str, bytes] = {}
        folded: set[str] = set()
        total = 0
        for info in infos:
            name = info.filename
            _require(not info.is_dir(), "request_zip_dir_entry", name)
            _require("\\" not in name and not name.startswith("/"), "request_zip_path", name)
            parts = name.split("/")
            _require(all(part not in ("", ".", "..") for part in parts), "request_zip_path", name)
            _require(not re.match(r"^[A-Za-z]:", name), "request_zip_path", name)
            _require(not (info.flag_bits & 0x1), "request_zip_encrypted", name)
            _require(((info.external_attr >> 16) & 0o170000) != 0o120000, "request_zip_path", name)
            _require(name.casefold() not in folded, "request_zip_duplicate", name)
            folded.add(name.casefold())
            _require(0 <= info.file_size <= MAX_ENTRY_BYTES, "request_zip_entry_too_large", name)
            total += info.file_size
            _require(total <= MAX_ZIP_BYTES, "request_zip_total_too_large")
            try:
                data = archive.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
                raise Refusal("request_zip_unreadable", name) from exc
            _require(len(data) == info.file_size, "request_zip_entry_size", name)
            files[name] = data
    return files


def _strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key {key!r}")
        value[key] = item
    return value


def _reject_constant(_value: str) -> None:
    raise ValueError("JSON must not contain NaN or Infinity")


def parse_request(raw: bytes) -> dict[str, Any]:
    """Strictly validate the producer request as data. `sign_approved` re-checks it."""
    _require(0 < len(raw) <= MAX_REQUEST_BYTES, "request_size")
    _require(not raw.startswith(b"\xef\xbb\xbf"), "request_bom")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Refusal("request_encoding") from exc
    try:
        value = json.loads(text, object_pairs_hook=_strict_pairs, parse_constant=_reject_constant)
    except ValueError as exc:
        raise Refusal("request_json") from exc
    _require(type(value) is dict, "request_not_object")
    _require(set(value) == set(REQUEST_KEYS), "request_keys")
    assert isinstance(value, dict)
    _require(type(value["schema"]) is int and value["schema"] == SCHEMA, "request_bad_schema")
    _require(value["kind"] == REQUEST_KIND, "request_bad_kind")
    _require(value["repository"] == REPOSITORY, "request_bad_repository")
    _require(isinstance(value["source_commit"], str) and bool(COMMIT_RE.fullmatch(value["source_commit"])), "request_bad_source_commit")
    _require(value["workflow_path"] == PRODUCER_WORKFLOW, "request_bad_workflow_path")
    _require(type(value["run_id"]) is int and value["run_id"] > 0, "request_bad_run_id")
    _require(type(value["run_attempt"]) is int and value["run_attempt"] == 1, "request_bad_run_attempt")
    _require(isinstance(value["version"], str) and bool(VERSION_RE.fullmatch(value["version"])), "request_bad_version")
    _require(value["mode"] in MODES, "request_bad_mode")
    _require(value["release_tag"] == f"v{value['version']}", "request_bad_release_tag")
    _require(isinstance(value["public_key"], str) and bool(HEX64_RE.fullmatch(value["public_key"])), "request_bad_public_key")
    for name in ("plan_sha256", "build_report_sha256", "unsigned_artifact_digest", "checksums_sha256"):
        _require(isinstance(value[name], str) and bool(HEX64_RE.fullmatch(value[name])), f"request_bad_{name}")
    _require(type(value["unsigned_artifact_id"]) is int and value["unsigned_artifact_id"] > 0, "request_bad_unsigned_artifact_id")
    _require(value["checksums_name"] == f"SHA256SUMS-{value['version']}.txt", "request_bad_checksums_name")
    _require(
        type(value["checksums_size"]) is int and 0 < value["checksums_size"] <= MAX_CHECKSUMS_BYTES,
        "request_bad_checksums_size",
    )
    return dict(value)


def _bind_request(request: dict[str, Any], pins: Pins, run_id: int) -> dict[str, Any]:
    _require(request["source_commit"] == pins.commit, "request_source_mismatch")
    _require(request["run_id"] == run_id, "request_run_mismatch")
    _require(request["version"] == pins.version, "request_version_mismatch")
    _require(request["mode"] == pins.mode, "request_mode_mismatch")
    _require(request["release_tag"] == pins.release_tag, "request_release_tag_mismatch")
    _require(request["public_key"] == pins.public_key, "request_public_key_mismatch")
    return request


def build_approval(
    *,
    pins: Pins,
    request: dict[str, Any],
    request_id: str,
    nonce: str,
    approved_at_utc: str,
) -> dict[str, Any]:
    approval = {
        "schema": SCHEMA,
        "kind": APPROVAL_KIND,
        "decision": "approve",
        "repository": REPOSITORY,
        "source_commit": pins.commit,
        "workflow_path": PRODUCER_WORKFLOW,
        "workflow_sha256": pins.producer_workflow_sha256,
        "run_id": request["run_id"],
        "run_attempt": 1,
        "version": request["version"],
        "mode": request["mode"],
        "release_tag": request["release_tag"],
        "public_key": request["public_key"],
        "environment_name": REQUEST_ENVIRONMENT,
        "maintainer_login": pins.maintainer,
        "dispatch_nonce": nonce,
        "request_id": request_id,
        "checksums_sha256": request["checksums_sha256"],
        "unsigned_artifact_id": request["unsigned_artifact_id"],
        "unsigned_artifact_digest": request["unsigned_artifact_digest"],
        "approved_by": pins.maintainer,
        "approved_at_utc": approved_at_utc,
    }
    _require(tuple(approval.keys()) == APPROVAL_KEYS, "approval_keys_drift")
    _require(bool(ENVIRONMENT_RE.fullmatch(approval["environment_name"])), "approval_environment")
    _require(bool(HEX32_RE.fullmatch(approval["dispatch_nonce"])), "approval_nonce")
    return approval


def _utc_stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _producer_title(nonce: str) -> str:
    return f"Clipper release request {nonce}"


def _response_title(build_run_id: int, request_id: str) -> str:
    return f"Clipper release response {build_run_id} {request_id}"


def _workflow_runs(gh: Gh, workflow: str) -> list[dict[str, Any]]:
    path = (
        f"/repos/{REPOSITORY}/actions/workflows/{workflow.rsplit('/', 1)[-1]}/runs"
        "?event=workflow_dispatch&per_page=100"
    )
    payload = gh.api_json(path)
    assert payload is not None
    runs = payload.get("workflow_runs")
    runs = runs if isinstance(runs, list) else []
    total = payload.get("total_count")
    _require(not (isinstance(total, int) and total > 100), "workflow_runs_truncated", workflow)
    return [run for run in runs if isinstance(run, dict)]


def _matching_runs(runs: list[dict[str, Any]], *, title: str, path: str, commit: str) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for run in runs:
        if run.get("path") != path or run.get("head_sha") != commit or run.get("event") != "workflow_dispatch":
            continue
        display_title = run.get("display_title")
        _require(isinstance(display_title, str), "run_display_title_missing", str(run.get("id")))
        _require(run.get("head_branch") == "main", "run_head_branch_not_main", str(run.get("id")))
        if display_title == title:
            matched.append(run)
    _require(len(matched) <= 1, "ambiguous_run", title)
    return matched


def _wait_for_run(
    gh: Gh,
    deps: Deps,
    *,
    workflow: str,
    title: str,
    commit: str,
    timeout: float,
) -> dict[str, Any]:
    deadline = deps.clock() + timeout
    while True:
        matched = _matching_runs(_workflow_runs(gh, workflow), title=title, path=workflow, commit=commit)
        if matched:
            return matched[0]
        _require(deps.clock() < deadline, "run_discovery_timeout", title)
        deps.sleep(deps.poll_interval)


def _login_of(value: object) -> str:
    if isinstance(value, dict):
        login = value.get("login")
        if isinstance(login, str):
            return login.lower()
    return ""


def _verify_run_identity(run: dict[str, Any], *, title: str, workflow: str, commit: str, maintainer: str) -> dict[str, Any]:
    _require(isinstance(run.get("id"), int), "run_bad_id")
    _require(run.get("path") == workflow, "run_path_mismatch", str(run.get("path")))
    _require(run.get("event") == "workflow_dispatch", "run_not_dispatch")
    _require(run.get("head_branch") == "main", "run_head_branch_not_main")
    head_sha = run.get("head_sha")
    _require(isinstance(head_sha, str) and bool(COMMIT_RE.fullmatch(head_sha)), "run_head_sha_shape", str(head_sha))
    _require(head_sha == commit, "run_head_sha_mismatch", str(head_sha))
    _require(run.get("display_title") == title, "run_title_mismatch", str(run.get("display_title")))
    _require(run.get("run_attempt") == 1, "run_rerun_detected", str(run.get("run_attempt")))
    _require(not run.get("previous_attempt_url"), "run_rerun_detected", "previous_attempt_url")
    _require(_login_of(run.get("actor")) == maintainer.lower(), "run_actor_mismatch", _login_of(run.get("actor")))
    _require(
        _login_of(run.get("triggering_actor")) == maintainer.lower(),
        "run_triggering_actor_mismatch",
        _login_of(run.get("triggering_actor")),
    )
    repository = run.get("repository") if isinstance(run.get("repository"), dict) else {}
    _require(repository.get("full_name") == REPOSITORY, "run_repository_mismatch")
    return run


def _wait_completed(
    gh: Gh,
    deps: Deps,
    *,
    run_id: int,
    title: str,
    workflow: str,
    commit: str,
    timeout: float,
    what: str,
    maintainer: str,
) -> dict[str, Any]:
    deadline = deps.clock() + timeout
    while True:
        run = gh.api_json(f"/repos/{REPOSITORY}/actions/runs/{run_id}", optional=True)
        _require(bool(run), "run_unavailable", str(run_id))
        assert run is not None
        _verify_run_identity(run, title=title, workflow=workflow, commit=commit, maintainer=maintainer)
        status = run.get("status")
        _require(isinstance(status, str), "run_status_missing")
        _require(
            status in {"queued", "in_progress", "waiting", "pending", "requested", "completed"},
            "run_status_unknown",
            str(status),
        )
        if status == "completed":
            _require(run.get("conclusion") == "success", f"{what}_not_success", str(run.get("conclusion")))
            return run
        _require(deps.clock() < deadline, f"{what}_timeout", str(run_id))
        deps.sleep(deps.poll_interval)


def _request_artifact(
    gh: Gh,
    deps: Deps,
    *,
    run_id: int,
    commit: str,
    timeout: float,
) -> dict[str, Any]:
    name = f"clipper-sign-request-{run_id}-1"
    deadline = deps.clock() + timeout
    while True:
        payload = gh.api_json(f"/repos/{REPOSITORY}/actions/runs/{run_id}/artifacts?per_page=100")
        assert payload is not None
        artifacts = payload.get("artifacts")
        artifacts = artifacts if isinstance(artifacts, list) else []
        matches = [item for item in artifacts if isinstance(item, dict) and item.get("name") == name]
        _require(len(matches) <= 1, "request_artifact_ambiguous", name)
        if matches:
            record = matches[0]
            _require(record.get("expired") is False, "request_artifact_expired")
            _require(isinstance(record.get("id"), int) and record["id"] > 0, "request_artifact_id")
            digest = normalize_digest(record.get("digest"))
            _require(bool(HEX64_RE.fullmatch(digest)), "request_artifact_digest_missing")
            size = record.get("size_in_bytes")
            _require(type(size) is int and 0 < size <= MAX_ZIP_BYTES, "request_artifact_size", str(size))
            workflow_run = record.get("workflow_run") if isinstance(record.get("workflow_run"), dict) else {}
            _require(workflow_run.get("id") == run_id, "request_artifact_run_mismatch")
            _require(workflow_run.get("head_sha") == commit, "request_artifact_head_mismatch")
            return record
        _require(deps.clock() < deadline, "request_artifact_timeout", name)
        deps.sleep(deps.poll_interval)


def _fetch_request_zip(gh: Gh, record: dict[str, Any]) -> bytes:
    raw = gh.api_bytes(f"/repos/{REPOSITORY}/actions/artifacts/{record['id']}/zip")
    _require(0 < len(raw) <= MAX_ZIP_BYTES, "request_zip_size")
    _require(len(raw) == record.get("size_in_bytes"), "request_zip_size_mismatch")
    _require(sha256_hex(raw) == normalize_digest(record.get("digest")), "request_zip_digest_mismatch")
    return raw


def _read_signature(
    outbox_dir: Path,
    pins: Pins,
    request: dict[str, Any],
    request_id: str,
    approval_sha256: str,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Read only the detached signature and its local result record. Never a key."""
    sums_path, sig_path, result_path = _outbox_paths(outbox_dir, pins, request_id)
    _require(sums_path.exists(), "signer_outbox_sums_missing")
    _require(sig_path.exists(), "signer_outbox_signature_missing")
    _require(result_path.exists(), "signer_outbox_result_missing")
    sums_bytes = sums_path.read_bytes()
    _require(len(sums_bytes) == request["checksums_size"], "signer_sums_size_changed")
    _require(sha256_hex(sums_bytes) == request["checksums_sha256"], "signer_sums_changed")
    signature = sig_path.read_bytes()
    _require(len(signature) == SIGNATURE_BYTES, "signature_size")
    _require(bool(SIGNATURE_RE.fullmatch(signature)), "signature_format")
    result = _parse_json_payload(result_path.read_bytes(), "sign_result")
    _require(isinstance(result, dict), "sign_result_not_object")
    _require(result.get("kind") == SIGN_RESULT_KIND and result.get("status") == "signed-local", "sign_result_kind")
    _require(result.get("version") == pins.version, "sign_result_version")
    _require(result.get("mode") == pins.mode, "sign_result_mode")
    _require(result.get("release_tag") == pins.release_tag, "sign_result_release_tag")
    _require(result.get("source_commit") == pins.commit, "sign_result_source")
    _require(result.get("request_id") == request_id, "sign_result_request_id")
    _require(result.get("approval_sha256") == approval_sha256, "sign_result_approval")
    _require(result.get("public_key") == pins.public_key, "sign_result_public_key")
    checksums = result.get("checksums") if isinstance(result.get("checksums"), dict) else {}
    _require(checksums.get("name") == sums_path.name, "sign_result_sums_name")
    _require(checksums.get("size") == len(sums_bytes), "sign_result_sums_size")
    signature_info = result.get("signature") if isinstance(result.get("signature"), dict) else {}
    _require(signature_info.get("name") == sig_path.name, "sign_result_signature_name")
    _require(signature_info.get("size") == SIGNATURE_BYTES, "sign_result_signature_size")
    _require(signature_info.get("hex_chars") == 128, "sign_result_signature_hex_chars")
    _require(signature_info.get("sha256") == sha256_hex(signature), "sign_result_signature_digest")
    request_artifact = result.get("request_artifact") if isinstance(result.get("request_artifact"), dict) else {}
    return result, signature.decode("ascii").strip(), request_artifact


def _default_signer_runner(argv: list[str], *, cwd: Path) -> _Proc:
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, timeout=SIGNER_TIMEOUT_SECONDS, check=False)
    except FileNotFoundError as exc:
        raise Refusal("signer_python_missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise Refusal("signer_timeout") from exc
    return _Proc(proc.returncode, proc.stdout or b"", proc.stderr or b"")


def _run_signer(
    *,
    runner: Callable[..., _Proc],
    python: str,
    script: Path,
    config: Path,
    repo_root: Path,
    approval: Path,
    request_zip: Path,
    request: dict[str, Any],
    request_id: str,
    pins: Pins,
    work_dir: Path,
) -> dict[str, Any]:
    _require(script.is_file(), "signer_script_missing", script.name)
    argv = [
        python,
        str(script),
        "--config",
        str(config),
        "--repo-root",
        str(repo_root),
        "--approval",
        str(approval),
        "--request-zip",
        str(request_zip),
        "--request-id",
        request_id,
        "--checksums-sha256",
        request["checksums_sha256"],
        "--source-commit",
        pins.commit,
        "--version",
        pins.version,
        "--run-id",
        str(request["run_id"]),
        "--run-attempt",
        "1",
        "--workflow-path",
        PRODUCER_WORKFLOW,
        "--public-key",
        pins.public_key,
        "--environment",
        REQUEST_ENVIRONMENT,
        "--work-dir",
        str(work_dir),
        "--confirm-one-shot",
    ]
    proc = runner(argv, cwd=work_dir)
    payload: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            parsed = _parse_json_payload(proc.stdout, "signer_stdout")
        except GhError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
    if proc.returncode != 0:
        raise Refusal("signer_refused", str(payload.get("error") or f"exit {proc.returncode}"))
    _require(payload.get("ok") is True, "signer_output_invalid")
    _require(payload.get("status") == "signed-local", "signer_status")
    _require(payload.get("version") == pins.version, "signer_version")
    _require(payload.get("request_id") == request_id, "signer_request_id")
    _require(bool(HEX64_RE.fullmatch(str(payload.get("signature_sha256") or ""))), "signer_signature_sha256")
    return payload


def _response_dispatch_inputs(build_run_id: int, request_id: str, signature_hex: str) -> dict[str, str]:
    _require(bool(HEX64_RE.fullmatch(request_id)), "response_request_id_invalid")
    _require(bool(re.fullmatch(r"[0-9a-f]{128}", signature_hex)), "response_signature_invalid")
    return {"build_run_id": str(build_run_id), "request_sha256": request_id, "signature_hex": signature_hex}


def _signed_artifacts(gh: Gh, run_id: int) -> list[dict[str, Any]]:
    payload = gh.api_json(f"/repos/{REPOSITORY}/actions/runs/{run_id}/artifacts?per_page=100")
    assert payload is not None
    artifacts = payload.get("artifacts")
    return [item for item in artifacts if isinstance(item, dict)] if isinstance(artifacts, list) else []


def _require_response_artifacts(
    gh: Gh,
    deps: Deps,
    pins: Pins,
    build_run_id: int,
    response_run_id: int,
    timeout: float,
) -> list[dict[str, Any]]:
    expected = [
        f"clipper-{pins.version}-{pins.mode}-signed",
        f"clipper-{pins.version}-{pins.mode}-qa",
        f"clipper-{pins.version}-{pins.mode}-qa-packaged",
        f"clipper-sign-response-{build_run_id}-1",
    ]
    deadline = deps.clock() + timeout
    while True:
        artifacts = _signed_artifacts(gh, response_run_id)
        by_name: dict[str, list[dict[str, Any]]] = {}
        for artifact in artifacts:
            name = artifact.get("name")
            if isinstance(name, str):
                by_name.setdefault(name, []).append(artifact)
        if all(len(by_name.get(name, [])) == 1 for name in expected):
            break
        _require(deps.clock() < deadline, "response_artifact_timeout", f"run {response_run_id}")
        deps.sleep(deps.poll_interval)
    verified = []
    for name in expected:
        matches = by_name.get(name, [])
        _require(len(matches) == 1, "response_artifact_missing" if not matches else "response_artifact_ambiguous", name)
        artifact = matches[0]
        _require(artifact.get("expired") is False, "response_artifact_expired", name)
        workflow_run = artifact.get("workflow_run") if isinstance(artifact.get("workflow_run"), dict) else {}
        _require(workflow_run.get("id") == response_run_id, "response_artifact_run_mismatch", name)
        _require(workflow_run.get("head_sha") == pins.commit, "response_artifact_head_mismatch", name)
        verified.append({"name": name, "id": artifact.get("id"), "digest": normalize_digest(artifact.get("digest"))})
    return verified


def preflight(
    *,
    gh: Gh,
    pins: Pins,
    work_dir: Path,
    repo_root: Path,
    signer_config: Path | None,
    dispatch_nonce: str | None,
    runtime_pin: dict[str, str] | None = None,
) -> dict[str, Any]:
    pins.validate()
    checks: list[str] = ["pins"]

    user = gh.api_json("/user")
    _require(bool(user), "actor_unavailable")
    assert user is not None
    actor = user.get("login")
    _require(isinstance(actor, str) and bool(LOGIN_RE.fullmatch(actor)), "actor_invalid")
    _require(actor.lower() == pins.maintainer.lower(), "actor_not_maintainer", str(actor))
    checks.append("gh_actor")

    repo = gh.api_json(f"/repos/{REPOSITORY}")
    _require(bool(repo), "repository_unavailable")
    assert repo is not None
    _require(repo.get("full_name") == REPOSITORY, "repository_mismatch")
    permissions = repo.get("permissions") if isinstance(repo.get("permissions"), dict) else {}
    _require(permissions.get("admin") is True or permissions.get("maintain") is True, "actor_not_repository_maintainer")
    checks.append("repository_permission")

    variable = gh.api_json(f"/repos/{REPOSITORY}/actions/variables/CLIPPER_RELEASE_MAINTAINER", optional=True)
    _require(bool(variable), "workflow_maintainer_variable_missing")
    assert variable is not None
    configured = variable.get("value")
    _require(
        isinstance(configured, str) and configured.lower() == pins.maintainer.lower(),
        "workflow_maintainer_variable_mismatch",
        str(configured),
    )
    checks.append("workflow_maintainer_variable")

    _require_main_tip(gh, pins)
    checks.append("source_is_main_tip")

    producer_blob = gh.contents(PRODUCER_WORKFLOW, pins.commit)
    _require(producer_blob is not None, "producer_workflow_missing")
    assert producer_blob is not None
    _require(sha256_hex(producer_blob) == pins.producer_workflow_sha256, "producer_workflow_digest_mismatch")
    _require(b"dispatch_nonce" in producer_blob, "producer_workflow_nonce_input_missing")
    checks.append("producer_workflow_pin")

    response_blob = gh.contents(RESPONSE_WORKFLOW, pins.commit)
    _require(response_blob is not None, "response_workflow_missing")
    assert response_blob is not None
    _require(sha256_hex(response_blob) == pins.response_workflow_sha256, "response_workflow_digest_mismatch")
    checks.append("response_workflow_pin")

    init_blob = gh.contents("src/clipper/__init__.py", pins.commit)
    _require(init_blob is not None, "source_version_file_missing")
    assert init_blob is not None
    init_match = re.search(r'(?m)^__version__ = "([^"]+)"\s*$', init_blob.decode("utf-8", "replace"))
    _require(init_match is not None, "source_version_file_unparseable")
    assert init_match is not None
    _require(init_match.group(1) == pins.version, "source_version_mismatch", init_match.group(1))

    pyproject_blob = gh.contents("pyproject.toml", pins.commit)
    _require(pyproject_blob is not None, "source_pyproject_missing")
    assert pyproject_blob is not None
    pyproject_match = re.search(r'(?m)^version = "([^"]+)"\s*$', pyproject_blob.decode("utf-8", "replace"))
    _require(pyproject_match is not None, "source_pyproject_unparseable")
    assert pyproject_match is not None
    _require(pyproject_match.group(1) == pins.version, "source_pyproject_version_mismatch", pyproject_match.group(1))

    notes = gh.contents(f"docs/RELEASE_NOTES_v{pins.version}.md", pins.commit)
    if notes is None:
        notes = gh.contents(f"docs/RELEASE_NOTES_{pins.version}.md", pins.commit)
    _require(notes is not None, "release_notes_missing")

    update_blob = gh.contents("src/clipper/update.py", pins.commit)
    _require(update_blob is not None, "source_key_file_missing")
    assert update_blob is not None
    key_block = re.search(
        r"(?s)UPDATE_PUBLIC_KEYS[^=]*=\s*\((.*?)\)\s*\r?\n",
        update_blob.decode("utf-8", "replace"),
    )
    _require(key_block is not None, "source_key_file_unparseable")
    assert key_block is not None
    keys = [value.lower() for value in re.findall(r'"([0-9a-fA-F]{64})"', key_block.group(1))]
    _require(len(keys) == 1, "source_key_set_not_single")
    _require(keys[0] == pins.public_key, "source_public_key_mismatch")
    checks.append("source_version_pin")

    latest = gh.api_json(f"/repos/{REPOSITORY}/releases/latest", optional=True)
    _require(bool(latest), "latest_release_unavailable")
    assert latest is not None
    latest_version = version_tuple(latest.get("tag_name"))
    requested = version_tuple(pins.version)
    _require(latest_version is not None, "latest_release_unparseable", str(latest.get("tag_name")))
    _require(requested is not None and latest_version is not None and requested > latest_version, "version_not_newer", pins.version)
    checks.append("version_newer")

    tag = gh.api_json(f"/repos/{REPOSITORY}/git/ref/tags/{pins.release_tag}", optional=True)
    _require(tag is None, "tag_exists", pins.release_tag)
    release = gh.api_json(f"/repos/{REPOSITORY}/releases/tags/{pins.release_tag}", optional=True)
    _require(release is None, "release_exists", pins.release_tag)
    checks.append("tag_and_release_absent")

    if dispatch_nonce is not None:
        _require(bool(HEX32_RE.fullmatch(dispatch_nonce)), "nonce_invalid", dispatch_nonce)
        existing = _matching_runs(
            _workflow_runs(gh, PRODUCER_WORKFLOW),
            title=_producer_title(dispatch_nonce),
            path=PRODUCER_WORKFLOW,
            commit=pins.commit,
        )
        _require(not existing, "nonce_already_dispatched", dispatch_nonce)
        checks.append("nonce_unused")

    _prepare_run_dir(work_dir, repo_root, pins, dispatch_nonce or "0" * 32)
    checks.append("run_dir_free")

    config = None
    if signer_config is not None:
        config = _inspect_signer_config(signer_config, repo_root)
        _assert_signing_unused(config, pins)
        checks.append("signer_config")
    if runtime_pin is not None:
        _verify_runtime(Path(runtime_pin["python"]), runtime_pin["python_sha256"], repo_root)
        checks.append("signer_runtime")
    return {"checks": checks, "config": config}


def _dispatch_and_wait(
    *,
    gh: Gh,
    deps: Deps,
    pins: Pins,
    workflow: str,
    title: str,
    inputs: dict[str, str],
    dispatch_timeout: float,
    run_timeout: float,
    what: str,
) -> dict[str, Any]:
    _require_main_tip(gh, pins)
    gh.dispatch(workflow, "main", inputs)
    run = _wait_for_run(gh, deps, workflow=workflow, title=title, commit=pins.commit, timeout=dispatch_timeout)
    run_id = run["id"]
    detail = _wait_completed(
        gh,
        deps,
        run_id=run_id,
        title=title,
        workflow=workflow,
        commit=pins.commit,
        timeout=run_timeout,
        what=what,
        maintainer=pins.maintainer,
    )
    return detail


def execute(
    *,
    gh: Gh,
    deps: Deps,
    pins: Pins,
    work_dir: Path,
    repo_root: Path,
    signer_config: Path,
    signer_python: str,
    signer_script: Path,
    signer_runner: Callable[..., _Proc],
    dispatch_nonce: str,
    dispatch_timeout: float,
    run_timeout: float,
    runtime_pin: dict[str, str] | None = None,
    profile_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prepared = preflight(
        gh=gh,
        pins=pins,
        work_dir=work_dir,
        repo_root=repo_root,
        signer_config=signer_config,
        dispatch_nonce=dispatch_nonce,
        runtime_pin=runtime_pin,
    )
    config = prepared["config"]
    assert isinstance(config, dict)

    run_dir = _prepare_run_dir(work_dir, repo_root, pins, dispatch_nonce)
    _create_run_dir(run_dir)
    state: dict[str, Any] = {
        "schema": SCHEMA,
        "kind": "clipper-local-release-run",
        "status": "started",
        "repository": REPOSITORY,
        "source_commit": pins.commit,
        "version": pins.version,
        "mode": pins.mode,
        "release_tag": pins.release_tag,
        "dispatch_nonce": dispatch_nonce,
        "started_at_utc": _utc_stamp(deps.now_utc()),
        "checks": prepared["checks"],
        "profile": profile_meta,
    }

    def fail(exc: Exception) -> None:
        code = exc.code if isinstance(exc, Refusal) else "internal_error"
        detail = exc.detail if isinstance(exc, Refusal) else type(exc).__name__
        record = dict(state)
        record.update({"status": "refused", "error": code, "error_detail": detail, "failed_at_utc": _utc_stamp(deps.now_utc())})
        try:
            _create_exclusive(run_dir / "failure.json", _json_bytes(record), label="failure")
        except (Refusal, OSError):
            pass

    try:
        build_inputs = pins.build_inputs(dispatch_nonce)
        _create_exclusive(run_dir / "dispatch-build.json", _json_bytes(build_inputs), label="dispatch_build")
        build = _dispatch_and_wait(
            gh=gh,
            deps=deps,
            pins=pins,
            workflow=PRODUCER_WORKFLOW,
            title=_producer_title(dispatch_nonce),
            inputs=build_inputs,
            dispatch_timeout=dispatch_timeout,
            run_timeout=run_timeout,
            what="build",
        )
        build_run_id = int(build["id"])
        state.update({"status": "build_succeeded", "build_run_id": build_run_id})

        artifact = _request_artifact(gh, deps, run_id=build_run_id, commit=pins.commit, timeout=dispatch_timeout)
        raw_zip = _fetch_request_zip(gh, artifact)
        members = _zip_members(raw_zip)
        request_bytes = members.get("request.json")
        _require(isinstance(request_bytes, (bytes, bytearray)), "request_zip_missing_request")
        assert isinstance(request_bytes, bytes)
        request = parse_request(request_bytes)
        _bind_request(request, pins, build_run_id)

        sums_name = request["checksums_name"]
        sums_bytes = members.get(sums_name)
        _require(isinstance(sums_bytes, (bytes, bytearray)), "request_zip_missing_checksums")
        assert isinstance(sums_bytes, bytes)
        _require(len(sums_bytes) == request["checksums_size"], "request_zip_checksums_size")
        _require(sha256_hex(sums_bytes) == request["checksums_sha256"], "request_zip_checksums_digest")
        _require(members.get(ATTESTATION_BUNDLE_NAME) is not None, "request_zip_missing_attestation")
        _require(len(members[ATTESTATION_BUNDLE_NAME]) <= MAX_BUNDLE_BYTES, "request_bundle_too_large")
        request_id = sha256_hex(request_bytes)

        request_zip_path = run_dir / "request.zip"
        _create_exclusive(request_zip_path, raw_zip, label="request_zip")
        _require(request_zip_path.read_bytes() == raw_zip, "request_zip_changed")

        approval = build_approval(
            pins=pins,
            request=request,
            request_id=request_id,
            nonce=dispatch_nonce,
            approved_at_utc=_utc_stamp(deps.now_utc()),
        )
        approval_path = run_dir / "approval.json"
        approval_bytes = _json_bytes(approval)
        _create_exclusive(approval_path, approval_bytes, label="approval")
        approval_sha256 = sha256_hex(approval_bytes)
        state.update(
            {
                "status": "approval_written",
                "request_id": request_id,
                "request_artifact": {"id": artifact["id"], "digest": normalize_digest(artifact.get("digest"))},
                "approval_sha256": approval_sha256,
            }
        )

        _require_main_tip(gh, pins)
        verify_work = run_dir / "verify"
        try:
            os.mkdir(str(verify_work))
        except OSError as exc:
            raise Refusal("write_unavailable", "verify_dir") from exc
        _assert_signing_unused(config, pins)
        signer_payload = _run_signer(
            runner=signer_runner,
            python=signer_python,
            script=signer_script,
            config=signer_config,
            repo_root=repo_root,
            approval=approval_path,
            request_zip=request_zip_path,
            request=request,
            request_id=request_id,
            pins=pins,
            work_dir=verify_work,
        )
        state.update({"status": "signed_local", "signer_signature_sha256": signer_payload["signature_sha256"]})

        result, signature_hex, request_artifact_record = _read_signature(
            Path(config["outbox_dir"]),
            pins,
            request,
            request_id,
            approval_sha256,
        )
        _require(signer_payload["signature_sha256"] == (result.get("signature") or {}).get("sha256"), "signer_result_drift")
        _require(request_artifact_record.get("sha256") == normalize_digest(artifact.get("digest")), "signer_request_artifact_drift")
        _require(request_artifact_record.get("size") == len(raw_zip), "signer_request_artifact_size_drift")
        _require(result.get("checksums", {}).get("sha256") == request["checksums_sha256"], "signer_checksums_drift")

        response_inputs = _response_dispatch_inputs(build_run_id, request_id, signature_hex)
        response_title = _response_title(build_run_id, request_id)
        existing_response = _matching_runs(
            _workflow_runs(gh, RESPONSE_WORKFLOW),
            title=response_title,
            path=RESPONSE_WORKFLOW,
            commit=pins.commit,
        )
        _require(not existing_response, "response_already_dispatched", response_title)
        _create_exclusive(run_dir / "dispatch-response.json", _json_bytes(response_inputs), label="dispatch_response")
        response = _dispatch_and_wait(
            gh=gh,
            deps=deps,
            pins=pins,
            workflow=RESPONSE_WORKFLOW,
            title=response_title,
            inputs=response_inputs,
            dispatch_timeout=dispatch_timeout,
            run_timeout=run_timeout,
            what="response",
        )
        response_run_id = int(response["id"])
        state.update({"status": "response_succeeded", "response_run_id": response_run_id})

        artifacts = _require_response_artifacts(gh, deps, pins, build_run_id, response_run_id, dispatch_timeout)
        record = dict(state)
        record.update(
            {
                "status": "signed-hosted-qa-success",
                "signature": {"hex_chars": len(signature_hex), "sha256": result["signature"]["sha256"]},
                "request_id": request_id,
                "build_run_id": build_run_id,
                "response_run_id": response_run_id,
                "workflow": {"path": PRODUCER_WORKFLOW, "sha256": pins.producer_workflow_sha256},
                "response_workflow": {"path": RESPONSE_WORKFLOW, "sha256": pins.response_workflow_sha256},
                "environment": REQUEST_ENVIRONMENT,
                "artifacts": artifacts,
                "completed_at_utc": _utc_stamp(deps.now_utc()),
                "publish_dispatched": False,
            }
        )
        _create_exclusive(run_dir / "release-run.json", _json_bytes(record), label="release_run")
        return record
    except Exception as exc:
        fail(exc)
        raise


def build_pins(args: argparse.Namespace) -> Pins:
    return Pins(
        commit=args.commit,
        version=args.version,
        mode=args.mode,
        public_key=args.public_key,
        maintainer=args.maintainer,
        producer_workflow_sha256=args.producer_workflow_sha256,
        response_workflow_sha256=args.response_workflow_sha256,
        base_version=args.base_version,
        base_release_tag=args.base_release_tag,
        base_manifest_sha256=args.base_manifest_sha256,
        base_checksums_sha256=args.base_checksums_sha256,
        base_signature_sha256=args.base_signature_sha256,
        base_portable_sha256=args.base_portable_sha256,
    )


@dataclass(frozen=True)
class Settings:
    pins: Pins
    work_dir: Path
    signer_config: Path | None
    signer_python: str
    runtime_pin: dict[str, str] | None
    profile_meta: dict[str, Any] | None


def _select(cli_value: str, key: str, profile: dict[str, Any] | None, profile_key: str, *, code: str) -> str:
    """Merge one profile default. A CLI value and a profile value never coexist."""
    if cli_value:
        _require(not (profile and profile_key in profile), "profile_cli_conflict", key)
        return cli_value
    if profile and profile_key in profile:
        return str(profile[profile_key])
    _require(False, code, key)
    return ""


def _select_optional(cli_value: str, key: str, profile: dict[str, Any] | None, profile_key: str) -> str:
    if cli_value:
        _require(not (profile and profile_key in profile), "profile_cli_conflict", key)
        return cli_value
    if profile and profile_key in profile:
        return str(profile[profile_key])
    return ""


def resolve_settings(args: argparse.Namespace, repo_root: Path) -> Settings:
    """Merge local profile defaults with explicit CLI pins, refusing any overlap."""
    profile_path: Path | None = None
    if args.profile:
        _require(not args.no_profile, "profile_flag_conflict", "--profile with --no-profile")
        profile_path = Path(args.profile)
        _require(profile_path.exists(), "profile_missing", args.profile)
    elif not args.no_profile:
        candidate = default_profile_path()
        if candidate is not None and candidate.exists():
            profile_path = candidate

    profile: dict[str, Any] | None = None
    profile_sha: str | None = None
    if profile_path is not None:
        profile, profile_sha = load_profile(profile_path, repo_root)

    public_key = _select(args.public_key, "public_key", profile, "public_key", code="missing_public_key")
    maintainer = _select(args.maintainer, "maintainer", profile, "maintainer", code="missing_maintainer")
    producer_sha = _select(
        args.producer_workflow_sha256,
        "producer_workflow_sha256",
        profile,
        "producer_workflow_sha256",
        code="missing_producer_workflow_sha256",
    )
    response_sha = _select(
        args.response_workflow_sha256,
        "response_workflow_sha256",
        profile,
        "response_workflow_sha256",
        code="missing_response_workflow_sha256",
    )
    signer_config_value = _select_optional(args.signer_config, "signer_config", profile, "signer_config")
    work_dir_value = _select(args.work_dir, "work_dir", profile, "run_parent", code="missing_work_dir")

    runtime = profile.get("runtime") if profile else None
    runtime_pin: dict[str, str] | None = None
    if args.signer_python:
        _require(runtime is None, "profile_cli_conflict", "signer_python")
        signer_python = args.signer_python
    elif isinstance(runtime, dict):
        signer_python = str(runtime["python"])
        runtime_pin = {"python": str(runtime["python"]), "python_sha256": str(runtime["python_sha256"])}
    else:
        signer_python = sys.executable

    return Settings(
        pins=Pins(
            commit=args.commit,
            version=args.version,
            mode=args.mode,
            public_key=public_key,
            maintainer=maintainer,
            producer_workflow_sha256=producer_sha,
            response_workflow_sha256=response_sha,
            base_version=args.base_version,
            base_release_tag=args.base_release_tag,
            base_manifest_sha256=args.base_manifest_sha256,
            base_checksums_sha256=args.base_checksums_sha256,
            base_signature_sha256=args.base_signature_sha256,
            base_portable_sha256=args.base_portable_sha256,
        ),
        work_dir=Path(work_dir_value),
        signer_config=Path(signer_config_value) if signer_config_value else None,
        signer_python=signer_python,
        runtime_pin=runtime_pin,
        profile_meta={"path": str(profile_path), "sha256": profile_sha} if profile_path is not None else None,
    )


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="One-command local release driver: build, offline sign, signed hosted QA (never publishes)"
    )
    parser.add_argument("--commit", required=True, help="exact reviewed 40-hex GitHub main commit")
    parser.add_argument("--version", required=True, help="exact MAJOR.MINOR.PATCH version")
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--profile", default="", help="strict local defaults profile (outside the repository)")
    parser.add_argument("--no-profile", action="store_true", help="ignore the default local profile for this run")
    parser.add_argument("--public-key", default="", help="exact reviewed 64-hex release public key (or profile)")
    parser.add_argument("--maintainer", default="", help="exact reviewed maintainer login (or profile)")
    parser.add_argument("--producer-workflow-sha256", default="", help="reviewed release-future.yml blob SHA-256 (or profile)")
    parser.add_argument("--response-workflow-sha256", default="", help="reviewed release-sign-response.yml blob SHA-256 (or profile)")
    parser.add_argument("--base-version", default="")
    parser.add_argument("--base-release-tag", default="")
    parser.add_argument("--base-manifest-sha256", default="")
    parser.add_argument("--base-checksums-sha256", default="")
    parser.add_argument("--base-signature-sha256", default="")
    parser.add_argument("--base-portable-sha256", default="")
    parser.add_argument("--work-dir", default="", help="new local working parent outside the repository (or profile run_parent)")
    parser.add_argument("--signer-config", default="", help="absolute isolated signer config outside the repository (or profile)")
    parser.add_argument("--signer-python", default="", help="local Python interpreter for the signer (or profile runtime pin)")
    parser.add_argument("--repo-root", default="", help="local verification checkout (default: this repository)")
    parser.add_argument("--dispatch-nonce", default="", help="optional 32-hex nonce; generated when empty")
    parser.add_argument("--discovery-timeout", type=float, default=DEFAULT_DISCOVERY_TIMEOUT)
    parser.add_argument("--run-timeout", type=float, default=DEFAULT_RUN_TIMEOUT)
    parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    parser.add_argument("--check", action="store_true", help="read-only preflight: no key use, no write, no dispatch")
    return parser.parse_args(argv)


def run(
    args: argparse.Namespace,
    *,
    gh: Gh | None = None,
    deps: Deps | None = None,
    signer_runner: Callable[..., _Proc] | None = None,
) -> dict[str, Any]:
    repo_root = Path(args.repo_root) if args.repo_root else _default_repo_root()
    _require(repo_root.is_absolute(), "repo_root_relative")
    _require(stat.S_ISDIR(_lstat(repo_root, "repo_root").st_mode), "repo_root_not_directory")
    settings = resolve_settings(args, repo_root)
    pins = settings.pins
    work_dir = settings.work_dir
    signer_config = settings.signer_config
    signer_script = Path(__file__).resolve().parent / "offline-signer" / "sign_approved.py"
    deps = deps or Deps(poll_interval=args.poll_interval)
    gh = gh or Gh()

    nonce = args.dispatch_nonce or secrets.token_hex(16)

    if args.check:
        pins.validate()
        _require(bool(HEX32_RE.fullmatch(nonce)), "nonce_invalid", nonce)
        prepared = preflight(
            gh=gh,
            pins=pins,
            work_dir=work_dir,
            repo_root=repo_root,
            signer_config=signer_config,
            dispatch_nonce=nonce,
            runtime_pin=settings.runtime_pin,
        )
        return {
            "ok": True,
            "check": True,
            "repository": REPOSITORY,
            "checks": prepared["checks"],
            "profile": settings.profile_meta,
            "planned": {
                "commit": pins.commit,
                "version": pins.version,
                "mode": pins.mode,
                "release_tag": pins.release_tag,
                "dispatch_nonce": nonce,
                "build_inputs": pins.build_inputs(nonce),
                "public_key": pins.public_key,
                "maintainer": pins.maintainer,
                "producer_workflow_sha256": pins.producer_workflow_sha256,
                "response_workflow_sha256": pins.response_workflow_sha256,
                "work_dir": str(work_dir),
                "signer_python": settings.signer_python,
                "runtime_pinned": settings.runtime_pin is not None,
            },
            "dispatch_performed": False,
            "signer_invoked": False,
        }

    _require(signer_config is not None, "signer_config_required")
    assert signer_config is not None
    return execute(
        gh=gh,
        deps=deps,
        pins=pins,
        work_dir=work_dir,
        repo_root=repo_root,
        signer_config=signer_config,
        signer_python=settings.signer_python,
        signer_script=signer_script,
        signer_runner=signer_runner or _default_signer_runner,
        dispatch_nonce=nonce,
        dispatch_timeout=args.discovery_timeout,
        run_timeout=args.run_timeout,
        runtime_pin=settings.runtime_pin,
        profile_meta=settings.profile_meta,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        record = run(args)
    except Refusal as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}))
        return 2
    except OSError:
        print(json.dumps({"ok": False, "error": "io_error"}))
        return 3
    except Exception as exc:  # noqa: BLE001 - never print locals or paths
        print(json.dumps({"ok": False, "error": "internal_error", "detail": type(exc).__name__}))
        return 4

    if record.get("check"):
        print(json.dumps(record))
        return 0
    print(
        json.dumps(
            {
                "ok": True,
                "status": record["status"],
                "version": record["version"],
                "mode": record["mode"],
                "build_run_id": record["build_run_id"],
                "response_run_id": record["response_run_id"],
                "request_id": record["request_id"],
                "signature_sha256": record["signature"]["sha256"],
                "publish_dispatched": False,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
