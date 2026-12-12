"""Pure synthetic contracts for the offline signing response phase.

These tests build a throwaway source tree, unsigned bundle, immutable request
artifact and GitHub API metadata under pytest's temporary directory. They never
read a real signing key, release artifact, GitHub API, installer, the app, or
any network location. Both validator stages are parser/schema/authentication
checks only; they never import or execute a file from an artifact.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from clipper import signing  # noqa: E402

SCRIPT = ROOT / ".github" / "release" / "read-sign-request.ps1"
WORKFLOW = ROOT / ".github" / "workflows" / "release-sign-response.yml"
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")
PWSH = shutil.which("pwsh")

pytestmark = pytest.mark.skipif(
    os.name != "nt" or not POWERSHELL,
    reason="the response validator runs on the Windows release runner",
)

VERSION = "0.9.14"
BASE_VERSION = "0.9.13"
FULL_MODE = "full-only"
COMPACT_MODE = "compact"
SEED = bytes.fromhex("5c" * 32)
PUBLIC_KEY = signing.public_key(SEED).hex()
MAINTAINER = "clipper-maintainer"
DISPATCH_NONCE = "5f" * 16
BUILD_RUN_ID = "123456789"
WORKFLOW_ID = "777"
REQUEST_ARTIFACT_ID = "1001"
UNSIGNED_ARTIFACT_ID = "1002"
UNSIGNED_DIGEST = "cd" * 32
REQUEST_ZIP_DIGEST = "sha256:" + ("ab" * 32)

SOURCE_FILES = (
    ".github/release/release-common.ps1",
    ".github/release/resolve-release-plan.ps1",
    ".github/release/assert-release-plan.ps1",
    ".github/release/collect-build-bundle.ps1",
    ".github/release/sign-checksums.ps1",
    ".github/release/verify-signed-release.ps1",
    ".github/release/publish-release.ps1",
    ".github/release/import-checksum-signature.ps1",
    ".github/release/read-sign-request.ps1",
    ".github/workflows/release-future.yml",
    ".github/workflows/release-publish.yml",
    ".github/workflows/release-sign-response.yml",
    "packaging/sign_release.py",
    "packaging/FFMPEG_SOURCE_MANIFEST.txt",
    "src/clipper/__init__.py",
    "src/clipper/signing.py",
    "src/clipper/update.py",
    "src/clipper/update_activate.py",
    "src/clipper/update_manifest.py",
    "pyproject.toml",
)

TARBALLS = {
    "ffmpeg-74e4393595.tar.gz": b"synthetic-ffmpeg-source\n",
    "x264-0480cb05.tar.gz": b"synthetic-x264-source\n",
    "x265-0aa41217.tar.gz": b"synthetic-x265-source\n",
}

BASE_PINS = {
    "version": BASE_VERSION,
    "release_tag": f"v{BASE_VERSION}",
    "manifest_sha256": "11" * 32,
    "checksums_sha256": "22" * 32,
    "signature_sha256": "33" * 32,
    "portable_sha256": "44" * 32,
}

REQUEST_FIELDS = (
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


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _copy(relative: str, destination: Path) -> None:
    target = destination / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / relative, target)


def _git(source: Path, *args: str) -> str:
    command = ["git", "-C", str(source)]
    if args and args[0] not in {"init", "config"}:
        command += [
            "-c",
            "user.name=Response Test",
            "-c",
            "user.email=response@example.invalid",
        ]
    result = subprocess.run(
        [*command, *args], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


@dataclass(frozen=True)
class Fixture:
    root: Path
    source: Path
    bundle: Path
    request: Path
    api: Path
    commit: str
    version: str
    mode: str
    base_version: str
    plan_sha: str
    build_report_sha: str
    sums_sha: str
    request_sha: str


def _build_source(root: Path) -> tuple[Path, str]:
    source = root / "source"
    source.mkdir()
    for relative in SOURCE_FILES:
        _copy(relative, source)

    init_path = source / "src/clipper/__init__.py"
    init_text = init_path.read_text(encoding="utf-8")
    init_text = re.sub(
        r'(?m)^__version__ = "[^"]+"$',
        f'__version__ = "{VERSION}"',
        init_text,
        count=1,
    )
    _write(init_path, init_text.encode("utf-8"))

    pyproject_path = source / "pyproject.toml"
    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    pyproject_text = re.sub(
        r'(?m)^version = "[^"]+"$',
        f'version = "{VERSION}"',
        pyproject_text,
        count=1,
    )
    _write(pyproject_path, pyproject_text.encode("utf-8"))

    update_path = source / "src/clipper/update.py"
    update_text = update_path.read_text(encoding="utf-8")
    update_text = re.sub(
        r"(?s)UPDATE_PUBLIC_KEYS[^=]*=\s*\(.*?\)\s*\r?\n",
        f'UPDATE_PUBLIC_KEYS: tuple[str, ...] = (\n    "{PUBLIC_KEY}",\n)\n',
        update_text,
        count=1,
    )
    assert PUBLIC_KEY in update_text
    _write(update_path, update_text.encode("utf-8"))

    _write(
        source / f"docs/RELEASE_NOTES_v{VERSION}.md",
        b"# Synthetic release notes\n",
    )

    _git(source, "init", "-q")
    _git(source, "config", "core.autocrlf", "false")
    _git(source, "config", "core.safecrlf", "false")
    _git(source, "add", "-A")
    _git(source, "commit", "-q", "-m", "synthetic response source")
    return source, _git(source, "rev-parse", "HEAD")

def _build_bundle(
    root: Path, commit: str, mode: str
) -> tuple[Path, str, str, str]:
    bundle = root / "bundle"
    release = bundle / "release"
    evidence = bundle / "evidence"
    source_dir = release / "ffmpeg-source"
    release.mkdir(parents=True)
    evidence.mkdir(parents=True)
    source_dir.mkdir()

    artifacts: dict[str, bytes] = {
        f"ClipperSetup-{VERSION}.exe": b"synthetic-installer",
        f"clipper-{VERSION}-windows-x64-native.zip": b"synthetic-portable",
        f"ClipperManifest-{VERSION}.json": b'{"synthetic": true}\n',
        "FFMPEG_SOURCE_MANIFEST.txt": (
            (root / "source/packaging/FFMPEG_SOURCE_MANIFEST.txt").read_bytes()
        ),
    }
    if mode == COMPACT_MODE:
        artifacts.update(
            {
                f"ClipperPayload-{VERSION}.zip": b"synthetic-compact-payload",
                f"ClipperPayload-{VERSION}.json": b'{"compact": true}\n',
                f"ClipperManifest-{BASE_VERSION}.json": b'{"base": true}\n',
            }
        )
    for name, data in artifacts.items():
        _write(release / name, data)
    for name, data in TARBALLS.items():
        _write(source_dir / name, data)

    records = {name: _sha(data) for name, data in artifacts.items()}
    records.update({name: _sha(data) for name, data in TARBALLS.items()})
    lines = [f"{records[name]}  {name}" for name in records]
    sums = ("\n".join(lines) + "\n").encode("ascii")
    _write(release / f"SHA256SUMS-{VERSION}.txt", sums)
    _write(release / "SHA256SUMS.txt", sums)
    sums_sha = _sha(sums)

    plan = {
        "schema": 1,
        "kind": "clipper-release-plan",
        "repository": "hatermedia/clipper",
        "source_commit": commit,
        "version": VERSION,
        "release_tag": f"v{VERSION}",
        "mode": mode,
        "base": dict(BASE_PINS) if mode == COMPACT_MODE else None,
        "public_key": PUBLIC_KEY,
        "release_notes": f"docs/RELEASE_NOTES_v{VERSION}.md",
        "main_dispatch_sha": commit,
        "workflow_ref": "hatermedia/clipper/.github/workflows/release-future.yml@refs/heads/main",
        "run_id": BUILD_RUN_ID,
        "run_attempt": "1",
        "planned_at_utc": "2026-12-11T00:00:00Z",
    }
    plan_bytes = (json.dumps(plan, indent=2) + "\n").encode("utf-8")
    _write(evidence / "release-plan.json", plan_bytes)
    plan_sha = _sha(plan_bytes)

    compact_stage = None
    if mode == COMPACT_MODE:
        compact_stage = {
            "ok": True,
            "base_authenticated": True,
            "target_authenticated": False,
            "releasable": False,
            "setup_interlock_protocol": 1,
        }
    build_report = {
        "schema": 1,
        "kind": "clipper-unsigned-build",
        "repository": "hatermedia/clipper",
        "source_commit": commit,
        "version": VERSION,
        "mode": mode,
        "base_version": BASE_VERSION if mode == COMPACT_MODE else None,
        "public_key": PUBLIC_KEY,
        "plan_sha256": plan_sha,
        "signed": False,
        "artifacts": {
            name: {"sha256": records[name], "bytes": len(data)}
            for name, data in {**artifacts, **TARBALLS}.items()
        },
        "checksum_files": {
            f"SHA256SUMS-{VERSION}.txt": {"sha256": sums_sha, "bytes": len(sums)},
            "SHA256SUMS.txt": {"sha256": sums_sha, "bytes": len(sums)},
        },
        "build_info": {"clipper": VERSION, "commit": commit},
        "launcher": {
            "entry": "ClipperLauncher.exe",
            "pinned_public_keys": [PUBLIC_KEY],
        },
        "compact_stage": compact_stage,
        "built_at_utc": "2026-12-11T00:00:00Z",
    }
    build_bytes = (json.dumps(build_report, indent=2) + "\n").encode("utf-8")
    _write(evidence / "build-report.json", build_bytes)
    build_report_sha = _sha(build_bytes)
    _write(
        evidence / "BUILD_INFO.txt",
        f"Clipper {VERSION}\nCommit: {commit}\n".encode("utf-8"),
    )
    _write(
        evidence / "ClipperLauncher.build.json",
        (
            json.dumps(
                {
                    "schema": 1,
                    "entry": "ClipperLauncher.exe",
                    "pinned_public_keys": [PUBLIC_KEY],
                    "files": [],
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8"),
    )
    if mode == COMPACT_MODE:
        _write(
            evidence / "compact-stage.json",
            (json.dumps(compact_stage, indent=2) + "\n").encode("utf-8"),
        )
    return bundle, plan_sha, build_report_sha, sums_sha


def _build_request(
    root: Path,
    commit: str,
    mode: str,
    plan_sha: str,
    build_report_sha: str,
    sums_sha: str,
) -> tuple[Path, str]:
    request_dir = root / "request"
    request_dir.mkdir()
    checksums_name = f"SHA256SUMS-{VERSION}.txt"
    checksums_bytes = (root / "bundle" / "release" / checksums_name).read_bytes()
    _write(request_dir / checksums_name, checksums_bytes)
    request = {
        "schema": 1,
        "kind": "clipper-sign-request",
        "repository": "hatermedia/clipper",
        "source_commit": commit,
        "workflow_path": ".github/workflows/release-future.yml",
        "run_id": int(BUILD_RUN_ID),
        "run_attempt": 1,
        "version": VERSION,
        "mode": mode,
        "release_tag": f"v{VERSION}",
        "public_key": PUBLIC_KEY,
        "plan_sha256": plan_sha,
        "build_report_sha256": build_report_sha,
        "unsigned_artifact_id": int(UNSIGNED_ARTIFACT_ID),
        "unsigned_artifact_digest": UNSIGNED_DIGEST,
        "checksums_name": checksums_name,
        "checksums_size": len(checksums_bytes),
        "checksums_sha256": sums_sha,
    }
    request_bytes = (json.dumps(request, indent=2) + "\n").encode("utf-8")
    _write(request_dir / "request.json", request_bytes)
    _write(
        request_dir / "request.attestation.jsonl",
        b'{"synthetic": "attestation"}\n',
    )
    return request_dir, _sha(request_bytes)


def _build_api(root: Path, commit: str, mode: str) -> Path:
    api = root / "api"
    api.mkdir()
    _write(
        api / "workflow.json",
        (
            json.dumps(
                {
                    "id": int(WORKFLOW_ID),
                    "name": "release-future",
                    "path": ".github/workflows/release-future.yml",
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8"),
    )
    _write(
        api / "run.json",
        (
            json.dumps(
                {
                    "id": int(BUILD_RUN_ID),
                    "workflow_id": int(WORKFLOW_ID),
                    # Live shape: because release-future.yml sets `run-name:`,
                    # GitHub reports the custom title in both name and
                    # display_title, not the workflow registry name.
                    "name": f"Clipper release request {DISPATCH_NONCE}",
                    "path": ".github/workflows/release-future.yml",
                    "event": "workflow_dispatch",
                    "status": "completed",
                    "conclusion": "success",
                    "run_attempt": 1,
                    "head_branch": "main",
                    "head_sha": commit,
                    "display_title": f"Clipper release request {DISPATCH_NONCE}",
                    "actor": {"login": MAINTAINER},
                    "triggering_actor": {"login": MAINTAINER},
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8"),
    )
    _write(
        api / "jobs.json",
        (
            json.dumps(
                {
                    "total_count": 2,
                    "jobs": [
                        {
                            "id": 1,
                            "run_id": int(BUILD_RUN_ID),
                            "run_attempt": 1,
                            "name": "trusted-source",
                            "status": "completed",
                            "conclusion": "success",
                        },
                        {
                            "id": 2,
                            "run_id": int(BUILD_RUN_ID),
                            "run_attempt": 1,
                            "name": "sign-request",
                            "status": "completed",
                            "conclusion": "success",
                        },
                    ],
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8"),
    )
    unsigned_name = f"clipper-{VERSION}-{mode}-unsigned"
    request_name = f"clipper-sign-request-{BUILD_RUN_ID}-1"
    artifacts = {
        "total_count": 2,
        "artifacts": [
            {
                "id": int(REQUEST_ARTIFACT_ID),
                "name": request_name,
                "size_in_bytes": 4096,
                "expired": False,
                "digest": REQUEST_ZIP_DIGEST,
                "workflow_run": {"id": int(BUILD_RUN_ID), "head_sha": commit},
            },
            {
                "id": int(UNSIGNED_ARTIFACT_ID),
                "name": unsigned_name,
                "size_in_bytes": 8192,
                "expired": False,
                "digest": f"sha256:{UNSIGNED_DIGEST}",
                "workflow_run": {"id": int(BUILD_RUN_ID), "head_sha": commit},
            },
        ],
    }
    _write(
        api / "artifacts.json",
        (json.dumps(artifacts, indent=2) + "\n").encode("utf-8"),
    )
    return api


def _build_fixture(tmp_path_factory: pytest.TempPathFactory, mode: str) -> Fixture:
    root = tmp_path_factory.mktemp(f"clipper-response-{mode}")
    source, commit = _build_source(root)
    bundle, plan_sha, build_report_sha, sums_sha = _build_bundle(root, commit, mode)
    request, request_sha = _build_request(
        root, commit, mode, plan_sha, build_report_sha, sums_sha
    )
    api = _build_api(root, commit, mode)
    return Fixture(
        root=root,
        source=source,
        bundle=bundle,
        request=request,
        api=api,
        commit=commit,
        version=VERSION,
        mode=mode,
        base_version=BASE_VERSION if mode == COMPACT_MODE else "",
        plan_sha=plan_sha,
        build_report_sha=build_report_sha,
        sums_sha=sums_sha,
        request_sha=request_sha,
    )


@pytest.fixture(scope="module")
def full_fixture(tmp_path_factory: pytest.TempPathFactory) -> Fixture:
    return _build_fixture(tmp_path_factory, FULL_MODE)


@pytest.fixture(scope="module")
def compact_fixture(tmp_path_factory: pytest.TempPathFactory) -> Fixture:
    return _build_fixture(tmp_path_factory, COMPACT_MODE)

def _env(fixture: Fixture, overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for name in (
        "CLIPPER_SIGNING_KEY",
        "CLIPPER_SIGN_SOURCE",
        "CLIPPER_SIGN_KEY_PATH",
        "GH_TOKEN",
        "GITHUB_TOKEN",
    ):
        env.pop(name, None)
    env.update(
        {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REPOSITORY": "hatermedia/clipper",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": fixture.commit,
            "GITHUB_WORKSPACE": str(fixture.source),
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Windows",
            "RUNNER_TEMP": str(fixture.root / "runner-temp"),
            "EXPECTED_PUBLIC_KEY": PUBLIC_KEY,
            "EXPECTED_MAINTAINER": MAINTAINER,
        }
    )
    if overrides:
        env.update(overrides)
    return env


def _run_request(
    fixture: Fixture,
    out_dir: Path,
    *,
    request_root: Path | None = None,
    api: Path | None = None,
    request_sha: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    request_root = request_root or fixture.request
    api = api or fixture.api
    request_sha = request_sha or _sha((request_root / "request.json").read_bytes())
    args = [
        str(POWERSHELL),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Stage",
        "request",
        "-OutDir",
        str(out_dir),
        "-BuildRunId",
        BUILD_RUN_ID,
        "-RequestSha256",
        request_sha,
        "-SourceCommit",
        fixture.commit,
        "-ExpectedPublicKey",
        PUBLIC_KEY,
        "-ExpectedMaintainer",
        MAINTAINER,
        "-RequestRoot",
        str(request_root),
        "-RunJsonPath",
        str(api / "run.json"),
        "-JobsJsonPath",
        str(api / "jobs.json"),
        "-ArtifactsJsonPath",
        str(api / "artifacts.json"),
        "-WorkflowJsonPath",
        str(api / "workflow.json"),
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        args,
        cwd=fixture.source,
        env=env or _env(fixture),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _run_unsigned(
    fixture: Fixture,
    out_dir: Path,
    *,
    request_root: Path | None = None,
    unsigned_root: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    request_root = request_root or fixture.request
    unsigned_root = unsigned_root or fixture.bundle
    args = [
        str(POWERSHELL),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Stage",
        "unsigned",
        "-OutDir",
        str(out_dir),
        "-RequestVerificationPath",
        str(out_dir / "request-verification.json"),
        "-RequestRoot",
        str(request_root),
        "-UnsignedRoot",
        str(unsigned_root),
        "-SourceRoot",
        str(fixture.source),
    ]
    return subprocess.run(
        args,
        cwd=fixture.source,
        env=env or _env(fixture),
        capture_output=True,
        text=True,
        timeout=120,
    )


CERT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$rsa = [System.Security.Cryptography.RSA]::Create(2048)
try {
    $req = [System.Security.Cryptography.X509Certificates.CertificateRequest]::new(
        'CN=clipper-response-test',
        $rsa,
        [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
    if ($env:INCLUDE_EXTENSION -eq '1') {
        $valueBytes = [System.Text.Encoding]::UTF8.GetBytes($env:CERT_VALUE)
        $der = [byte[]]::new($valueBytes.Length + 2)
        $der[0] = 0x0C
        $der[1] = [byte]$valueBytes.Length
        [Array]::Copy($valueBytes, 0, $der, 2, $valueBytes.Length)
        $oid = [System.Security.Cryptography.Oid]::new('1.3.6.1.4.1.57264.1.23')
        $ext = [System.Security.Cryptography.X509Certificates.X509Extension]::new($oid, $der, $false)
        $req.CertificateExtensions.Add($ext)
    }
    $cert = $req.CreateSelfSigned([DateTimeOffset]::UtcNow.AddDays(-1), [DateTimeOffset]::UtcNow.AddDays(1))
    try {
        $derBytes = $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert)
        Write-Output ([Convert]::ToBase64String($derBytes))
    }
    finally { $cert.Dispose() }
}
finally { $rsa.Dispose() }
"""


