"""Shared helpers for the fallback-interlock fixture lane.

Everything here is QA-owned. The only product code imported is
``clipper.update_activate`` (the shipped byte lock and journal), which is the
subject under test. No release build, signing key, network or product edit is
involved.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import build_fixture

HERE = Path(__file__).resolve().parent
FALLBACK_ROOT = HERE.parent
QA_ROOT = FALLBACK_ROOT.parent
SCRIPTS = FALLBACK_ROOT / "scripts"
HELPER_SPEC = SCRIPTS / "helper_spec.ps1"
WORKSPACE = QA_ROOT.parent

CLAIM_ID = "0123456789abcdef0123456789abcdef"
OTHER_CLAIM_ID = "fedcba9876543210fedcba9876543210"
BASE_VERSION = "0.9.11"
TARGET_VERSION = os.environ.get("CLIPPER_QA_TARGET_VERSION", "0.9.99")
PAYLOAD = b"clipper-qa-fixture-payload/1\r\n"


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #
def source_root() -> Path:
    explicit = os.environ.get("CLIPPER_SOURCE_ROOT")
    if explicit:
        candidate = Path(explicit).resolve()
        if not (candidate / "packaging" / "clipper.nsi").is_file():
            raise RuntimeError(
                f"CLIPPER_SOURCE_ROOT={explicit} does not contain packaging/clipper.nsi"
            )
        return candidate
    candidates = (
        WORKSPACE / "source",
        QA_ROOT.parent / "clipper-next-updater",
        Path.home() / "AppData" / "Local" / "Temp" / "opencode" / "clipper-next-updater",
    )
    for candidate in candidates:
        if (candidate / "packaging" / "clipper.nsi").is_file():
            return candidate.resolve()
    raise RuntimeError(
        "candidate source not found; set CLIPPER_SOURCE_ROOT to the checkout root "
        f"(tried: {', '.join(str(item) for item in candidates)})"
    )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class Env:
    source: Path
    makensis: str
    work: Path
    evidence: Path
    built: dict = field(default_factory=dict)

    @classmethod
    def discover(cls) -> "Env":
        work = Path(
            os.environ.get("CLIPPER_QA_WORK")
            or tempfile.mkdtemp(prefix="clipper-interlock-qa-")
        )
        work.mkdir(parents=True, exist_ok=True)
        evidence = Path(os.environ.get("CLIPPER_QA_EVIDENCE") or (work / "evidence"))
        evidence.mkdir(parents=True, exist_ok=True)
        try:
            makensis = os.environ.get("CLIPPER_MAKENSIS") or build_fixture.find_makensis()
        except build_fixture.FixtureBuildError:
            # Journal/lock tests do not need NSIS; the build step fails clearly.
            makensis = ""
        return cls(
            source=source_root(),
            makensis=makensis,
            work=work,
            evidence=evidence,
        )

    @property
    def nsi(self) -> Path:
        return self.source / "packaging" / "clipper.nsi"

    def build(
        self,
        *,
        transaction_root: str,
        version: str = TARGET_VERSION,
        variant: str = "claim",
        hold_ms: int = 0,
        skip_registry_version: bool = False,
    ) -> build_fixture.Built:
        key = (transaction_root, version, variant, int(hold_ms), bool(skip_registry_version))
        if key not in self.built:
            self.built[key] = build_fixture.build(
                self.nsi,
                self.work / "fixtures",
                transaction_root=transaction_root,
                version=version,
                variant=variant,
                hold_ms=hold_ms,
                skip_registry_version=skip_registry_version,
                makensis=self.makensis or None,
            )
        return self.built[key]


# --------------------------------------------------------------------------- #
# Files, bytes and sentinels
# --------------------------------------------------------------------------- #
def snapshot(root: Path) -> dict[str, str]:
    """Every regular file under *root* with its SHA-256, for untouched checks."""

    files: dict[str, str] = {}
    if not root.exists():
        return files
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = sha256_file(path)
    return files


def write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def seed_install(install: Path, *, complete: bool = True) -> None:
    """A prior Clipper install with a user file that must survive a refusal."""

    install.mkdir(parents=True, exist_ok=True)
    write_file(install / "Clipper.exe", b"MZ-qa-prior\r\n")
    write_file(install / "Uninstall.exe", b"qa-prior-uninstaller\r\n")
    write_file(install / "BUILD_INFO.txt", f"Clipper {BASE_VERSION}\r\nCommit: qa-prior\r\n".encode())
    write_file(install / "_internal" / "clipper" / "__init__.py", b"# qa prior\r\n")
    write_file(install / "qa-user-notes.txt", b"user data that must never move\r\n")
    if not complete:
        (install / "Uninstall.exe").unlink(missing_ok=True)


def claim_lines(
    *,
    claim_id: str = CLAIM_ID,
    base: str = BASE_VERSION,
    target: str = TARGET_VERSION,
    installer_sha: str,
    envelope_sha: str,
    install_root: str,
    transaction_root: str,
) -> list[str]:
    return [
        "clipper-setup-claim/1",
        claim_id,
        base,
        target,
        installer_sha,
        envelope_sha,
        install_root,
        transaction_root,
    ]


def claim_text(
    *,
    claim_id: str = CLAIM_ID,
    base: str = BASE_VERSION,
    target: str = TARGET_VERSION,
    installer_sha: str,
    envelope_sha: str,
    install_root: str,
    transaction_root: str,
) -> str:
    lines = claim_lines(
        claim_id=claim_id,
        base=base,
        target=target,
        installer_sha=installer_sha,
        envelope_sha=envelope_sha,
        install_root=install_root,
        transaction_root=transaction_root,
    )
    for line in lines:
        if not line:
            raise ValueError("claim lines must be non-empty")
        if any(char in line for char in ("\x00", "\r", "\n")):
            raise ValueError("claim values must not contain NUL/CR/LF")
    return "\r\n".join(lines) + "\r\n"


def claim_bytes(*, encoding: str = "utf-16-le", **kwargs) -> bytes:
    """Encode the 8-line claim; UTF-16LE without a BOM is the primary form.

    ``encoding="ascii"`` reproduces the legacy/compat helper. A BOM is never
    emitted; the fixture matrix separately proves BOM-prefixed claims refuse.
    """

    text = claim_text(**kwargs)
    if encoding in ("utf-16-le", "utf16", "utf-16le"):
        return text.encode("utf-16-le")
    if encoding in ("ascii", "ansi"):
        for line in text.split("\r\n"):
            line.encode("ascii")
        return text.encode("ascii")
    raise ValueError(f"unsupported claim encoding {encoding!r}")


def write_marker(root: Path, *, target: str = TARGET_VERSION) -> bytes:
    record = {
        "schema": 1,
        "kind": "clipper-automatic-setup-interlock",
        "phase": "starting",
        "installer": "qa-fixture.exe",
        "installer_sha256": "0" * 64,
        "target_version": target,
        "base_version": BASE_VERSION,
        "envelope_sha256": "1" * 64,
        "install_root": str(root.parent / "install"),
        "transaction_root": str(root),
        "started_at": "2026-01-01T00:00:00Z",
        "setup_pid": 0,
    }
    data = json.dumps(record, separators=(",", ":")).encode("utf-8")
    write_file(root / "setup-interlock.json", data)
    return data


def write_journal(
    root: Path,
    install: Path,
    state: str,
    *,
    version: str = TARGET_VERSION,
    base_version: str = BASE_VERSION,
    target_manifest_sha256: str = "2" * 64,
) -> Path:
    """A structurally valid journal, written without any product reminder code."""

    journal = {
        "schema": 1,
        "version": version,
        "base_version": base_version,
        "target_manifest_sha256": target_manifest_sha256,
        "install_dir": str(install),
        "staging_dir": str(root / f"staging-{version}"),
        "backup_dir": str(root / f"backup-{version}"),
        "state": state,
        "detail": "qa fixture",
        "started": 0.0,
        "updated": 0.0,
    }
    path = root / "activation.json"
    write_file(path, json.dumps(journal, indent=2).encode("utf-8"))
    return path


# --------------------------------------------------------------------------- #
# Registry (HKCU, disposable hosted runner)
# --------------------------------------------------------------------------- #
def seed_registry(version: str = "0.0.0-qa-sentinel", install_dir: str | None = None) -> None:
    import winreg

    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Clipper", 0, winreg.KEY_WRITE)
    try:
        winreg.SetValueEx(key, "Version", 0, winreg.REG_SZ, version)
        if install_dir is not None:
            winreg.SetValueEx(key, "InstallDir", 0, winreg.REG_SZ, install_dir)
    finally:
        winreg.CloseKey(key)


def registry_version() -> str | None:
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Clipper", 0, winreg.KEY_READ)
    except FileNotFoundError:
        return None
    try:
        value, _ = winreg.QueryValueEx(key, "Version")
        return str(value)
    except FileNotFoundError:
        return None
    finally:
        winreg.CloseKey(key)


def clear_registry() -> None:
    """Remove the per-user keys the fixture and production resolver read.

    Disposable hosted runner only: other cases seed these values, so a fresh
    install/foreign-target case must not inherit a stale InstallDir.
    """

    import winreg

    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Clipper", 0, winreg.KEY_SET_VALUE
        )
    except FileNotFoundError:
        return
    try:
        for name in ("InstallDir", "Version"):
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)


# --------------------------------------------------------------------------- #
# Running the fixture
# --------------------------------------------------------------------------- #
def normalise(path: Path | str) -> str:
    text = str(path)
    if len(text) > 3 and text.endswith("\\"):
        text = text[:-1]
    return text


@dataclass
class Case:
    env: Env
    tmp: Path
    root: Path
    install: Path
    exe: Path
    envelope: Path
    claim_id: str
    claim_data: bytes | None
    marker_data: bytes | None
    journal_path: Path | None
    registry_before: str | None
    provenance: dict = field(default_factory=dict)

    def run(self, args=(), *, timeout: int = 90) -> subprocess.CompletedProcess:
        command = [str(self.exe), "/S", *args, f"/D={self.install}"]
        return subprocess.run(
            command,
            cwd=str(self.tmp),
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def start(self, args=()):
        command = [str(self.exe), "/S", *args, f"/D={self.install}"]
        return subprocess.Popen(
            command,
            cwd=str(self.tmp),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def snapshot(self) -> tuple[dict[str, str], dict[str, str]]:
        return snapshot(self.install), snapshot(self.root)

    def payload_exists(self) -> bool:
        return (self.install / "qa-payload.txt").is_file()

    def payload_bytes(self) -> bytes:
        return (self.install / "qa-payload.txt").read_bytes()

    def marker_path(self) -> Path:
        return self.root / "setup-interlock.json"

    def claim_path(self) -> Path:
        return self.root / "setup-claim.txt"

    def quarantine(self) -> list[Path]:
        folder = self.root / "quarantine"
        return sorted(folder.iterdir()) if folder.is_dir() else []

    def helper_argv(
        self,
        *,
        result_name: str = "helper-result.json",
        extra: list[str] | None = None,
    ) -> tuple[list[str], Path]:
        result_path = self.tmp / result_name
        command = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(HELPER_SPEC),
            "-TransactionRoot",
            str(self.root),
            "-InstallDir",
            str(self.install),
            "-Installer",
            str(self.exe),
            "-ClaimId",
            self.claim_id,
            "-BaseVersion",
            BASE_VERSION,
            "-TargetVersion",
            TARGET_VERSION,
            "-EnvelopePath",
            str(self.envelope),
            "-EnvelopeSha256",
            sha256_file(self.envelope),
            "-ResultPath",
            str(result_path),
        ]
        if extra:
            command.extend(extra)
        return command, result_path

    def helper(
        self,
        *,
        result_name: str = "helper-result.json",
        extra: list[str] | None = None,
    ) -> tuple[subprocess.CompletedProcess, dict]:
        command, result_path = self.helper_argv(result_name=result_name, extra=extra)
        proc = subprocess.run(
            command,
            cwd=str(self.tmp),
            capture_output=True,
            text=True,
            timeout=180,
        )
        payload = json.loads(result_path.read_text("utf-8")) if result_path.is_file() else {}
        return proc, payload


def wait_for(path: Path, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise TimeoutError(f"timed out waiting for {path}")


def kill(proc) -> None:
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass
