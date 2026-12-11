"""Pure synthetic tests for the detached signature import helper.

These tests build a throwaway source tree and an unsigned release bundle under
the pytest temp directory. They use a synthetic Ed25519 seed generated in-process
and never read the real signing key, a real release artifact, GitHub, an
installer, the app, or any network location.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from clipper import signing  # noqa: E402

SCRIPT = ROOT / ".github" / "release" / "import-checksum-signature.ps1"
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")

pytestmark = pytest.mark.skipif(
    os.name != "nt" or not POWERSHELL,
    reason="the import helper runs on the Windows release runner",
)

VERSION = "0.9.14"
MODE = "full-only"
SEED = bytes.fromhex("5c" * 32)
PUBLIC_KEY = signing.public_key(SEED).hex()

SOURCE_FILES = (
    ".github/release/release-common.ps1",
    ".github/release/resolve-release-plan.ps1",
    ".github/release/assert-release-plan.ps1",
    ".github/release/collect-build-bundle.ps1",
    ".github/release/sign-checksums.ps1",
    ".github/release/verify-signed-release.ps1",
    ".github/release/publish-release.ps1",
    ".github/release/import-checksum-signature.ps1",
    ".github/workflows/release-future.yml",
    ".github/workflows/release-publish.yml",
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
            "user.name=Import Test",
            "-c",
            "user.email=import@example.invalid",
        ]
    result = subprocess.run(
        [*command, *args], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


@dataclass(frozen=True)
class Fixture:
    source: Path
    bundle: Path
    runner_temp: Path
    commit: str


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
    _git(source, "commit", "-q", "-m", "synthetic release source")
    return source, _git(source, "rev-parse", "HEAD")


def _build_bundle(root: Path, commit: str, manifest: bytes) -> tuple[Path, str, str]:
    bundle = root / "bundle"
    release = bundle / "release"
    evidence = bundle / "evidence"
    source_dir = release / "ffmpeg-source"
    release.mkdir(parents=True)
    evidence.mkdir(parents=True)
    source_dir.mkdir()

    artifacts = {
        f"ClipperSetup-{VERSION}.exe": b"synthetic-installer",
        f"clipper-{VERSION}-windows-x64-native.zip": b"synthetic-portable",
        f"ClipperManifest-{VERSION}.json": b'{"synthetic": true}\n',
        "FFMPEG_SOURCE_MANIFEST.txt": manifest,
    }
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

    build_report = {
        "schema": 1,
        "kind": "clipper-unsigned-build",
        "repository": "hatermedia/clipper",
        "source_commit": commit,
        "version": VERSION,
        "mode": MODE,
        "base_version": None,
        "public_key": PUBLIC_KEY,
        "plan_sha256": "",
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
        "launcher": {"entry": "ClipperLauncher.exe", "pinned_public_keys": [PUBLIC_KEY]},
        "built_at_utc": "2026-12-11T00:00:00Z",
    }

    plan = {
        "schema": 1,
        "kind": "clipper-release-plan",
        "repository": "hatermedia/clipper",
        "source_commit": commit,
        "version": VERSION,
        "release_tag": f"v{VERSION}",
        "mode": MODE,
        "base": None,
        "public_key": PUBLIC_KEY,
        "release_notes": f"docs/RELEASE_NOTES_v{VERSION}.md",
        "main_dispatch_sha": commit,
        "workflow_ref": "hatermedia/clipper/.github/workflows/release-future.yml@refs/heads/main",
        "run_id": "1",
        "run_attempt": "1",
        "planned_at_utc": "2026-12-11T00:00:00Z",
    }
    plan_bytes = (json.dumps(plan, indent=2) + "\n").encode("utf-8")
    _write(evidence / "release-plan.json", plan_bytes)
    plan_sha = _sha(plan_bytes)

    build_report["plan_sha256"] = plan_sha
    _write(
        evidence / "build-report.json",
        (json.dumps(build_report, indent=2) + "\n").encode("utf-8"),
    )
    _write(
        evidence / "BUILD_INFO.txt",
        f"Clipper {VERSION}\nCommit: {commit}\n".encode("utf-8"),
    )
    return bundle, plan_sha, sums_sha


@pytest.fixture(scope="module")
def fixture(tmp_path_factory: pytest.TempPathFactory) -> Fixture:
    root = tmp_path_factory.mktemp("clipper-import")
    source, commit = _build_source(root)
    manifest = (source / "packaging/FFMPEG_SOURCE_MANIFEST.txt").read_bytes()
    bundle, plan_sha, _sums_sha = _build_bundle(root, commit, manifest)
    runner_temp = root / "runner-temp"
    runner_temp.mkdir()
    return Fixture(source=source, bundle=bundle, runner_temp=runner_temp, commit=commit)


def _clone(fixture: Fixture, tmp_path: Path) -> tuple[Path, str, str]:
    bundle = tmp_path / "bundle"
    shutil.copytree(fixture.bundle, bundle)
    plan_sha = _sha((bundle / "evidence/release-plan.json").read_bytes())
    sums_sha = _sha((bundle / f"release/SHA256SUMS-{VERSION}.txt").read_bytes())
    return bundle, plan_sha, sums_sha


def _signature(bundle: Path, seed: bytes = SEED) -> str:
    data = (bundle / f"release/SHA256SUMS-{VERSION}.txt").read_bytes()
    return signing.sign(seed, data).hex()


def _signature_sha(signature: str) -> str:
    return _sha((signature + "\n").encode("ascii"))


def _env(fixture: Fixture, overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for name in ("CLIPPER_SIGNING_KEY", "CLIPPER_SIGN_SOURCE", "CLIPPER_SIGN_KEY_PATH"):
        env.pop(name, None)
    env.update(
        {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REPOSITORY": "hatermedia/clipper",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": fixture.commit,
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Windows",
            "RUNNER_TEMP": str(fixture.runner_temp),
            "SOURCE_COMMIT": fixture.commit,
            "EXPECTED_PUBLIC_KEY": PUBLIC_KEY,
            "INPUT_SOURCE_COMMIT": fixture.commit,
            "INPUT_VERSION": VERSION,
            "INPUT_MODE": MODE,
            "INPUT_RELEASE_TAG": f"v{VERSION}",
            "INPUT_BASE_VERSION": "",
            "INPUT_BASE_RELEASE_TAG": "",
            "INPUT_BASE_MANIFEST_SHA256": "",
            "INPUT_BASE_CHECKSUMS_SHA256": "",
            "INPUT_BASE_SIGNATURE_SHA256": "",
            "INPUT_BASE_PORTABLE_SHA256": "",
        }
    )
    if overrides:
        env.update(overrides)
    return env


def _run(
    fixture: Fixture,
    bundle: Path,
    *,
    signature: str | None = None,
    checksums_sha: str | None = None,
    signature_sha: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    signature = signature if signature is not None else _signature(bundle)
    checksums_sha = (
        checksums_sha
        if checksums_sha is not None
        else _sha((bundle / f"release/SHA256SUMS-{VERSION}.txt").read_bytes())
    )
    args = [
        str(POWERSHELL),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-SignedRoot",
        str(bundle),
        "-Version",
        VERSION,
        "-Mode",
        MODE,
        "-ExpectedPublicKey",
        PUBLIC_KEY,
        "-SourceRoot",
        str(fixture.source),
        "-PlanSha256",
        _sha((bundle / "evidence/release-plan.json").read_bytes()),
        "-SignatureHex",
        signature,
        "-ChecksumsSha256",
        checksums_sha,
    ]
    if signature_sha is not None:
        args += ["-SignatureSha256", signature_sha]
    return subprocess.run(
        args,
        cwd=fixture.source,
        env=env or _env(fixture),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _assert_refused(
    fixture: Fixture,
    bundle: Path,
    *,
    signature: str | None = None,
    checksums_sha: str | None = None,
    signature_sha: str | None = None,
    env: dict[str, str] | None = None,
) -> None:
    result = _run(
        fixture,
        bundle,
        signature=signature,
        checksums_sha=checksums_sha,
        signature_sha=signature_sha,
        env=env,
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert not (bundle / "evidence/signing-report.json").exists()
    assert not (bundle / f"release/SHA256SUMS-{VERSION}.txt.sig").exists()


def test_import_writes_the_same_report_schema(
    fixture: Fixture, tmp_path: Path
) -> None:
    bundle, _plan_sha, sums_sha = _clone(fixture, tmp_path)
    signature = _signature(bundle)
    result = _run(
        fixture,
        bundle,
        signature=signature,
        checksums_sha=sums_sha,
        signature_sha=_signature_sha(signature),
    )
    assert result.returncode == 0, result.stdout + result.stderr

    sig_path = bundle / f"release/SHA256SUMS-{VERSION}.txt.sig"
    assert sig_path.read_bytes() == (signature + "\n").encode("ascii")
    assert sig_path.stat().st_size == 129
    assert (bundle / f"release/SHA256SUMS-{VERSION}.txt").read_bytes() == (
        fixture.bundle / f"release/SHA256SUMS-{VERSION}.txt"
    ).read_bytes()

    report = json.loads(
        (bundle / "evidence/signing-report.json").read_text(encoding="utf-8")
    )
    assert set(report) == {
        "schema",
        "kind",
        "repository",
        "source_commit",
        "version",
        "mode",
        "base_version",
        "public_key",
        "plan_sha256",
        "build_report_sha256",
        "checksums_sha256",
        "signature_sha256",
        "signature_file",
        "key_interface",
        "key_source",
        "signed",
        "signed_at_utc",
    }
    assert report["schema"] == 1
    assert report["kind"] == "clipper-signing-report"
    assert report["signed"] is True
    assert report["source_commit"] == fixture.commit
    assert report["version"] == VERSION
    assert report["mode"] == MODE
    assert report["base_version"] is None
    assert report["public_key"] == PUBLIC_KEY
    assert report["plan_sha256"] == _sha(
        (bundle / "evidence/release-plan.json").read_bytes()
    )
    assert report["build_report_sha256"] == _sha(
        (bundle / "evidence/build-report.json").read_bytes()
    )
    assert report["checksums_sha256"] == sums_sha
    assert report["signature_sha256"] == _signature_sha(signature)
    assert report["signature_file"] == f"SHA256SUMS-{VERSION}.txt.sig"
    assert report["key_interface"] == "detached-signature-import"
    assert report["key_source"] == "external-detached"
    assert report["signed_at_utc"].endswith("Z")


@pytest.mark.parametrize(
    "signature",
    [
        pytest.param("A" * 128, id="uppercase"),
        pytest.param("5c" * 63, id="short"),
        pytest.param("zz" * 64, id="non-hex"),
        pytest.param(("5c" * 64) + "\n", id="trailing-newline"),
    ],
)
def test_import_refuses_malformed_signature(
    fixture: Fixture, tmp_path: Path, signature: str
) -> None:
    bundle, _plan_sha, sums_sha = _clone(fixture, tmp_path)
    _assert_refused(fixture, bundle, signature=signature, checksums_sha=sums_sha)


def test_import_refuses_wrong_key(fixture: Fixture, tmp_path: Path) -> None:
    bundle, _plan_sha, sums_sha = _clone(fixture, tmp_path)
    _assert_refused(
        fixture,
        bundle,
        signature=_signature(bundle, seed=bytes.fromhex("22" * 32)),
        checksums_sha=sums_sha,
    )


def test_import_refuses_wrong_checksums_digest(
    fixture: Fixture, tmp_path: Path
) -> None:
    bundle, _plan_sha, _sums_sha = _clone(fixture, tmp_path)
    _assert_refused(fixture, bundle, checksums_sha="0" * 64)


def test_import_refuses_wrong_signature_digest(
    fixture: Fixture, tmp_path: Path
) -> None:
    bundle, _plan_sha, sums_sha = _clone(fixture, tmp_path)
    _assert_refused(fixture, bundle, checksums_sha=sums_sha, signature_sha="0" * 64)


def test_import_refuses_tampered_checksums(
    fixture: Fixture, tmp_path: Path
) -> None:
    bundle, _plan_sha, sums_sha = _clone(fixture, tmp_path)
    sums_path = bundle / f"release/SHA256SUMS-{VERSION}.txt"
    _write(sums_path, sums_path.read_bytes() + b"\n")
    _assert_refused(fixture, bundle, checksums_sha=sums_sha)


def test_import_refuses_preexisting_signature(
    fixture: Fixture, tmp_path: Path
) -> None:
    bundle, _plan_sha, sums_sha = _clone(fixture, tmp_path)
    sig_path = bundle / f"release/SHA256SUMS-{VERSION}.txt.sig"
    original = (b"0" * 128) + b"\n"
    sig_path.write_bytes(original)
    result = _run(fixture, bundle, checksums_sha=sums_sha)
    assert result.returncode != 0
    assert sig_path.read_bytes() == original
    assert not (bundle / "evidence/signing-report.json").exists()


def test_import_refuses_a_present_signing_key(
    fixture: Fixture, tmp_path: Path
) -> None:
    bundle, _plan_sha, sums_sha = _clone(fixture, tmp_path)
    _assert_refused(
        fixture,
        bundle,
        checksums_sha=sums_sha,
        env=_env(fixture, {"CLIPPER_SIGNING_KEY": "00" * 32}),
    )


def test_import_script_parses() -> None:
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