def _synthetic_cert_b64(
    value: str = "clipper-release-sign-request", *, include_extension: bool = True
) -> str:
    env = os.environ.copy()
    env["CERT_VALUE"] = value
    env["INCLUDE_EXTENSION"] = "1" if include_extension else "0"
    result = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", CERT_SCRIPT],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    assert lines, result.stdout + result.stderr
    return lines[-1]


def _attestation_entry(
    cert_b64: str,
    *,
    runner: str = "github-hosted",
    source_digest: str = "0" * 40,
    signer_digest: str = "0" * 40,
    source_ref: str = "refs/heads/main",
    signer_uri: str = (
        "https://github.com/hatermedia/clipper/.github/workflows/release-future.yml"
        "@refs/heads/main"
    ),
    source_uri: str = "https://github.com/hatermedia/clipper",
    subject_alternative_name: str = (
        "https://github.com/hatermedia/clipper/.github/workflows/release-future.yml"
        "@refs/heads/main"
    ),
) -> dict[str, object]:
    return {
        "attestation": {
            "bundle": {
                "verificationMaterial": {"certificate": {"rawBytes": cert_b64}}
            }
        },
        "verificationResult": {
            "signature": {
                "certificate": {
                    "runnerEnvironment": runner,
                    "sourceRepositoryDigest": source_digest,
                    "buildSignerDigest": signer_digest,
                    "sourceRepositoryRef": source_ref,
                    "buildSignerURI": signer_uri,
                    "sourceRepositoryURI": source_uri,
                    "subjectAlternativeName": subject_alternative_name,
                }
            }
        },
    }


def _run_attestation(
    fixture: Fixture,
    out_dir: Path,
    attestation_path: Path,
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    args = [
        str(POWERSHELL),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Stage",
        "attestation",
        "-OutDir",
        str(out_dir),
        "-AttestationJsonPath",
        str(attestation_path),
        "-ExpectedEnvironment",
        "clipper-release-sign-request",
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        args,
        cwd=fixture.source,
        env=env or _env(fixture),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _environment_document() -> dict[str, object]:
    # Actual single-maintainer environment: branch-only, no required reviewers.
    # GitHub reports the custom main-only restriction as an implicit structural
    # branch_policy protection rule in addition to the branch-policies endpoint.
    return {
        "name": "clipper-release-sign-request",
        "protection_rules": [{"type": "branch_policy", "id": 7654321}],
        "can_admins_bypass": False,
        "deployment_branch_policy": {
            "protected_branches": False,
            "custom_branch_policies": True,
        },
    }


def _branch_policies_document() -> dict[str, object]:
    return {
        "total_count": 1,
        "branch_policies": [{"id": 1, "name": "main", "type": "branch"}],
    }


def _run_environment(
    fixture: Fixture,
    out_dir: Path,
    environment_path: Path,
    policies_path: Path,
    *,
    env: dict[str, str] | None = None,
    powershell: str | None = None,
) -> subprocess.CompletedProcess[str]:
    args = [
        str(powershell or POWERSHELL),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Stage",
        "environment",
        "-OutDir",
        str(out_dir),
        "-EnvironmentJsonPath",
        str(environment_path),
        "-BranchPoliciesJsonPath",
        str(policies_path),
        "-ExpectedEnvironment",
        "clipper-release-sign-request",
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        args,
        cwd=fixture.source,
        env=env or _env(fixture),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _assert_attestation_refused(
    fixture: Fixture,
    tmp_path: Path,
    attestation: object,
    *,
    env: dict[str, str] | None = None,
) -> None:
    path = tmp_path / "attestation.json"
    _write_json(path, attestation)
    out = tmp_path / "out"
    result = _run_attestation(fixture, out, path, env=env)
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "attestation-verification.json").exists()


def _assert_environment_refused(
    fixture: Fixture,
    tmp_path: Path,
    environment: dict[str, object],
    policies: dict[str, object],
) -> None:
    environment_path = tmp_path / "environment.json"
    policies_path = tmp_path / "policies.json"
    _write_json(environment_path, environment)
    _write_json(policies_path, policies)
    out = tmp_path / "out"
    result = _run_environment(
        fixture, out, environment_path, policies_path
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "environment-protection.json").exists()


def _deployment_document(
    fixture: Fixture,
    *,
    ref: str = "main",
    environment: str = "clipper-release-sign-request",
    sha: str | None = None,
    deployment_id: int = 555,
) -> list[dict[str, object]]:
    return [
        {
            "id": deployment_id,
            "environment": environment,
            "ref": ref,
            "sha": sha or fixture.commit,
        }
    ]


def _deployment_statuses_document(
    fixture: Fixture,
    *,
    state: str = "success",
    url: str | None = None,
    status_id: int = 9001,
    environment: str = "clipper-release-sign-request",
    field: str = "log_url",
) -> list[dict[str, object]]:
    status: dict[str, object] = {
        "id": status_id,
        "state": state,
        "environment": environment,
        field: url
        or f"https://github.com/hatermedia/clipper/actions/runs/{BUILD_RUN_ID}/job/2",
    }
    return [status]


def _run_deployment(
    fixture: Fixture,
    out_dir: Path,
    deployments_path: Path,
    *,
    expected_job_id: str = "2",
    expected_run_id: str = BUILD_RUN_ID,
    expected_source: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    args = [
        str(POWERSHELL),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Stage",
        "deployment",
        "-OutDir",
        str(out_dir),
        "-DeploymentsJsonPath",
        str(deployments_path),
        "-ExpectedEnvironment",
        "clipper-release-sign-request",
        "-ExpectedSourceCommit",
        expected_source or fixture.commit,
        "-ExpectedRunId",
        expected_run_id,
        "-ExpectedJobId",
        expected_job_id,
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        args,
        cwd=fixture.source,
        env=env or _env(fixture),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _run_deployment_status(
    fixture: Fixture,
    out_dir: Path,
    selection_path: Path,
    statuses_path: Path,
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    args = [
        str(POWERSHELL),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Stage",
        "deployment-status",
        "-OutDir",
        str(out_dir),
        "-DeploymentSelectionPath",
        str(selection_path),
        "-DeploymentStatusesJsonPath",
        str(statuses_path),
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        args,
        cwd=fixture.source,
        env=env or _env(fixture),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _assert_deployment_refused(
    fixture: Fixture,
    tmp_path: Path,
    deployments: object,
    **kwargs: str,
) -> None:
    path = tmp_path / "deployments.json"
    _write_json(path, deployments)
    out = tmp_path / "out"
    result = _run_deployment(fixture, out, path, **kwargs)
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "deployment-selection.json").exists()


def _assert_deployment_status_refused(
    fixture: Fixture,
    tmp_path: Path,
    statuses: object,
    *,
    selection: Path | None = None,
) -> None:
    if selection is None:
        deployments_path = tmp_path / "deployments.json"
        _write_json(deployments_path, _deployment_document(fixture))
        out = tmp_path / "select"
        result = _run_deployment(fixture, out, deployments_path)
        assert result.returncode == 0, result.stdout + result.stderr
        selection = out / "deployment-selection.json"
    statuses_path = tmp_path / "statuses.json"
    _write_json(statuses_path, statuses)
    out = tmp_path / "out"
    result = _run_deployment_status(fixture, out, selection, statuses_path)
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "deployment-proof.json").exists()


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: object) -> None:
    _write(path, (json.dumps(value, indent=2) + "\n").encode("utf-8"))


def _rewrite_request(request_root: Path, mutate: Callable[[dict], None]) -> str:
    path = request_root / "request.json"
    value = _read_json(path)
    mutate(value)
    _write_json(path, value)
    return _sha(path.read_bytes())


def _rewrite_json(path: Path, mutate: Callable[[dict], None]) -> None:
    value = _read_json(path)
    mutate(value)
    _write_json(path, value)


def _assert_request_refused(
    fixture: Fixture,
    tmp_path: Path,
    *,
    request_root: Path | None = None,
    api: Path | None = None,
    request_sha: str | None = None,
    env: dict[str, str] | None = None,
) -> None:
    out = tmp_path / "out"
    result = _run_request(
        fixture,
        out,
        request_root=request_root,
        api=api,
        request_sha=request_sha,
        env=env,
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "request-verification.json").exists()
    assert not (out / "signing-inputs.json").exists()


def _assert_unsigned_refused(
    fixture: Fixture,
    tmp_path: Path,
    *,
    unsigned_root: Path | None = None,
    request_root: Path | None = None,
) -> None:
    out = tmp_path / "out"
    request_result = _run_request(fixture, out, request_root=request_root)
    assert request_result.returncode == 0, request_result.stdout + request_result.stderr
    result = _run_unsigned(
        fixture, out, request_root=request_root, unsigned_root=unsigned_root
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "unsigned-verification.json").exists()
    assert not (out / "signing-inputs.json").exists()

def test_request_stage_accepts_exact_chain(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    result = _run_request(full_fixture, out)
    assert result.returncode == 0, result.stdout + result.stderr

    verification = _read_json(out / "request-verification.json")
    assert set(verification) == {
        "schema",
        "kind",
        "repository",
        "build_run_id",
        "build_run_attempt",
        "build_workflow_id",
        "build_workflow_path",
        "build_head_sha",
        "build_actor",
        "build_triggering_actor",
        "build_display_title",
        "original_run_verified",
        "sign_request_job_verified",
        "sign_request_job_id",
        "request_artifact_verified",
        "unsigned_artifact_metadata_verified",
        "request_artifact_name",
        "request_artifact_id",
        "request_artifact_digest",
        "request_artifact_size",
        "request_sha256",
        "request_bundle_name",
        "request_bundle_sha256",
        "unsigned_artifact_name",
        "unsigned_artifact_id",
        "unsigned_artifact_digest",
        "source_commit",
        "version",
        "mode",
        "release_tag",
        "public_key",
        "plan_sha256",
        "build_report_sha256",
        "checksums_name",
        "checksums_size",
        "checksums_sha256",
        "verified_at_utc",
    }
    assert verification["schema"] == 1
    assert verification["kind"] == "clipper-sign-request-verification"
    assert verification["repository"] == "hatermedia/clipper"
    assert verification["build_run_id"] == BUILD_RUN_ID
    assert verification["build_run_attempt"] == 1
    assert verification["build_workflow_id"] == WORKFLOW_ID
    assert verification["build_workflow_path"] == ".github/workflows/release-future.yml"
    assert verification["build_head_sha"] == full_fixture.commit
    assert verification["build_actor"] == MAINTAINER
    assert verification["build_triggering_actor"] == MAINTAINER
    assert verification["build_display_title"] == (
        f"Clipper release request {DISPATCH_NONCE}"
    )
    assert verification["original_run_verified"] is True
    assert verification["sign_request_job_verified"] is True
    assert verification["sign_request_job_id"] == "2"
    assert verification["request_artifact_verified"] is True
    assert verification["unsigned_artifact_metadata_verified"] is True
    assert verification["request_artifact_name"] == f"clipper-sign-request-{BUILD_RUN_ID}-1"
    assert verification["request_artifact_id"] == REQUEST_ARTIFACT_ID
    assert verification["request_artifact_digest"] == REQUEST_ZIP_DIGEST
    assert verification["request_sha256"] == full_fixture.request_sha
    assert verification["request_bundle_name"] == "request.attestation.jsonl"
    assert verification["unsigned_artifact_name"] == (
        f"clipper-{VERSION}-{FULL_MODE}-unsigned"
    )
    assert verification["unsigned_artifact_id"] == UNSIGNED_ARTIFACT_ID
    assert verification["unsigned_artifact_digest"] == UNSIGNED_DIGEST
    assert verification["source_commit"] == full_fixture.commit
    assert verification["version"] == VERSION
    assert verification["mode"] == FULL_MODE
    assert verification["release_tag"] == f"v{VERSION}"
    assert verification["public_key"] == PUBLIC_KEY
    assert verification["plan_sha256"] == full_fixture.plan_sha
    assert verification["build_report_sha256"] == full_fixture.build_report_sha
    assert verification["checksums_name"] == f"SHA256SUMS-{VERSION}.txt"
    assert verification["checksums_sha256"] == full_fixture.sums_sha
    assert verification["verified_at_utc"].endswith("Z")


def test_request_stage_accepts_the_exact_main_suffix_shape(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    api = tmp_path / "api"
    shutil.copytree(full_fixture.api, api)
    _rewrite_json(
        api / "run.json",
        lambda data: data.__setitem__(
            "path", ".github/workflows/release-future.yml@refs/heads/main"
        ),
    )
    out = tmp_path / "out"
    result = _run_request(full_fixture, out, api=api)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "request-verification.json").exists()


def test_unsigned_stage_accepts_exact_chain(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    request_result = _run_request(full_fixture, out)
    assert request_result.returncode == 0, request_result.stdout + request_result.stderr
    result = _run_unsigned(full_fixture, out)
    assert result.returncode == 0, result.stdout + result.stderr

    unsigned = _read_json(out / "unsigned-verification.json")
    assert unsigned["schema"] == 1
    assert unsigned["kind"] == "clipper-sign-request-unsigned-verification"
    assert unsigned["build_run_id"] == BUILD_RUN_ID
    assert unsigned["source_commit"] == full_fixture.commit
    assert unsigned["version"] == VERSION
    assert unsigned["mode"] == FULL_MODE
    assert unsigned["base_version"] == ""
    assert unsigned["release_tag"] == f"v{VERSION}"
    assert unsigned["public_key"] == PUBLIC_KEY
    assert unsigned["plan_sha256"] == full_fixture.plan_sha
    assert unsigned["build_report_sha256"] == full_fixture.build_report_sha
    assert unsigned["checksums_sha256"] == full_fixture.sums_sha
    assert unsigned["release_assets"]
    assert f"ClipperSetup-{VERSION}.exe" in unsigned["release_assets"]

    inputs = _read_json(out / "signing-inputs.json")
    assert set(inputs) == {
        "source_commit",
        "version",
        "mode",
        "release_tag",
        "base_version",
        "base_release_tag",
        "base_manifest_sha256",
        "base_checksums_sha256",
        "base_signature_sha256",
        "base_portable_sha256",
        "plan_sha256",
        "build_report_sha256",
        "checksums_name",
        "checksums_size",
        "checksums_sha256",
    }
    assert inputs["mode"] == FULL_MODE
    assert inputs["base_version"] == ""
    assert inputs["base_release_tag"] == ""
    assert inputs["base_manifest_sha256"] == ""
    assert inputs["checksums_sha256"] == full_fixture.sums_sha


def test_compact_unsigned_stage_carries_exact_base_pins(
    compact_fixture: Fixture, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    request_result = _run_request(compact_fixture, out)
    assert request_result.returncode == 0, request_result.stdout + request_result.stderr
    result = _run_unsigned(compact_fixture, out)
    assert result.returncode == 0, result.stdout + result.stderr

    unsigned = _read_json(out / "unsigned-verification.json")
    assert unsigned["mode"] == COMPACT_MODE
    assert unsigned["base_version"] == BASE_VERSION
    inputs = _read_json(out / "signing-inputs.json")
    assert inputs["base_version"] == BASE_VERSION
    assert inputs["base_release_tag"] == f"v{BASE_VERSION}"
    for pin in (
        "base_manifest_sha256",
        "base_checksums_sha256",
        "base_signature_sha256",
        "base_portable_sha256",
    ):
        assert re.fullmatch(r"[0-9a-f]{64}", inputs[pin])

def _request_mutator(key: str, value: object) -> Callable[[dict], None]:
    return lambda data: data.__setitem__(key, value)


REQUEST_MUTATIONS = [
    ("schema", _request_mutator("schema", 2)),
    ("kind", _request_mutator("kind", "other")),
    ("repository", _request_mutator("repository", "evil/repo")),
    ("source_commit", _request_mutator("source_commit", "00" * 20)),
    ("workflow_path", _request_mutator("workflow_path", ".github/workflows/release.yml")),
    ("run_id", _request_mutator("run_id", "999")),
    ("run_attempt", _request_mutator("run_attempt", "2")),
    ("version", _request_mutator("version", "0.9.15")),
    ("mode", _request_mutator("mode", "other")),
    ("release_tag", _request_mutator("release_tag", "v0.0.1")),
    ("public_key", _request_mutator("public_key", "00" * 32)),
    ("unsigned_artifact_id", _request_mutator("unsigned_artifact_id", "999")),
    ("unsigned_artifact_digest", _request_mutator("unsigned_artifact_digest", "00" * 32)),
    ("checksums_name", _request_mutator("checksums_name", "SHA256SUMS.txt")),
    ("checksums_size", _request_mutator("checksums_size", 0)),
    ("checksums_sha256", _request_mutator("checksums_sha256", "00" * 32)),
    ("extra_field", lambda data: data.__setitem__("extra", "x")),
    ("missing_field", lambda data: data.pop("checksums_sha256")),
]


@pytest.mark.parametrize(
    "mutation", [item[1] for item in REQUEST_MUTATIONS], ids=[item[0] for item in REQUEST_MUTATIONS]
)
def test_request_stage_refuses_schema_and_value_mutations(
    full_fixture: Fixture, tmp_path: Path, mutation: Callable[[dict], None]
) -> None:
    request_root = tmp_path / "request"
    shutil.copytree(full_fixture.request, request_root)
    request_sha = _rewrite_request(request_root, mutation)
    _assert_request_refused(
        full_fixture, tmp_path, request_root=request_root, request_sha=request_sha
    )


def test_request_stage_refuses_raw_byte_sha_mismatch(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    request_root = tmp_path / "request"
    shutil.copytree(full_fixture.request, request_root)
    _rewrite_request(request_root, lambda data: data.__setitem__("extra", "x"))
    _assert_request_refused(
        full_fixture,
        tmp_path,
        request_root=request_root,
        request_sha=full_fixture.request_sha,
    )


def test_request_stage_refuses_missing_bundle_and_extra_member(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    missing = tmp_path / "missing"
    shutil.copytree(full_fixture.request, missing)
    (missing / "request.attestation.jsonl").unlink()
    _assert_request_refused(full_fixture, tmp_path / "a", request_root=missing)

    extra = tmp_path / "extra"
    shutil.copytree(full_fixture.request, extra)
    _write(extra / "evil.ps1", b"Write-Host owned\n")
    _assert_request_refused(full_fixture, tmp_path / "b", request_root=extra)


def test_request_stage_refuses_a_present_signing_key(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    _assert_request_refused(
        full_fixture,
        tmp_path,
        env=_env(full_fixture, {"CLIPPER_SIGNING_KEY": "00" * 32}),
    )


METADATA_MUTATIONS = [
    (
        "run_event",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("event", "push")),
    ),
    (
        "run_status",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("status", "in_progress")),
    ),
    (
        "run_conclusion",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("conclusion", "failure")),
    ),
    (
        "run_attempt",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("run_attempt", 2)),
    ),
    (
        "run_branch",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("head_branch", "dev")),
    ),
    (
        "run_head",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("head_sha", "00" * 20)),
    ),
    (
        "run_path",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("path", ".github/workflows/release.yml@refs/heads/main")),
    ),
    (
        "run_actor",
        lambda api: _rewrite_json(
            api / "run.json",
            lambda data: data["actor"].__setitem__("login", "other-maintainer"),
        ),
    ),
    (
        "run_triggering_actor",
        lambda api: _rewrite_json(
            api / "run.json",
            lambda data: data["triggering_actor"].__setitem__("login", "other-maintainer"),
        ),
    ),
    (
        "run_display_title_prefix",
        lambda api: _rewrite_json(
            api / "run.json",
            lambda data: data.__setitem__("display_title", "Clipper release " + DISPATCH_NONCE),
        ),
    ),
    (
        "run_display_title_uppercase",
        lambda api: _rewrite_json(
            api / "run.json",
            lambda data: data.__setitem__("display_title", "Clipper release request " + DISPATCH_NONCE.upper()),
        ),
    ),
    (
        "run_display_title_short",
        lambda api: _rewrite_json(
            api / "run.json",
            lambda data: data.__setitem__("display_title", "Clipper release request " + DISPATCH_NONCE[:30]),
        ),
    ),
    (
        "run_workflow_id",
        lambda api: _rewrite_json(api / "run.json", lambda data: data.__setitem__("workflow_id", 778)),
    ),
    (
        "workflow_name",
        lambda api: _rewrite_json(
            api / "workflow.json", lambda data: data.__setitem__("name", "release")
        ),
    ),
    (
        "workflow_path",
        lambda api: _rewrite_json(
            api / "workflow.json",
            lambda data: data.__setitem__("path", ".github/workflows/release.yml"),
        ),
    ),
    (
        "workflow_id",
        lambda api: _rewrite_json(
            api / "workflow.json", lambda data: data.__setitem__("id", 778)
        ),
    ),
    (
        "sign_request_missing",
        lambda api: _rewrite_json(
            api / "jobs.json",
            lambda data: data.__setitem__(
                "jobs", [job for job in data["jobs"] if job["name"] != "sign-request"]
            ),
        ),
    ),
    (
        "sign_request_failed",
        lambda api: _rewrite_json(
            api / "jobs.json",
            lambda data: [
                job.__setitem__("conclusion", "failure")
                for job in data["jobs"]
                if job["name"] == "sign-request"
            ],
        ),
    ),
    (
        "request_artifact_name",
        lambda api: _rewrite_json(
            api / "artifacts.json",
            lambda data: data["artifacts"][0].__setitem__("name", "clipper-sign-request-x-1"),
        ),
    ),
    (
        "request_artifact_expired",
        lambda api: _rewrite_json(
            api / "artifacts.json",
            lambda data: data["artifacts"][0].__setitem__("expired", True),
        ),
    ),
    (
        "request_artifact_digest",
        lambda api: _rewrite_json(
            api / "artifacts.json",
            lambda data: data["artifacts"][0].__setitem__("digest", "sha256:" + "zz" * 32),
        ),
    ),
    (
        "unsigned_artifact_id",
        lambda api: _rewrite_json(
            api / "artifacts.json",
            lambda data: data["artifacts"][1].__setitem__("id", 9999),
        ),
    ),
    (
        "unsigned_artifact_digest",
        lambda api: _rewrite_json(
            api / "artifacts.json",
            lambda data: data["artifacts"][1].__setitem__("digest", "sha256:" + "00" * 32),
        ),
    ),
    (
        "unsigned_artifact_expired",
        lambda api: _rewrite_json(
            api / "artifacts.json",
            lambda data: data["artifacts"][1].__setitem__("expired", True),
        ),
    ),
    (
        "unsigned_artifact_head",
        lambda api: _rewrite_json(
            api / "artifacts.json",
            lambda data: data["artifacts"][1]["workflow_run"].__setitem__("head_sha", "00" * 20),
        ),
    ),
]


@pytest.mark.parametrize(
    "mutation", [item[1] for item in METADATA_MUTATIONS], ids=[item[0] for item in METADATA_MUTATIONS]
)
def test_request_stage_refuses_original_run_and_artifact_metadata_mutations(
    full_fixture: Fixture, tmp_path: Path, mutation: Callable[[Path], None]
) -> None:
    api = tmp_path / "api"
    shutil.copytree(full_fixture.api, api)
    mutation(api)
    _assert_request_refused(full_fixture, tmp_path, api=api)

def _clone_bundle(fixture: Fixture, tmp_path: Path) -> Path:
    bundle = tmp_path / "bundle"
    shutil.copytree(fixture.bundle, bundle)
    return bundle


def test_unsigned_stage_refuses_plan_digest_mismatch(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    bundle = _clone_bundle(full_fixture, tmp_path)
    plan = bundle / "evidence/release-plan.json"
    _write(plan, plan.read_bytes() + b"\n")
    _assert_unsigned_refused(full_fixture, tmp_path, unsigned_root=bundle)


def test_unsigned_stage_refuses_build_report_digest_mismatch(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    bundle = _clone_bundle(full_fixture, tmp_path)
    report = bundle / "evidence/build-report.json"
    _write(report, report.read_bytes() + b"\n")
    _assert_unsigned_refused(full_fixture, tmp_path, unsigned_root=bundle)


def test_unsigned_stage_refuses_checksum_digest_mismatch(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    bundle = _clone_bundle(full_fixture, tmp_path)
    sums = bundle / f"release/SHA256SUMS-{VERSION}.txt"
    _write(sums, sums.read_bytes() + b"\n")
    _assert_unsigned_refused(full_fixture, tmp_path, unsigned_root=bundle)


def test_unsigned_stage_refuses_an_artifact_byte_change(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    bundle = _clone_bundle(full_fixture, tmp_path)
    installer = bundle / f"release/ClipperSetup-{VERSION}.exe"
    _write(installer, installer.read_bytes() + b"tampered")
    _assert_unsigned_refused(full_fixture, tmp_path, unsigned_root=bundle)


def test_unsigned_stage_refuses_a_preexisting_signature(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    bundle = _clone_bundle(full_fixture, tmp_path)
    _write(
        bundle / f"release/SHA256SUMS-{VERSION}.txt.sig",
        b"0" * 128 + b"\n",
    )
    _assert_unsigned_refused(full_fixture, tmp_path, unsigned_root=bundle)


def test_unsigned_stage_refuses_extra_evidence(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    bundle = _clone_bundle(full_fixture, tmp_path)
    _write(bundle / "evidence/evil.ps1", b"Write-Host owned\n")
    _assert_unsigned_refused(full_fixture, tmp_path, unsigned_root=bundle)


def test_unsigned_stage_refuses_missing_build_info(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    bundle = _clone_bundle(full_fixture, tmp_path)
    (bundle / "evidence/BUILD_INFO.txt").unlink()
    _assert_unsigned_refused(full_fixture, tmp_path, unsigned_root=bundle)


def test_unsigned_stage_refuses_a_missing_request_verification(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    result = _run_unsigned(full_fixture, out)
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "unsigned-verification.json").exists()

def test_attestation_stage_accepts_single_exact_environment_certificate(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    cert = _synthetic_cert_b64()
    entry = _attestation_entry(
        cert,
        source_digest=full_fixture.commit,
        signer_digest=full_fixture.commit,
    )
    path = tmp_path / "attestation.json"
    _write_json(path, [entry])
    out = tmp_path / "out"
    result = _run_attestation(full_fixture, out, path)
    assert result.returncode == 0, result.stdout + result.stderr

    verification = _read_json(out / "attestation-verification.json")
    assert verification["schema"] == 1
    assert verification["kind"] == "clipper-sign-request-attestation-verification"
    assert verification["attestation_count"] == 1
    assert verification["expected_environment"] == "clipper-release-sign-request"
    assert verification["deployment_environment"] == "clipper-release-sign-request"
    assert verification["deployment_environment_oid"] == "1.3.6.1.4.1.57264.1.23"
    assert verification["deployment_environment_source"] == (
        "attestation.bundle.verificationMaterial.certificate.rawBytes"
    )
    cert_der = base64.b64decode(cert)
    assert verification["certificate_sha256"] == hashlib.sha256(cert_der).hexdigest()
    assert verification["runner_environment"] == "github-hosted"
    assert verification["source_repository_digest"] == full_fixture.commit
    assert verification["build_signer_digest"] == full_fixture.commit
    assert verification["source_repository_ref"] == "refs/heads/main"
    assert verification["source_repository_uri"] == "https://github.com/hatermedia/clipper"
    assert verification["subject_alternative_name"].endswith(
        "/.github/workflows/release-future.yml@refs/heads/main"
    )
    assert verification["ok"] is True


def test_attestation_stage_refuses_zero_or_two_attestations(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    cert = _synthetic_cert_b64()
    entry = _attestation_entry(
        cert,
        source_digest=full_fixture.commit,
        signer_digest=full_fixture.commit,
    )
    _assert_attestation_refused(full_fixture, tmp_path / "zero", [])
    _assert_attestation_refused(full_fixture, tmp_path / "two", [entry, entry])


def test_attestation_stage_refuses_wrong_or_missing_environment_claim(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    wrong = _attestation_entry(
        _synthetic_cert_b64("other-environment"),
        source_digest=full_fixture.commit,
        signer_digest=full_fixture.commit,
    )
    _assert_attestation_refused(full_fixture, tmp_path / "wrong", [wrong])

    missing = _attestation_entry(
        _synthetic_cert_b64(include_extension=False),
        source_digest=full_fixture.commit,
        signer_digest=full_fixture.commit,
    )
    _assert_attestation_refused(full_fixture, tmp_path / "missing", [missing])

    malformed = _attestation_entry(
        "not-base64",
        source_digest=full_fixture.commit,
        signer_digest=full_fixture.commit,
    )
    _assert_attestation_refused(full_fixture, tmp_path / "malformed", [malformed])


ATTESTATION_MUTATIONS = [
    ("runner", {"runner": "self-hosted"}),
    ("source_digest", {"source_digest": "0" * 40}),
    ("signer_digest", {"signer_digest": "0" * 40}),
    ("source_ref", {"source_ref": "refs/heads/dev"}),
    (
        "signer_uri",
        {
            "signer_uri": (
                "https://github.com/hatermedia/clipper/.github/workflows/release.yml"
                "@refs/heads/main"
            )
        },
    ),
    ("source_uri", {"source_uri": "https://github.com/evil/clipper"}),
]


@pytest.mark.parametrize(
    "mutation", [item[1] for item in ATTESTATION_MUTATIONS], ids=[item[0] for item in ATTESTATION_MUTATIONS]
)
def test_attestation_stage_refuses_unpinned_certificate_identity(
    full_fixture: Fixture, tmp_path: Path, mutation: dict[str, str]
) -> None:
    values = {"source_digest": full_fixture.commit, "signer_digest": full_fixture.commit}
    values.update(mutation)
    entry = _attestation_entry(_synthetic_cert_b64(), **values)
    _assert_attestation_refused(full_fixture, tmp_path, [entry])


def test_environment_stage_accepts_exact_protection_rules(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    environment_path = tmp_path / "environment.json"
    policies_path = tmp_path / "policies.json"
    _write_json(environment_path, _environment_document())
    _write_json(policies_path, _branch_policies_document())
    out = tmp_path / "out"
    result = _run_environment(
        full_fixture, out, environment_path, policies_path
    )
    assert result.returncode == 0, result.stdout + result.stderr

    verification = _read_json(out / "environment-protection.json")
    assert verification["schema"] == 1
    assert verification["kind"] == "clipper-sign-request-environment-protection"
    assert verification["environment"] == "clipper-release-sign-request"
    assert verification["required_reviewers"] == 0
    assert verification["prevent_self_review"] is False
    assert verification["can_admins_bypass"] is False
    assert verification["protected_branches"] is False
    assert verification["custom_branch_policies"] is True
    assert verification["branch_policy_name"] == "main"
    assert verification["branch_policy_type"] == "branch"
    assert verification["protection_rule_types"] == ["branch_policy"]
    assert verification["ok"] is True


def test_environment_stage_tolerates_the_structural_rule_and_zero_wait_timer(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    environment = _environment_document()
    environment["protection_rules"] = [
        {"type": "branch_policy", "id": 7654321},
        {"type": "wait_timer", "wait_timer": 0},
    ]
    environment_path = tmp_path / "environment.json"
    policies_path = tmp_path / "policies.json"
    _write_json(environment_path, environment)
    _write_json(policies_path, _branch_policies_document())
    out = tmp_path / "out"
    result = _run_environment(full_fixture, out, environment_path, policies_path)
    assert result.returncode == 0, result.stdout + result.stderr
    verification = _read_json(out / "environment-protection.json")
    assert verification["required_reviewers"] == 0
    assert verification["prevent_self_review"] is False
    assert verification["protection_rule_types"] == ["branch_policy", "wait_timer"]


@pytest.mark.skipif(
    not PWSH, reason="PowerShell 7 ConvertFrom-Json Int64 wait_timer regression"
)
def test_environment_stage_accepts_pwsh_int64_zero_wait_timer(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    # Hosted PowerShell 7 deserializes JSON integer 0 as Int64. That is a real
    # numeric integer zero and must satisfy the same branch-only policy.
    environment = _environment_document()
    environment["protection_rules"] = [
        {"type": "branch_policy", "id": 7654321},
        {"type": "wait_timer", "wait_timer": 0},
    ]
    environment_path = tmp_path / "environment.json"
    policies_path = tmp_path / "policies.json"
    _write_json(environment_path, environment)
    _write_json(policies_path, _branch_policies_document())
    out = tmp_path / "out"
    result = _run_environment(
        full_fixture, out, environment_path, policies_path, powershell=PWSH
    )
    assert result.returncode == 0, result.stdout + result.stderr
    verification = _read_json(out / "environment-protection.json")
    assert verification["required_reviewers"] == 0
    assert verification["prevent_self_review"] is False
    assert verification["protection_rule_types"] == ["branch_policy", "wait_timer"]


@pytest.mark.skipif(
    not PWSH, reason="PowerShell 7 ConvertFrom-Json typed wait_timer regression"
)
@pytest.mark.parametrize(
    "wait_timer",
    [
        pytest.param(True, id="bool"),
        pytest.param("0", id="string"),
        pytest.param(0.0, id="float"),
        pytest.param(1, id="nonzero"),
        pytest.param(None, id="null"),
    ],
)
def test_environment_stage_refuses_non_integer_pwsh_wait_timers(
    full_fixture: Fixture, tmp_path: Path, wait_timer: object
) -> None:
    environment = _environment_document()
    environment["protection_rules"] = [
        {"type": "branch_policy", "id": 7654321},
        {"type": "wait_timer", "wait_timer": wait_timer},
    ]
    environment_path = tmp_path / "environment.json"
    policies_path = tmp_path / "policies.json"
    _write_json(environment_path, environment)
    _write_json(policies_path, _branch_policies_document())
    out = tmp_path / "out"
    result = _run_environment(
        full_fixture, out, environment_path, policies_path, powershell=PWSH
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (out / "environment-protection.json").exists()


ENVIRONMENT_MUTATIONS = [
    (
        "required_reviewers_present",
        lambda env, pol: env.__setitem__(
            "protection_rules",
            [
                {
                    "type": "required_reviewers",
                    "prevent_self_review": True,
                    "reviewers": [
                        {"type": "User", "reviewer": {"id": 123, "login": "reviewer"}}
                    ],
                }
            ],
        ),
        None,
    ),
    (
        "unknown_protection_rule",
        lambda env, pol: env.__setitem__(
            "protection_rules", [{"type": "custom_rule", "id": 1}]
        ),
        None,
    ),
    (
        "duplicate_branch_policy",
        lambda env, pol: env.__setitem__(
            "protection_rules",
            [
                {"type": "branch_policy", "id": 7654321},
                {"type": "branch_policy", "id": 7654322},
            ],
        ),
        None,
    ),
    (
        "branch_policy_without_id",
        lambda env, pol: env.__setitem__(
            "protection_rules", [{"type": "branch_policy"}]
        ),
        None,
    ),
    (
        "nonzero_wait_timer",
        lambda env, pol: env.__setitem__(
            "protection_rules",
            [{"type": "branch_policy", "id": 7654321}, {"type": "wait_timer", "wait_timer": 5}],
        ),
        None,
    ),
    (
        "missing_wait_timer_value",
        lambda env, pol: env.__setitem__(
            "protection_rules",
            [{"type": "branch_policy", "id": 7654321}, {"type": "wait_timer"}],
        ),
        None,
    ),
    (
        "boolean_wait_timer",
        lambda env, pol: env.__setitem__(
            "protection_rules",
            [{"type": "branch_policy", "id": 7654321}, {"type": "wait_timer", "wait_timer": False}],
        ),
        None,
    ),
    (
        "string_wait_timer",
        lambda env, pol: env.__setitem__(
            "protection_rules",
            [{"type": "branch_policy", "id": 7654321}, {"type": "wait_timer", "wait_timer": "0"}],
        ),
        None,
    ),
    (
        "float_wait_timer",
        lambda env, pol: env.__setitem__(
            "protection_rules",
            [{"type": "branch_policy", "id": 7654321}, {"type": "wait_timer", "wait_timer": 0.0}],
        ),
        None,
    ),
    (
        "admin_bypass",
        lambda env, pol: env.__setitem__("can_admins_bypass", True),
        None,
    ),
    (
        "admin_bypass_missing",
        lambda env, pol: env.pop("can_admins_bypass"),
        None,
    ),
    (
        "protected_branches",
        lambda env, pol: env["deployment_branch_policy"].__setitem__("protected_branches", True),
        None,
    ),
    (
        "no_custom_policies",
        lambda env, pol: env["deployment_branch_policy"].__setitem__("custom_branch_policies", False),
        None,
    ),
    (
        "no_branch_policy",
        lambda env, pol: env.__setitem__("deployment_branch_policy", None),
        None,
    ),
    (
        "wrong_branch_name",
        None,
        lambda env, pol: pol["branch_policies"][0].__setitem__("name", "dev"),
    ),
    (
        "wrong_branch_type",
        None,
        lambda env, pol: pol["branch_policies"][0].__setitem__("type", "tag"),
    ),
    (
        "extra_branch_policy",
        None,
        lambda env, pol: (
            pol.__setitem__("total_count", 2),
            pol["branch_policies"].append({"id": 2, "name": "dev", "type": "branch"}),
        ),
    ),
]


@pytest.mark.parametrize(
    "env_mutation,policy_mutation",
    [item[1:] for item in ENVIRONMENT_MUTATIONS],
    ids=[item[0] for item in ENVIRONMENT_MUTATIONS],
)
def test_environment_stage_refuses_rule_mutations(
    full_fixture: Fixture,
    tmp_path: Path,
    env_mutation: Callable[[dict, dict], None] | None,
    policy_mutation: Callable[[dict, dict], None] | None,
) -> None:
    environment = _environment_document()
    policies = _branch_policies_document()
    if env_mutation:
        env_mutation(environment, policies)
    if policy_mutation:
        policy_mutation(environment, policies)
    _assert_environment_refused(full_fixture, tmp_path, environment, policies)


def test_deployment_and_status_accept_exact_approval_provenance(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    deployments_path = tmp_path / "deployments.json"
    _write_json(deployments_path, _deployment_document(full_fixture, ref="main"))
    out = tmp_path / "out"
    result = _run_deployment(full_fixture, out, deployments_path)
    assert result.returncode == 0, result.stdout + result.stderr
    selection = _read_json(out / "deployment-selection.json")
    assert selection["kind"] == "clipper-sign-request-deployment-selection"
    assert selection["environment"] == "clipper-release-sign-request"
    assert selection["source_commit"] == full_fixture.commit
    assert selection["run_id"] == BUILD_RUN_ID
    assert selection["job_id"] == "2"
    assert selection["deployment_id"] == "555"
    assert selection["deployment_ref"] == "main"

    statuses_path = tmp_path / "statuses.json"
    _write_json(statuses_path, _deployment_statuses_document(full_fixture))
    result = _run_deployment_status(
        full_fixture, out, out / "deployment-selection.json", statuses_path
    )
    assert result.returncode == 0, result.stdout + result.stderr
    proof = _read_json(out / "deployment-proof.json")
    assert proof["kind"] == "clipper-sign-request-deployment-proof"
    assert proof["environment"] == "clipper-release-sign-request"
    assert proof["source_commit"] == full_fixture.commit
    assert proof["run_id"] == BUILD_RUN_ID
    assert proof["job_id"] == "2"
    assert proof["deployment_id"] == "555"
    assert proof["status_state"] == "success"
    assert proof["status_url"] == (
        f"https://github.com/hatermedia/clipper/actions/runs/{BUILD_RUN_ID}/job/2"
    )
    assert proof["status_url_kind"] == "job"
    assert proof["ok"] is True


def test_deployment_accepts_exact_refs_heads_main_and_run_url(
    full_fixture: Fixture, tmp_path: Path
) -> None:
    deployments_path = tmp_path / "deployments.json"
    _write_json(
        deployments_path, _deployment_document(full_fixture, ref="refs/heads/main")
    )
    out = tmp_path / "out"
    result = _run_deployment(full_fixture, out, deployments_path)
    assert result.returncode == 0, result.stdout + result.stderr

    statuses_path = tmp_path / "statuses.json"
    run_url = f"https://github.com/hatermedia/clipper/actions/runs/{BUILD_RUN_ID}"
    _write_json(
        statuses_path,
        _deployment_statuses_document(full_fixture, url=run_url, field="target_url"),
    )
    result = _run_deployment_status(
        full_fixture, out, out / "deployment-selection.json", statuses_path
    )
    assert result.returncode == 0, result.stdout + result.stderr
    proof = _read_json(out / "deployment-proof.json")
    assert proof["status_url"] == run_url
    assert proof["status_url_field"] == "target_url"
    assert proof["status_url_kind"] == "run"


@pytest.mark.parametrize(
    "deployments",
    [
        pytest.param(
            lambda fixture: _deployment_document(
                fixture, environment="other-environment"
            ),
            id="wrong_environment",
        ),
        pytest.param(
            lambda fixture: _deployment_document(fixture, sha="0" * 40),
            id="wrong_sha",
        ),
        pytest.param(
            lambda fixture: _deployment_document(fixture, ref="refs/heads/dev"),
            id="wrong_ref",
        ),
        pytest.param(
            lambda fixture: _deployment_document(fixture)
            + _deployment_document(fixture, deployment_id=556),
            id="ambiguous",
        ),
        pytest.param(
            lambda fixture: [{"environment": "clipper-release-sign-request", "ref": "main", "sha": fixture.commit}],
            id="missing_id",
        ),
    ],
)
def test_deployment_stage_refuses_wrong_or_ambiguous_records(
    full_fixture: Fixture, tmp_path: Path, deployments
) -> None:
    _assert_deployment_refused(full_fixture, tmp_path, deployments(full_fixture))


@pytest.mark.parametrize(
    "statuses",
    [
        pytest.param(
            lambda fixture: _deployment_statuses_document(fixture, state="failure"),
            id="non_success",
        ),
        pytest.param(
            lambda fixture: _deployment_statuses_document(
                fixture,
                url=f"https://github.com/hatermedia/clipper/actions/runs/{BUILD_RUN_ID}/job/999",
            ),
            id="wrong_job",
        ),
        pytest.param(
            lambda fixture: _deployment_statuses_document(
                fixture,
                url=f"https://github.com/hatermedia/clipper/actions/runs/999/job/2",
            ),
            id="wrong_run",
        ),
        pytest.param(
            lambda fixture: _deployment_statuses_document(
                fixture, environment="other-environment"
            ),
            id="wrong_status_environment",
        ),
        pytest.param(
            lambda fixture: _deployment_statuses_document(fixture)
            + _deployment_statuses_document(fixture, status_id=9002),
            id="ambiguous_success",
        ),
        pytest.param(lambda fixture: [], id="no_statuses"),
    ],
)
def test_deployment_status_stage_refuses_wrong_or_ambiguous_success(
    full_fixture: Fixture, tmp_path: Path, statuses
) -> None:
    _assert_deployment_status_refused(full_fixture, tmp_path, statuses(full_fixture))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _job_block(workflow: str, name: str) -> str:
    marker = f"\n  {name}:\n"
    start = workflow.index(marker) + len(marker)
    match = re.search(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", workflow[start:])
    end = start + match.start() if match else len(workflow)
    return workflow[start:end]


def _step_run(workflow: str, step_name: str) -> str:
    marker = f"- name: {step_name}"
    start = workflow.index(marker)
    run = workflow.index("run: |", start)
    body_start = workflow.index("\n", run) + 1
    body: list[str] = []
    for line in workflow[body_start:].splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line[10:] if line.startswith(" " * 10) else "")
    return "\n".join(body)


def test_response_workflow_is_manual_read_only_and_exact() -> None:
    workflow = _read(WORKFLOW)
    assert "on:\n  workflow_dispatch:" in workflow
    assert "\npush:" not in workflow
    assert "\ntags:" not in workflow
    assert "schedule:" not in workflow
    assert "pull_request:" not in workflow
    assert "workflow_run:" not in workflow
    assert (
        "run-name: Clipper release response "
        "${{ inputs.build_run_id }} ${{ inputs.request_sha256 }}" in workflow
    )
    assert "permissions:\n  contents: read\n  actions: read\n  attestations: read" in workflow
    assert "contents: write" not in workflow
    assert "runs-on: windows-latest" in workflow
    assert "EXPECTED_MAINTAINER: ${{ vars.CLIPPER_RELEASE_MAINTAINER }}" in workflow
    for name in ("build_run_id", "request_sha256", "signature_hex"):
        assert f"      {name}:" in workflow, name

    gate = _step_run(workflow, "Enforce manual main dispatch and exact input shapes")
    for fragment in (
        "workflow_dispatch",
        "refs/heads/main",
        "github-hosted",
        "^[0-9a-f]{40}$",
        "^[0-9a-f]{64}$",
        "^[0-9a-f]{128}$",
        "^[1-9][0-9]*$",
        "GITHUB_RUN_ATTEMPT",
        "CLIPPER_RELEASE_MAINTAINER",
        "GITHUB_ACTOR",
        "GITHUB_TRIGGERING_ACTOR",
        "trusted maintainer",
    ):
        assert fragment in gate, fragment


def test_response_workflow_preflights_gh_features_and_records_version() -> None:
    workflow = _read(WORKFLOW)
    preflight = _step_run(
        workflow, "Require gh attestation features and record the actual version"
    )
    for fragment in (
        "gh version",
        "gh attestation verify --help",
        "gh-preflight.json",
        "gh_version",
        "gh_version_text",
        "features",
        "missing required attestation flags",
        "--signer-workflow",
        "--signer-digest",
        "--source-ref",
        "--source-digest",
        "--deny-self-hosted-runners",
        "--bundle",
        "--format",
    ):
        assert fragment in preflight, fragment
    assert "2.102.0" not in preflight
    assert "[version]" not in preflight


def test_response_workflow_documents_the_exact_main_freeze() -> None:
    workflow = _read(WORKFLOW)
    script = _read(SCRIPT)
    assert "Exact main freeze" in workflow
    assert "Main must not advance" in workflow
    assert "Real sign-request runtime proof remains pending" in workflow
    assert "Exact main freeze" in script
    assert "Main must not advance" in script
    assert "Real sign-request runtime proof remains pending" in script


def test_response_workflow_publishes_consumables_only_after_both_qa() -> None:
    workflow = _read(WORKFLOW)
    packaged_at = workflow.index("Run packaged QA harness")
    signed_at = workflow.index("Upload exact signed response bundle")
    plan_at = workflow.index("Upload exact release plan for the later publisher")
    provenance_at = workflow.index("Write response provenance record")
    assert packaged_at < signed_at < provenance_at
    assert packaged_at < plan_at < provenance_at

    environment_at = workflow.index(
        "Verify the exact protected sign-request environment rules"
    )
    unsigned_at = workflow.index("Download the exact unsigned artifact by run and name")
    assert environment_at < unsigned_at


def test_response_workflow_reads_the_exact_original_run_and_artifact() -> None:
    workflow = _read(WORKFLOW)
    metadata = _step_run(
        workflow, "Read original run metadata and download the exact request artifact"
    )
    for fragment in (
        "gh api",
        "actions/runs/$env:INPUT_BUILD_RUN_ID",
        "jobs?per_page=100",
        "artifacts?per_page=100",
        "actions/workflows/release-future.yml",
        "clipper-sign-request-$env:INPUT_BUILD_RUN_ID-1",
        "gh run download",
    ):
        assert fragment in metadata, fragment

    request_step = _step_run(workflow, "Read and authenticate the sign request")
    assert "read-sign-request.ps1" in request_step
    assert "-Stage request" in request_step
    assert "-ExpectedMaintainer $env:EXPECTED_MAINTAINER" in request_step
    assert "request-verification.json" in request_step

    script = _read(SCRIPT)
    for fragment in (
        "Original run is not completed",
        "Original run did not succeed",
        "Original run is not the first attempt",
        "previous attempt URL",
        "Original run was not dispatched from main",
        "Original run head SHA does not equal the response dispatch SHA",
        "Original run actor",
        "Original run triggering actor",
        "Clipper release request [0-9a-f]{32}",
        "ExpectedMaintainer",
        "release-future.yml@refs/heads/main",
        ".github/workflows/release-future.yml'",
        "Test-ExactRunPath",
        "$workflow.name -ceq 'release-future'",
        "$run.workflow_id -ceq [string]$workflow.id",
        "workflow registry id is not positive numeric",
        "The protected sign-request job did not succeed",
        "clipper-sign-request-$BuildRunId-1",
        "request.attestation.jsonl",
        "request.json raw bytes do not match request_sha256",
        "The per-run unsigned artifact id does not match the request",
        "sha256:$([string]$request.unsigned_artifact_digest)",
        "Exact main freeze",
    ):
        assert fragment in script, fragment

    # The live API reports the custom run title in run.name; a literal workflow
    # name comparison here is the deterministic live failure this test guards.
    assert "$run.name -ceq 'release-future'" not in script
    assert "Original run is not the release-future workflow" not in script

    assert "Main must not advance" in workflow
    assert "Exact main freeze" in workflow


def test_response_workflow_separates_request_sha_from_archive_zip_digest() -> None:
    workflow = _read(WORKFLOW)
    archive = _step_run(
        workflow, "Verify the request archive zip digest against GitHub's API digest"
    )
    for fragment in (
        "curl.exe",
        "Authorization: Bearer $env:GH_TOKEN",
        "Get-FileHash",
        "request_artifact_id",
        "request_artifact_digest",
        "request archive zip digest does not match the GitHub API digest",
    ):
        assert fragment in archive, fragment

    read_at = workflow.index("Read and authenticate the sign request")
    archive_at = workflow.index(
        "Verify the request archive zip digest against GitHub's API digest"
    )
    attest_at = workflow.index(
        "Verify request.json GitHub attestation at the exact source"
    )
    assert read_at < archive_at < attest_at


def test_response_workflow_verifies_attestation_before_any_plan_mapping() -> None:
    workflow = _read(WORKFLOW)
    attest = _step_run(
        workflow, "Verify request.json GitHub attestation at the exact source"
    )
    for fragment in (
        "gh attestation verify",
        "--bundle",
        "--signer-workflow",
        "hatermedia/clipper/.github/workflows/release-future.yml",
        "--signer-digest $env:GITHUB_SHA",
        "--source-ref refs/heads/main",
        "--source-digest $env:GITHUB_SHA",
        "--deny-self-hosted-runners",
        "attestation-verify.json",
        "-Stage attestation",
        "-AttestationJsonPath",
    ):
        assert fragment in attest, fragment

    deployment = _step_run(
        workflow, "Verify exact protected approval deployment for the sign-request job"
    )
    for fragment in (
        "curl.exe",
        "api.github.com/repos",
        "deployments?environment=clipper-release-sign-request",
        "deployment-selection.json",
        "deployment-statuses.json",
        "-Stage deployment",
        "-Stage deployment-status",
        "sign_request_job_id",
    ):
        assert fragment in deployment, fragment

    environment = _step_run(
        workflow, "Verify the exact protected sign-request environment rules"
    )
    for fragment in (
        "curl.exe",
        "api.github.com/repos",
        "environments/clipper-release-sign-request",
        "deployment-branch-policies",
        "-Stage environment",
        "-EnvironmentJsonPath",
        "without credentials",
        "fails closed",
    ):
        assert fragment in environment, fragment

    attest_at = workflow.index("Verify request.json GitHub attestation at the exact source")
    deployment_at = workflow.index(
        "Verify exact protected approval deployment for the sign-request job"
    )
    environment_at = workflow.index(
        "Verify the exact protected sign-request environment rules"
    )
    export_at = workflow.index("Export verified plan inputs only after attestation")
    import_at = workflow.index("Import the signature-only response into the exact unsigned bundle")
    assert attest_at < deployment_at < environment_at < export_at < import_at
    export = _step_run(workflow, "Export verified plan inputs only after attestation")
    for name in (
        "INPUT_SOURCE_COMMIT",
        "INPUT_VERSION",
        "INPUT_MODE",
        "INPUT_RELEASE_TAG",
        "INPUT_BASE_VERSION",
        "INPUT_BASE_RELEASE_TAG",
        "INPUT_BASE_MANIFEST_SHA256",
        "INPUT_BASE_CHECKSUMS_SHA256",
        "INPUT_BASE_SIGNATURE_SHA256",
        "INPUT_BASE_PORTABLE_SHA256",
    ):
        assert name in export, name


def test_response_workflow_imports_only_a_signature_and_binds_sums() -> None:
    workflow = _read(WORKFLOW)
    step = _step_run(
        workflow, "Import the signature-only response into the exact unsigned bundle"
    )
    for fragment in (
        "import-checksum-signature.ps1",
        "-SignatureHex $env:INPUT_SIGNATURE_HEX",
        "-ChecksumsSha256 $env:EXPECTED_CHECKSUMS_SHA256",
        "-PlanSha256 $env:EXPECTED_PLAN_SHA256",
        "-ExpectedPublicKey $env:EXPECTED_PUBLIC_KEY",
        "no unsigned fallback",
    ):
        assert fragment in step, fragment

    assert "CLIPPER_SIGNING_KEY" not in workflow
    assert "secrets." not in workflow
    assert "environment:" not in workflow

    binding = _step_run(
        workflow, "Assert the imported signature binds the expected checksum bytes"
    )
    for fragment in (
        "detached-signature-import",
        "external-detached",
        "checksums_sha256",
        "signature_file",
        "129",
        "^[0-9a-f]{128}",
        "Importing the signature mutated the checksum bytes",
    ):
        assert fragment in binding, fragment


def test_response_workflow_reuses_signed_qa_without_a_runner_key() -> None:
    workflow = _read(WORKFLOW)
    static = _step_run(workflow, "Verify signed release artifacts")
    assert "verify-signed-release.ps1" in static
    assert "-SignedRoot" in static
    assert "-PlanSha256 $env:EXPECTED_PLAN_SHA256" in static

    packaged = _step_run(workflow, "Run packaged QA harness")
    for fragment in (
        "qa-packaged\\run.ps1",
        "qa-packaged-report.json",
        "compact_runtime",
        "base_authenticated",
        "automatic_full_fallback",
        "launcher_parity",
        "sentinels_preserved",
    ):
        assert fragment in packaged, fragment

    base = _step_run(
        workflow, "Download exact public compact base assets for packaged QA"
    )
    assert "if: steps.read-request.outputs.mode == 'compact'" in workflow
    assert "gh release download" in base
    assert "Remove-Item Env:\\GH_TOKEN" in base
    assert "GH_TOKEN: ${{ github.token }}" in workflow


def test_response_workflow_uploads_exact_outputs_and_provenance() -> None:
    workflow = _read(WORKFLOW)
    assert (
        "name: clipper-${{ steps.read-request.outputs.version }}-${{ steps.read-request.outputs.mode }}-signed"
        in workflow
    )
    assert (
        "name: clipper-${{ steps.read-request.outputs.version }}-${{ steps.read-request.outputs.mode }}-qa"
        in workflow
    )
    assert (
        "name: clipper-${{ steps.read-request.outputs.version }}-${{ steps.read-request.outputs.mode }}-qa-packaged"
        in workflow
    )
    assert (
        "name: clipper-sign-response-${{ github.event.inputs.build_run_id }}-1"
        in workflow
    )
    assert "name: clipper-release-plan" in workflow

    provenance = _step_run(workflow, "Write response provenance record")
    for fragment in (
        "kind           = 'clipper-sign-response'",
        "status          = $status",
        "'verified'",
        "'partial'",
        "original_build",
        "run_id",
        "head_sha",
        "triggering_actor",
        "display_title",
        "request_id",
        "artifact_digest",
        "attestation_verified",
        "attestation",
        "environment_protection",
        "deployment",
        "deployment_record",
        "deployment_status",
        "request_archive_digest",
        "attestation_environment",
        "checksums_sha_binding",
        "checks",
        "runtime_proof",
        "sign_request_job_id",
        "tooling",
        "gh_version",
        "tooling_preflight",
        "response",
        "dispatch_sha",
        "signed_outputs",
        "qa",
        "created_at_utc",
    ):
        assert fragment in provenance, fragment

    assert "response-provenance.json" in provenance
    assert "clipper-sign-response-" in workflow


def test_response_workflow_has_no_write_publish_or_secret_path() -> None:
    workflow = _read(WORKFLOW)
    for forbidden in (
        "contents: write",
        "CLIPPER_SIGNING_KEY",
        "secrets.",
        "git push",
        "git tag",
        "gh release create",
        "gh release upload",
        "--clobber",
        "build_installer.ps1",
        "build_desktop.ps1",
        "pip install",
        "deployments: read",
        "deployments: write",
    ):
        assert forbidden not in workflow, forbidden

    uses = re.findall(r"(?m)^\s+uses: ([^\n]+)$", workflow)
    assert uses, "no action pins found"
    for entry in uses:
        assert re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}( # v[0-9.]+)?", entry
        ), entry


def test_validator_is_exact_schema_and_data_only() -> None:
    script = _read(SCRIPT)
    assert "clipper-sign-request" in script
    assert "Assert-ExactFields" in script
    assert "request.attestation.jsonl" in script
    assert "Assert-ArtifactMetadata" in script
    assert "request_artifact_digest" in script
    assert "request_sha256" in script
    assert "unsigned_artifact_digest" in script
    assert "Assert-ReleaseChecksumSet" in script
    assert "Assert-SourceTree" in script
    assert "Assert-ReleaseContext -ForbidSigningKey" in script
    assert "src/clipper" not in script
    assert "1.3.6.1.4.1.57264.1.23" in script
    assert "Get-CertificateEnvironment" in script
    assert "required_reviewers" in script
    assert "prevent_self_review" in script
    assert "can_admins_bypass" in script
    assert "protection_rule_types" in script
    assert "allowedRuleTypes" in script
    assert "branch_policy" in script
    assert "custom_branch_policies" in script
    assert "branch_policies" in script
    assert "build_actor" in script
    assert "build_triggering_actor" in script
    assert "build_display_title" in script
    assert "attestation-verification.json" in script
    assert "environment-protection.json" in script
    assert "deployment-selection.json" in script
    assert "deployment-proof.json" in script
    assert "Get-DeploymentStatusUrlMatch" in script
    assert "https://github.com/$Repository/actions/runs" in script
    assert "sign_request_job_id" in script
    assert "deployment_environment_oid" in script
    assert "sourceRepositoryURI" in script
    for field in (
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
    ):
        assert f"'{field}'" in script, field


def test_validator_parses() -> None:
    command = (
        "$errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', "
        "[ref]$null, [ref]$errors); "
        "if ($errors.Count) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }; "
        "exit 0"
    )
    result = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr






