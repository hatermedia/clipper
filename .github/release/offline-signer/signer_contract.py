"""Pure contract for a Clipper offline signing request.

This module has no network, process, filesystem-write, or key access. It
validates one request artifact as data and decides whether the *independently
collected* GitHub observations support it. `verify.py` is the only caller that
talks to GitHub, and it only performs read-only GETs plus the official
`gh attestation verify` check.

The trust root is a local approval record (`kind` =
"clipper-sign-request-approval") that is supplied explicitly at invocation and
must live outside the repository. Nothing in the request is trusted on its own
claim: every field is compared to the approval pins and to GitHub's records.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any

SCHEMA = 1
REQUEST_KIND = "clipper-sign-request"
APPROVAL_KIND = "clipper-sign-request-approval"
REPOSITORY = "hatermedia/clipper"
REPORT_KIND = "clipper-offline-sign-request-verification"

MODES = ("full-only", "compact")
REQUEST_ARTIFACT_PREFIX = "clipper-sign-request-"
ATTESTATION_BUNDLE_NAME = "request.attestation.jsonl"
# GitHub's deployment API returns the literal branch for environment
# deployments ("main"), while some clients send the fully qualified ref.
DEPLOYMENT_REFS = ("main", "refs/heads/main")
# The one reviewed producer path. The approval record still pins the exact file
# SHA-256 at the approved commit; the path itself is fixed here so no approval
# can redirect the verifier to a different workflow.
PRODUCER_WORKFLOW_PATH = ".github/workflows/release-future.yml"
# The one protected review environment under the single-maintainer policy. Like
# the producer path it is fixed here so no approval can redirect the proof, and
# the environment must be protected without required reviewers.
SIGN_REQUEST_ENVIRONMENT = "clipper-release-sign-request"
# A workflow_dispatch run carries the operator-chosen run title. The single
# maintainer dispatches with this exact title carrying the approved nonce; the
# broker only reads and compares it.
DISPATCH_TITLE_PREFIX = "Clipper release request "
# Protection practice for a single-maintainer environment: no required
# reviewers, no admin bypass, custom main-only deployment policy. The live
# environment API returns one implicit `branch_policy` protection rule for that
# custom policy; it is tolerated (at most one) only because the policy is
# independently read from `deployment_branch_policy` and the branch-policy list.
# A zero wait timer is also tolerated; every other rule type is refused.
TOLERATED_PROTECTION_RULE_TYPES = ("branch_policy", "wait_timer")

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
NONCE_RE = re.compile(r"^[0-9a-f]{32}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
DEPLOYMENT_JOB_LOG_URL_RE = re.compile(
    r"^https://github\.com/" + re.escape(REPOSITORY) + r"/actions/runs/(\d+)/job/(\d+)$"
)
DEPLOYMENT_RUN_LOG_URL_RE = re.compile(
    r"^https://github\.com/" + re.escape(REPOSITORY) + r"/actions/runs/(\d+)$"
)
APPROVED_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")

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

MAX_REQUEST_BYTES = 64 * 1024
MAX_CHECKSUMS_BYTES = 64 * 1024
MAX_BUNDLE_BYTES = 4 * 1024 * 1024
MAX_ENTRY_BYTES = 4 * 1024 * 1024
MAX_ZIP_BYTES = 8 * 1024 * 1024
MAX_ZIP_FILES = 3
MAX_TEXT_FILE_BYTES = 1024 * 1024
MAX_CERTIFICATE_DER_BYTES = 64 * 1024
MAX_CERTIFICATE_EXTENSION_BYTES = 4096
DEPLOYMENT_ENVIRONMENT_OID = "1.3.6.1.4.1.57264.1.23"

INSTALLER_PREFIX = "ClipperSetup-"
CHECKSUM_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([^\\/\x00]+)$")
SELF_CHECKSUM_RE = re.compile(r"^SHA256SUMS(?:-[^/\\]+)?\.txt(?:\.sig)?$")


class Refusal(Exception):
    """A deterministic refusal with a stable code."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_digest(value: Any) -> str | None:
    """Return a bare lowercase sha256 hex digest, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:") :]
    return text if HEX64_RE.fullmatch(text) else None


def artifact_name(run_id: int, run_attempt: int) -> str:
    return f"{REQUEST_ARTIFACT_PREFIX}{run_id}-{run_attempt}"


def checksums_name(version: str) -> str:
    return f"SHA256SUMS-{version}.txt"


def _reject_constant(_value: str) -> None:
    raise Refusal("json_non_finite", "JSON must not contain NaN or Infinity")


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise Refusal("json_duplicate_key", f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def parse_json(raw: bytes, label: str, max_bytes: int) -> Any:
    if len(raw) > max_bytes:
        raise Refusal(f"{label}_too_large", f"{label} exceeds {max_bytes} bytes")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise Refusal(f"{label}_bom", f"{label} must not start with a UTF-8 BOM")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Refusal(f"{label}_encoding", f"{label} is not UTF-8") from exc
    try:
        return json.loads(text, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
    except Refusal:
        raise
    except json.JSONDecodeError as exc:
        raise Refusal(f"{label}_json", f"{label} is not valid JSON") from exc


def _is_int(value: Any) -> bool:
    return type(value) is int


def _require(condition: bool, code: str, detail: str = "") -> None:
    if not condition:
        raise Refusal(code, detail)


def _require_keys(obj: dict[str, Any], keys: tuple[str, ...], prefix: str) -> None:
    missing = [key for key in keys if key not in obj]
    _require(not missing, f"{prefix}_missing_fields", ", ".join(missing))
    extra = sorted(set(obj) - set(keys))
    _require(not extra, f"{prefix}_extra_fields", ", ".join(extra))


def validate_request(raw: bytes) -> dict[str, Any]:
    """Validate the exact flat request schema and value shapes."""
    value = parse_json(raw, "request", MAX_REQUEST_BYTES)
    _require(type(value) is dict, "request_not_object")
    _require_keys(value, REQUEST_KEYS, "request")

    _require(_is_int(value["schema"]) and value["schema"] == SCHEMA, "request_bad_schema")
    _require(value["kind"] == REQUEST_KIND, "request_bad_kind")
    _require(value["repository"] == REPOSITORY, "request_bad_repository")
    _require(isinstance(value["source_commit"], str) and bool(COMMIT_RE.fullmatch(value["source_commit"])), "request_bad_source_commit")
    _require(value["workflow_path"] == PRODUCER_WORKFLOW_PATH, "request_bad_workflow_path")
    _require(_is_int(value["run_id"]) and value["run_id"] > 0, "request_bad_run_id")
    _require(_is_int(value["run_attempt"]) and value["run_attempt"] > 0, "request_bad_run_attempt")
    _require(isinstance(value["version"], str) and bool(VERSION_RE.fullmatch(value["version"])), "request_bad_version")
    _require(value["mode"] in MODES, "request_bad_mode")
    _require(value["release_tag"] == f"v{value['version']}", "request_bad_release_tag")
    _require(isinstance(value["public_key"], str) and bool(HEX64_RE.fullmatch(value["public_key"])), "request_bad_public_key")
    _require(isinstance(value["plan_sha256"], str) and bool(HEX64_RE.fullmatch(value["plan_sha256"])), "request_bad_plan_sha256")
    _require(isinstance(value["build_report_sha256"], str) and bool(HEX64_RE.fullmatch(value["build_report_sha256"])), "request_bad_build_report_sha256")
    _require(_is_int(value["unsigned_artifact_id"]) and value["unsigned_artifact_id"] > 0, "request_bad_unsigned_artifact_id")
    _require(isinstance(value["unsigned_artifact_digest"], str) and bool(HEX64_RE.fullmatch(value["unsigned_artifact_digest"])), "request_bad_unsigned_artifact_digest")
    _require(value["checksums_name"] == checksums_name(value["version"]), "request_bad_checksums_name")
    _require(_is_int(value["checksums_size"]) and 0 < value["checksums_size"] <= MAX_CHECKSUMS_BYTES, "request_bad_checksums_size")
    _require(isinstance(value["checksums_sha256"], str) and bool(HEX64_RE.fullmatch(value["checksums_sha256"])), "request_bad_checksums_sha256")
    return dict(value)


def validate_approval(value: Any) -> dict[str, Any]:
    """Validate the local trust root. Shape only; provenance stays local."""
    _require(type(value) is dict, "approval_not_object")
    assert isinstance(value, dict)
    _require_keys(value, APPROVAL_KEYS, "approval")
    _require(_is_int(value["schema"]) and value["schema"] == SCHEMA, "approval_bad_schema")
    _require(value["kind"] == APPROVAL_KIND, "approval_bad_kind")
    _require(value["decision"] == "approve", "approval_not_approved")
    _require(value["repository"] == REPOSITORY, "approval_bad_repository")
    _require(isinstance(value["source_commit"], str) and bool(COMMIT_RE.fullmatch(value["source_commit"])), "approval_bad_source_commit")
    _require(isinstance(value["workflow_path"], str) and value["workflow_path"] == PRODUCER_WORKFLOW_PATH, "approval_bad_workflow_path")
    _require(isinstance(value["workflow_sha256"], str) and bool(HEX64_RE.fullmatch(value["workflow_sha256"])), "approval_bad_workflow_sha256")
    _require(_is_int(value["run_id"]) and value["run_id"] > 0, "approval_bad_run_id")
    _require(_is_int(value["run_attempt"]) and value["run_attempt"] > 0, "approval_bad_run_attempt")
    _require(isinstance(value["version"], str) and bool(VERSION_RE.fullmatch(value["version"])), "approval_bad_version")
    _require(value["mode"] in MODES, "approval_bad_mode")
    _require(value["release_tag"] == f"v{value['version']}", "approval_bad_release_tag")
    _require(isinstance(value["public_key"], str) and bool(HEX64_RE.fullmatch(value["public_key"])), "approval_bad_public_key")
    _require(value["environment_name"] == SIGN_REQUEST_ENVIRONMENT, "approval_bad_environment")
    maintainer = value["maintainer_login"]
    _require(isinstance(maintainer, str) and bool(LOGIN_RE.fullmatch(maintainer)), "approval_bad_maintainer")
    nonce = value["dispatch_nonce"]
    _require(isinstance(nonce, str) and bool(NONCE_RE.fullmatch(nonce)), "approval_bad_dispatch_nonce")
    _require(isinstance(value["request_id"], str) and bool(HEX64_RE.fullmatch(value["request_id"])), "approval_bad_request_id")
    _require(isinstance(value["checksums_sha256"], str) and bool(HEX64_RE.fullmatch(value["checksums_sha256"])), "approval_bad_checksums_sha256")
    _require(_is_int(value["unsigned_artifact_id"]) and value["unsigned_artifact_id"] > 0, "approval_bad_unsigned_artifact_id")
    _require(isinstance(value["unsigned_artifact_digest"], str) and bool(HEX64_RE.fullmatch(value["unsigned_artifact_digest"])), "approval_bad_unsigned_artifact_digest")
    _require(isinstance(value["approved_by"], str) and 0 < len(value["approved_by"]) <= 200, "approval_bad_approved_by")
    _require(isinstance(value["approved_at_utc"], str) and bool(APPROVED_AT_RE.fullmatch(value["approved_at_utc"])), "approval_bad_approved_at")
    return dict(value)


def load_approval(raw: bytes) -> tuple[dict[str, Any], str]:
    """Return the validated approval and its exact-bytes SHA-256."""
    return validate_approval(parse_json(raw, "approval", MAX_REQUEST_BYTES)), sha256_hex(raw)


def parse_checksums(raw: bytes, version: str) -> dict[str, str]:
    """Strictly parse one versioned SHA256SUMS text file."""
    _require(len(raw) <= MAX_CHECKSUMS_BYTES, "checksums_too_large")
    _require(bool(raw), "checksums_empty")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise Refusal("checksums_not_ascii", "checksums must be ASCII") from exc
    if "\r\n" in text:
        text = text.replace("\r\n", "\n")
    _require("\r" not in text, "checksum_line_invalid", "bare CR is not accepted")

    entries: dict[str, str] = {}
    folded: set[str] = set()
    for line in text.split("\n"):
        if not line:
            continue
        match = CHECKSUM_LINE_RE.fullmatch(line)
        _require(match is not None, "checksum_line_invalid", "line is not '<sha256>  <name>'")
        assert match is not None
        digest, name = match.group(1), match.group(2)
        _require(name not in (".", ".."), "checksum_path_invalid", name)
        _require(not name.startswith(" "), "checksum_path_invalid", name)
        _require(":" not in name and not name.startswith("."), "checksum_path_invalid", name)
        _require(name.casefold() not in folded, "checksum_duplicate", name)
        _require(not SELF_CHECKSUM_RE.fullmatch(name), "checksum_self_reference", name)
        folded.add(name.casefold())
        entries[name] = digest
    _require(bool(entries), "checksums_empty")
    _require(f"{INSTALLER_PREFIX}{version}.exe" in entries, "checksum_missing_installer")
    return entries


def _der_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    _require(offset < len(data), "certificate_der_invalid")
    tag = data[offset]
    offset += 1
    _require((tag & 0x1F) != 0x1F, "certificate_der_invalid", "high-tag form")
    _require(offset < len(data), "certificate_der_invalid")
    first = data[offset]
    offset += 1
    if first < 0x80:
        length = first
    else:
        _require(first != 0x80, "certificate_der_invalid", "indefinite length")
        count = first & 0x7F
        _require(1 <= count <= 4, "certificate_der_invalid", "length size")
        _require(offset + count <= len(data), "certificate_der_invalid")
        _require(data[offset] != 0, "certificate_der_invalid", "non-minimal length")
        length = int.from_bytes(data[offset : offset + count], "big")
        offset += count
        _require(length >= 0x80, "certificate_der_invalid", "non-minimal length")
    end = offset + length
    _require(end <= len(data), "certificate_der_invalid")
    return tag, data[offset:end], end


def _der_oid(value: bytes) -> str:
    _require(bool(value), "certificate_der_invalid")
    first = value[0]
    if first < 80:
        arcs = [first // 40, first % 40]
    else:
        arcs = [2, first - 80]
    current = 0
    pending = False
    for byte in value[1:]:
        current = (current << 7) | (byte & 0x7F)
        _require(current <= 2**31, "certificate_der_invalid")
        pending = bool(byte & 0x80)
        if not pending:
            arcs.append(current)
            current = 0
    _require(not pending, "certificate_der_invalid")
    return ".".join(str(arc) for arc in arcs)


def _der_utf8(value: bytes) -> str:
    _require(0 < len(value) <= MAX_CERTIFICATE_EXTENSION_BYTES, "certificate_environment_invalid")
    tag, text, end = _der_tlv(value, 0)
    _require(tag == 0x0C and end == len(value), "certificate_environment_invalid")
    _require(0 < len(text) <= 256, "certificate_environment_invalid")
    try:
        return text.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Refusal("certificate_environment_invalid", "not UTF-8") from exc


def extract_deployment_environment(der: bytes) -> str:
    """Decode the Fulcio DeploymentEnvironment extension from a DER certificate.

    Only the bytes from the verified attestation result are passed here. The
    parser is strict DER (definite, minimal lengths; single-byte tags) and
    fails closed on any structural surprise. It never accepts a caller-supplied
    certificate or a summary-only claim.
    """
    _require(isinstance(der, (bytes, bytearray)), "certificate_der_invalid")
    payload = bytes(der)
    _require(0 < len(payload) <= MAX_CERTIFICATE_DER_BYTES, "certificate_der_invalid", "size")

    tag, certificate, end = _der_tlv(payload, 0)
    _require(tag == 0x30 and end == len(payload), "certificate_der_invalid", "certificate sequence")
    tag, tbs, _ = _der_tlv(certificate, 0)
    _require(tag == 0x30, "certificate_der_invalid", "tbsCertificate")

    tag, _, next_offset = _der_tlv(tbs, 0)
    offset = next_offset if tag == 0xA0 else 0
    for expected in (0x02, 0x30, 0x30, 0x30, 0x30, 0x30):
        tag, _, offset = _der_tlv(tbs, offset)
        _require(tag == expected, "certificate_der_invalid", f"tbs field {expected:#x}")

    extensions = None
    while offset < len(tbs):
        tag, value, offset = _der_tlv(tbs, offset)
        if tag in (0x81, 0x82, 0xA1, 0xA2):
            continue
        _require(tag == 0xA3 and extensions is None, "certificate_der_invalid", "tbs tail")
        extensions = value
    _require(extensions is not None, "certificate_extensions_missing")

    tag, extension_sequence, end = _der_tlv(extensions, 0)
    _require(tag == 0x30 and end == len(extensions), "certificate_extensions_invalid")
    environments: list[str] = []
    offset = 0
    while offset < len(extension_sequence):
        tag, extension, offset = _der_tlv(extension_sequence, offset)
        _require(tag == 0x30, "certificate_extensions_invalid")
        tag, oid_value, inner = _der_tlv(extension, 0)
        _require(tag == 0x06, "certificate_extensions_invalid")
        oid = _der_oid(oid_value)
        tag, value, inner = _der_tlv(extension, inner)
        if tag == 0x01:
            tag, value, inner = _der_tlv(extension, inner)
        _require(tag == 0x04 and inner == len(extension), "certificate_extensions_invalid")
        if oid == DEPLOYMENT_ENVIRONMENT_OID:
            environments.append(_der_utf8(value))
    _require(len(environments) == 1, "certificate_extension_ambiguous" if environments else "certificate_extension_missing")
    return environments[0]


def inspect_zip(raw: bytes) -> dict[str, Any]:
    """Return zip metadata and the exact bytes of every archive entry."""
    _require(len(raw) <= MAX_ZIP_BYTES, "zip_too_large", f"{len(raw)} bytes")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise Refusal("zip_unreadable", "request artifact is not a readable zip") from exc
    with archive:
        infos = archive.infolist()
        _require(len(infos) == MAX_ZIP_FILES, "zip_entry_count", f"{len(infos)} entries")
        files: dict[str, bytes] = {}
        names: list[str] = []
        total = 0
        folded: set[str] = set()
        for info in infos:
            name = info.filename
            _require(not info.is_dir(), "zip_dir_entry", name)
            _require("\\" not in name, "zip_path_traversal", name)
            _require(not name.startswith("/") and not re.match(r"^[A-Za-z]:", name), "zip_path_traversal", name)
            parts = name.split("/")
            _require(all(part not in ("", ".", "..") for part in parts), "zip_path_traversal", name)
            _require(not (info.flag_bits & 0x1), "zip_entry_encrypted", name)
            mode = (info.external_attr >> 16) & 0o170000
            _require(mode != 0o120000, "zip_path_traversal", name)
            _require(name.casefold() not in folded, "zip_duplicate_entry", name)
            folded.add(name.casefold())
            _require(0 <= info.file_size <= MAX_ENTRY_BYTES, "zip_entry_too_large", name)
            total += info.file_size
            _require(total <= MAX_ZIP_BYTES, "zip_total_too_large")
            try:
                data = archive.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
                raise Refusal("zip_unreadable", name) from exc
            _require(len(data) == info.file_size, "zip_entry_size_mismatch", name)
            files[name] = data
            names.append(name)
    return {"entries": names, "files": files}


def _version_tuple(value: Any) -> tuple[int, int, int] | None:
    if not isinstance(value, str):
        return None
    match = TAG_RE.fullmatch(value.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _workflow_identity(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith(f"{REPOSITORY}/"):
        text = text[len(REPOSITORY) + 1 :]
    return text.lstrip("/")


def _login(value: Any) -> str | None:
    """Fold a GitHub login for comparison; GitHub logins are case-insensitive."""
    return value.lower() if isinstance(value, str) else None


def _nested_login(value: Any) -> str | None:
    """Read a login from an actor object, folding case; never trust the shape."""
    return _login(value.get("login")) if isinstance(value, dict) else None


@dataclass
class Findings:
    failures: list[dict[str, str]] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)

    def check(self, condition: bool, code: str, detail: str = "") -> None:
        if condition:
            self.passed.append(code)
        else:
            self.failures.append({"code": code, "detail": detail})

    def equal(self, actual: Any, expected: Any, code: str) -> None:
        self.check(actual == expected, code, f"expected {expected!r}, got {actual!r}")


def _check_request_against_pins(findings: Findings, request: dict[str, Any], pins: dict[str, Any]) -> None:
    findings.equal(request.get("repository"), pins.get("repository"), "request_repository_mismatch")
    findings.equal(request.get("source_commit"), pins.get("source_commit"), "request_source_commit_mismatch")
    findings.equal(request.get("workflow_path"), pins.get("workflow_path"), "request_workflow_path_mismatch")
    findings.equal(request.get("run_id"), pins.get("run_id"), "request_run_mismatch")
    findings.equal(request.get("run_attempt"), pins.get("run_attempt"), "request_run_attempt_mismatch")
    findings.equal(request.get("version"), pins.get("version"), "request_version_mismatch")
    findings.equal(request.get("release_tag"), pins.get("release_tag"), "request_release_tag_mismatch")
    findings.equal(request.get("mode"), pins.get("mode"), "request_mode_mismatch")
    findings.equal(request.get("public_key"), pins.get("public_key"), "request_public_key_mismatch")
    findings.equal(request.get("checksums_sha256"), pins.get("checksums_sha256"), "request_checksums_mismatch")
    findings.equal(request.get("unsigned_artifact_id"), pins.get("unsigned_artifact_id"), "request_unsigned_artifact_id_mismatch")
    findings.equal(request.get("unsigned_artifact_digest"), pins.get("unsigned_artifact_digest"), "request_unsigned_artifact_digest_mismatch")


def _check_pins_against_approval(findings: Findings, pins: dict[str, Any], approval: dict[str, Any]) -> None:
    for key in ("repository", "source_commit", "workflow_path", "workflow_sha256", "run_id", "run_attempt", "version", "mode", "release_tag", "public_key", "environment_name"):
        findings.equal(pins.get(key), approval.get(key), f"pins_{key}_mismatch")


def _check_source(findings: Findings, pins: dict[str, Any], obs: dict[str, Any]) -> None:
    commit = pins.get("source_commit")
    findings.equal((obs.get("main") or {}).get("sha"), commit, "source_not_main_tip")

    workflow = obs.get("workflow") or {}
    findings.equal(workflow.get("path"), pins.get("workflow_path"), "workflow_file_path_mismatch")
    raw = workflow.get("raw")
    findings.check(isinstance(raw, (bytes, bytearray)), "workflow_file_missing")
    if isinstance(raw, (bytes, bytearray)):
        findings.equal(sha256_hex(bytes(raw)), pins.get("workflow_sha256"), "workflow_file_digest_mismatch")

    version = pins.get("version")
    init_raw = obs.get("init_py")
    findings.check(isinstance(init_raw, (bytes, bytearray)), "source_version_file_missing")
    if isinstance(init_raw, (bytes, bytearray)):
        try:
            init_text = bytes(init_raw).decode("utf-8")
        except UnicodeDecodeError:
            init_text = ""
        match = re.search(r'(?m)^__version__ = "([^"]+)"\s*$', init_text)
        findings.check(match is not None, "source_version_file_unparseable")
        if match is not None:
            findings.equal(match.group(1), version, "source_version_mismatch")

    pyproject_raw = obs.get("pyproject")
    findings.check(isinstance(pyproject_raw, (bytes, bytearray)), "source_pyproject_missing")
    if isinstance(pyproject_raw, (bytes, bytearray)):
        try:
            pyproject_text = bytes(pyproject_raw).decode("utf-8")
        except UnicodeDecodeError:
            pyproject_text = ""
        match = re.search(r'(?m)^version = "([^"]+)"\s*$', pyproject_text)
        findings.check(match is not None, "source_pyproject_unparseable")
        if match is not None:
            findings.equal(match.group(1), version, "source_pyproject_version_mismatch")

    findings.check(bool((obs.get("notes") or {}).get("exists")), "release_notes_missing")

    update_raw = obs.get("update_py")
    findings.check(isinstance(update_raw, (bytes, bytearray)), "source_key_file_missing")
    if isinstance(update_raw, (bytes, bytearray)):
        try:
            update_text = bytes(update_raw).decode("utf-8")
        except UnicodeDecodeError:
            update_text = ""
        block = re.search(r"(?s)UPDATE_PUBLIC_KEYS[^=]*=\s*\((.*?)\)\s*\r?\n", update_text)
        findings.check(block is not None, "source_key_file_unparseable")
        if block is not None:
            keys = [value.lower() for value in re.findall(r'"([0-9a-fA-F]{64})"', block.group(1))]
            findings.equal(len(keys), 1, "source_key_set_not_single")
            findings.equal(keys[0] if keys else None, pins.get("public_key"), "source_public_key_mismatch")


def _check_run(findings: Findings, request: dict[str, Any], pins: dict[str, Any], obs: dict[str, Any]) -> None:
    run = obs.get("run") or {}
    findings.equal(run.get("id"), pins.get("run_id"), "run_id_mismatch")
    findings.equal(run.get("event"), "workflow_dispatch", "run_not_workflow_dispatch")
    findings.equal(run.get("status"), "completed", "run_not_completed")
    findings.equal(run.get("conclusion"), "success", "run_not_success")
    findings.equal(run.get("head_branch"), "main", "run_head_branch_not_main")
    findings.equal(run.get("head_sha"), pins.get("source_commit"), "run_head_sha_mismatch")
    findings.equal(run.get("path"), pins.get("workflow_path"), "run_path_mismatch")
    findings.equal(run.get("run_attempt"), pins.get("run_attempt"), "run_attempt_mismatch")
    findings.equal(request.get("run_attempt"), 1, "request_run_attempt_not_first")
    findings.check(run.get("run_attempt") == 1, "run_attempt_not_first", f"attempt {run.get('run_attempt')!r}")
    findings.check(not run.get("previous_attempt_url"), "run_rerun_detected")
    findings.equal((run.get("repository") or {}).get("full_name"), pins.get("repository"), "run_repository_mismatch")

    # Single-maintainer authorization: the original run must have been dispatched
    # by the approved maintainer (actor and triggering actor), with the exact
    # approved dispatch nonce embedded in the run title. The broker only reads
    # these fields; the separate orchestrator performs the dispatch.
    maintainer = _login(pins.get("maintainer_login"))
    findings.equal(_nested_login(run.get("actor")), maintainer, "run_actor_mismatch")
    findings.equal(
        _nested_login(run.get("triggering_actor")),
        maintainer,
        "run_triggering_actor_mismatch",
    )
    nonce = pins.get("dispatch_nonce")
    expected_title = (
        f"{DISPATCH_TITLE_PREFIX}{nonce}"
        if isinstance(nonce, str) and NONCE_RE.fullmatch(nonce)
        else None
    )
    findings.equal(run.get("display_title"), expected_title, "run_display_title_mismatch")


def _check_environment_proof(findings: Findings, pins: dict[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
    """Bind the run to a real deployment in the approved environment.

    The jobs API has no environment field, so the proof is the deployment record
    (environment, ref, sha) plus a successful deployment status whose log URL is
    the exact run/job URL. Environment protection is then read from the
    environment record, never inferred from the job.
    """
    name = pins.get("environment_name")
    commit = pins.get("source_commit")
    jobs = obs.get("jobs") if isinstance(obs.get("jobs"), list) else []
    job_by_id = {job.get("id"): job for job in jobs if isinstance(job, dict) and isinstance(job.get("id"), int)}
    for job in jobs:
        if not isinstance(job, dict):
            continue
        conclusion = job.get("conclusion")
        findings.check(
            conclusion not in {"failure", "cancelled", "timed_out", "action_required", "stale"},
            "job_failed",
            f"{job.get('name')!r}={conclusion!r}",
        )

    deployments = obs.get("deployments") if isinstance(obs.get("deployments"), list) else []
    statuses = obs.get("deployment_statuses") if isinstance(obs.get("deployment_statuses"), dict) else {}
    candidates = [
        deployment
        for deployment in deployments
        if isinstance(deployment, dict)
        and deployment.get("environment") == name
        and deployment.get("ref") in DEPLOYMENT_REFS
        and deployment.get("sha") == commit
    ]
    findings.check(bool(candidates), "environment_deployment_missing")

    selected: tuple[dict[str, Any], dict[str, Any], int | None] | None = None
    for deployment in candidates:
        entries = statuses.get(str(deployment.get("id")))
        if not isinstance(entries, list):
            continue
        for status in entries:
            if not isinstance(status, dict) or status.get("state") != "success":
                continue
            log_url = status.get("log_url") or status.get("target_url") or ""
            job_match = DEPLOYMENT_JOB_LOG_URL_RE.fullmatch(log_url)
            run_match = DEPLOYMENT_RUN_LOG_URL_RE.fullmatch(log_url)
            if job_match is not None:
                if int(job_match.group(1)) != pins.get("run_id"):
                    continue
                job_id = int(job_match.group(2))
                job = job_by_id.get(job_id)
                if job is None or job.get("status") != "completed" or job.get("conclusion") != "success":
                    continue
                selected = (deployment, status, job_id)
                break
            if run_match is not None and int(run_match.group(1)) == pins.get("run_id"):
                selected = (deployment, status, None)
                break
        if selected is not None:
            break
    findings.check(selected is not None, "environment_deployment_status_missing")

    environment = obs.get("environment") or {}
    findings.equal(environment.get("name"), name, "environment_name_mismatch")
    findings.check(environment.get("can_admins_bypass") is False, "environment_admin_bypass")

    # Single-maintainer protection practice: no required reviewers and no other
    # rule that could gate or bypass the maintainer approval. A zero wait timer
    # is tolerated; any other or malformed rule type is refused. The observed
    # rule types are reported even when the decision is a refusal.
    rules = environment.get("protection_rules")
    rules = rules if isinstance(rules, list) else []
    observed_rule_types: list[str] = []
    required_reviewers = False
    blocking_wait_timer = False
    branch_policy_rules = 0
    unknown_rule = False
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("type"), str):
            unknown_rule = True
            continue
        rule_type = rule["type"]
        observed_rule_types.append(rule_type)
        if rule_type == "required_reviewers":
            required_reviewers = True
        elif rule_type == "wait_timer":
            wait_timer = rule.get("wait_timer")
            if type(wait_timer) is not int or wait_timer != 0:
                blocking_wait_timer = True
        elif rule_type == "branch_policy":
            # Implicit marker for the custom deployment policy. Its authority is
            # the independently fetched deployment_branch_policy and branch list
            # verified below; the marker itself is not trusted.
            branch_policy_rules += 1
        else:
            unknown_rule = True
    findings.check(
        not required_reviewers,
        "environment_required_reviewers",
        "single-maintainer policy forbids required reviewers",
    )
    findings.check(not blocking_wait_timer, "environment_wait_timer", f"rules={sorted(set(observed_rule_types))}")
    findings.check(
        not unknown_rule,
        "environment_unknown_protection_rule",
        f"rules={sorted(set(observed_rule_types))}, tolerated={list(TOLERATED_PROTECTION_RULE_TYPES)}",
    )

    policy = environment.get("deployment_branch_policy") or {}
    custom_policy = policy.get("custom_branch_policies") is True and policy.get("protected_branches") is False
    findings.check(
        custom_policy,
        "environment_branch_policy",
        f"custom={policy.get('custom_branch_policies')!r} protected={policy.get('protected_branches')!r}",
    )
    branches = obs.get("branch_policies") if isinstance(obs.get("branch_policies"), list) else []
    names = [entry.get("name") for entry in branches if isinstance(entry, dict) and entry.get("type") == "branch"]
    findings.equal(names, ["main"], "environment_branch_policy")

    # At most one implicit branch_policy rule may accompany the independently
    # verified custom main-only policy; duplicates or any other coupling fail.
    findings.check(
        branch_policy_rules <= 1,
        "environment_branch_policy_rule",
        f"count={branch_policy_rules}",
    )
    findings.check(
        branch_policy_rules == 0 or (custom_policy and names == ["main"]),
        "environment_branch_policy_unverified",
        "implicit branch_policy rule requires the independently verified custom main-only policy",
    )

    if selected is None:
        return {}
    deployment, status, job_id = selected
    return {
        "deployment_id": deployment.get("id"),
        "deployment_state": status.get("state"),
        "job_id": job_id,
        "maintainer_login": _login(pins.get("maintainer_login")),
        "required_reviewers": required_reviewers,
        "protection_rule_types": sorted(set(observed_rule_types)),
        "branch_policy_rules": branch_policy_rules,
        "can_admins_bypass": environment.get("can_admins_bypass"),
        "branch_policies": names,
    }


def _check_releases(findings: Findings, pins: dict[str, Any], obs: dict[str, Any]) -> None:
    latest = obs.get("latest_release") or {}
    latest_version = _version_tuple(latest.get("tag_name"))
    findings.check(latest_version is not None, "latest_release_unavailable")
    request_version = _version_tuple(pins.get("version"))
    if latest_version is not None and request_version is not None:
        findings.check(request_version > latest_version, "version_not_newer", f"{pins.get('version')} <= {latest.get('tag_name')}")
    findings.check(obs.get("tag_ref") is None, "tag_exists", str((obs.get("tag_ref") or {}).get("ref")))
    findings.check(obs.get("release_by_tag") is None, "release_exists", str((obs.get("release_by_tag") or {}).get("tag_name")))


def _check_request_artifact(findings: Findings, pins: dict[str, Any], artifact: dict[str, Any], obs: dict[str, Any]) -> None:
    expected_name = artifact_name(int(pins.get("run_id") or 0), int(pins.get("run_attempt") or 0))
    records = obs.get("request_artifacts")
    records = records if isinstance(records, list) else []
    findings.check(bool(records), "request_artifact_missing")
    findings.equal(len(records), 1, "request_artifact_ambiguous")
    record = records[0] if records else {}
    findings.equal(record.get("name"), expected_name, "request_artifact_name_mismatch")
    findings.check(record.get("expired") is False, "request_artifact_expired")
    run = record.get("workflow_run") or {}
    findings.equal(run.get("id"), pins.get("run_id"), "request_artifact_run_mismatch")
    findings.equal(run.get("head_sha"), pins.get("source_commit"), "request_artifact_head_mismatch")
    findings.equal(record.get("size_in_bytes"), artifact.get("zip_size"), "request_artifact_size_mismatch")
    findings.equal(normalize_digest(record.get("digest")), artifact.get("zip_sha256"), "request_artifact_digest_mismatch")


def _check_unsigned_artifact(findings: Findings, request: dict[str, Any], pins: dict[str, Any], obs: dict[str, Any]) -> None:
    record = obs.get("unsigned_artifact") or {}
    findings.equal(record.get("id"), request.get("unsigned_artifact_id"), "unsigned_artifact_id_mismatch")
    findings.equal(normalize_digest(record.get("digest")), request.get("unsigned_artifact_digest"), "unsigned_artifact_digest_mismatch")
    findings.equal((record.get("workflow_run") or {}).get("head_sha"), pins.get("source_commit"), "unsigned_artifact_head_mismatch")
    findings.check(record.get("expired") is False, "unsigned_artifact_expired")
    findings.check(_is_int(record.get("size_in_bytes")) and record.get("size_in_bytes", 0) > 0, "unsigned_artifact_empty")
    findings.check(record.get("name") != artifact_name(int(request.get("run_id") or 0), int(request.get("run_attempt") or 0)), "unsigned_artifact_is_request")


def _check_zip_contents(findings: Findings, request: dict[str, Any], artifact: dict[str, Any]) -> dict[str, str]:
    if artifact.get("zip_error"):
        findings.check(False, str(artifact["zip_error"]))
        return {}
    entries = artifact.get("entries")
    entries = entries if isinstance(entries, list) else []
    files = artifact.get("files") or {}
    sums_name = request.get("checksums_name")

    findings.check("request.json" in entries, "zip_missing_request")
    findings.check(sums_name in entries, "zip_missing_checksums", str(sums_name))
    bundles = [name for name in entries if isinstance(name, str) and name not in ("request.json", sums_name)]
    findings.check(len(bundles) == 1, "zip_extra_entry", ", ".join(str(name) for name in bundles))
    bundle = bundles[0] if len(bundles) == 1 else None
    findings.equal(bundle, ATTESTATION_BUNDLE_NAME, "zip_bundle_name")

    findings.equal(len(entries), 3, "zip_entry_count")

    request_bytes = files.get("request.json")
    sums_bytes = files.get(sums_name) if isinstance(sums_name, str) else None
    bundle_bytes = files.get(bundle) if isinstance(bundle, str) else None

    findings.check(isinstance(request_bytes, (bytes, bytearray)), "zip_missing_request")
    findings.check(isinstance(sums_bytes, (bytes, bytearray)), "zip_missing_checksums")
    findings.check(isinstance(bundle_bytes, (bytes, bytearray)), "zip_missing_bundle")
    if isinstance(bundle_bytes, (bytes, bytearray)):
        findings.check(len(bundle_bytes) <= MAX_BUNDLE_BYTES, "bundle_too_large")

    if isinstance(sums_bytes, (bytes, bytearray)):
        findings.equal(len(sums_bytes), request.get("checksums_size"), "checksums_size_mismatch")
        findings.equal(sha256_hex(bytes(sums_bytes)), request.get("checksums_sha256"), "checksums_digest_mismatch")
        try:
            parse_checksums(bytes(sums_bytes), str(request.get("version") or ""))
            findings.passed.append("checksums_shape")
        except Refusal as exc:
            findings.check(False, exc.code, exc.detail)
    return files


def _check_attestation(
    findings: Findings,
    request_id: str | None,
    pins: dict[str, Any],
    files: dict[str, Any],
    attestation: dict[str, Any],
) -> None:
    attestation = attestation or {}
    findings.check(attestation.get("ok") is True, "attestation_missing" if not attestation else "attestation_failed", str(attestation.get("error") or ""))
    findings.equal(normalize_digest(attestation.get("subject_digest")), request_id, "attestation_subject_mismatch")
    findings.equal(attestation.get("source_digest"), pins.get("source_commit"), "attestation_source_mismatch")
    findings.equal(attestation.get("signer_digest"), pins.get("source_commit"), "attestation_signer_digest_mismatch")
    findings.equal(_workflow_identity(attestation.get("signer_workflow")), pins.get("workflow_path"), "attestation_workflow_mismatch")
    findings.equal(attestation.get("source_ref"), "refs/heads/main", "attestation_ref_mismatch")
    findings.equal(attestation.get("deployment_environment"), pins.get("environment_name"), "attestation_environment_mismatch")
    bundle_bytes = files.get(ATTESTATION_BUNDLE_NAME)
    findings.check(isinstance(bundle_bytes, (bytes, bytearray)), "attestation_bundle_missing")
    if isinstance(bundle_bytes, (bytes, bytearray)):
        findings.equal(sha256_hex(bytes(bundle_bytes)), attestation.get("bundle_sha256"), "attestation_bundle_digest_mismatch")


def decide(
    *,
    approval: dict[str, Any],
    pins: dict[str, Any],
    artifact: dict[str, Any],
    obs: dict[str, Any],
    attestation: dict[str, Any],
    approval_sha256: str | None = None,
) -> tuple[Findings, dict[str, Any]]:
    """Decide one request. Deterministic: same inputs, identical report."""
    findings = Findings()
    request: dict[str, Any] = {}
    request_id: str | None = None

    try:
        raw_request = artifact.get("request_bytes") or b""
        request = validate_request(raw_request)
        request_id = sha256_hex(raw_request)
        findings.passed.append("request_schema")
    except Refusal as exc:
        findings.check(False, exc.code, exc.detail)

    try:
        approval = validate_approval(approval)
        findings.passed.append("approval_schema")
    except Refusal as exc:
        findings.check(False, exc.code, exc.detail)
        approval = approval if isinstance(approval, dict) else {}

    _check_pins_against_approval(findings, pins, approval)
    if request:
        _check_request_against_pins(findings, request, pins)
        findings.equal(request_id, pins.get("request_id"), "request_id_pin_mismatch")
        findings.equal(request.get("checksums_name"), checksums_name(str(request.get("version") or "")), "request_bad_checksums_name")

    _check_source(findings, pins, obs)
    _check_run(findings, request, pins, obs)
    environment_proof = _check_environment_proof(findings, pins, obs)
    _check_releases(findings, pins, obs)
    _check_request_artifact(findings, pins, artifact, obs)
    _check_unsigned_artifact(findings, request, pins, obs)
    files = _check_zip_contents(findings, request, artifact)
    _check_attestation(findings, request_id, pins, files, attestation)

    report = {
        "schema": SCHEMA,
        "kind": REPORT_KIND,
        "decision": "verified" if not findings.failures else "rejected",
        "request_id": request_id,
        "repository": pins.get("repository"),
        "source_commit": pins.get("source_commit"),
        "workflow": {"path": pins.get("workflow_path"), "sha256": pins.get("workflow_sha256")},
        "run": {"id": pins.get("run_id"), "attempt": pins.get("run_attempt")},
        "version": pins.get("version"),
        "mode": pins.get("mode"),
        "release_tag": pins.get("release_tag"),
        "public_key": pins.get("public_key"),
        "environment": pins.get("environment_name"),
        "maintainer_login": _login(pins.get("maintainer_login")),
        "dispatch_nonce": pins.get("dispatch_nonce"),
        "environment_proof": environment_proof,
        "approval_sha256": approval_sha256,
        "request_artifact": {
            "name": artifact_name(int(pins.get("run_id") or 0), int(pins.get("run_attempt") or 0)),
            "size": artifact.get("zip_size"),
            "digest": artifact.get("zip_sha256"),
        },
        "unsigned_artifact": {
            "id": request.get("unsigned_artifact_id"),
            "digest": request.get("unsigned_artifact_digest"),
        },
        "checksums": {
            "name": request.get("checksums_name"),
            "size": request.get("checksums_size"),
            "sha256": request.get("checksums_sha256"),
        },
        "attestation": {
            "subject_digest": normalize_digest(attestation.get("subject_digest")),
            "source_digest": attestation.get("source_digest"),
            "signer_digest": attestation.get("signer_digest"),
            "signer_workflow": _workflow_identity(attestation.get("signer_workflow")),
            "deployment_environment": attestation.get("deployment_environment"),
            "bundle_sha256": attestation.get("bundle_sha256"),
        },
        "checks_passed": findings.passed,
        "failures": findings.failures,
    }
    return findings, report


def report_bytes(report: dict[str, Any]) -> bytes:
    return (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("utf-8")
