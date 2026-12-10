"""Shared helpers for the fallback-interlock fixture lane.

Everything here is QA-owned. The only product code imported is
``clipper.update_activate`` (the shipped byte lock and journal), which is the
subject under test. No release build, signing key, network or product edit is
involved.
"""

from __future__ import annotations

import functools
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
# Windows PowerShell 5.1 launcher
# --------------------------------------------------------------------------- #
# The hosted job starts in PowerShell 7 (`pwsh`). A `powershell.exe` 5.1 process
# that is a *grandchild* of pwsh (`pwsh -> python -> powershell.exe`) inherits
# pwsh's raw PSModulePath. The PowerShell 7 module directory then shadows
# Windows PowerShell's own `Microsoft.PowerShell.Utility`, so `Get-FileHash`
# disappears even though the 5.1 session is otherwise healthy and preloaded
# cmdlets such as `Get-Date` still work.
#
# The correction belongs at the Python subprocess boundary, not in a workflow
# step: a step env is applied before pwsh starts and is not proof of what a
# grandchild receives. Every child gets either an explicit built-in module path
# or a clean environment, and a bounded preflight proves the exact executable,
# version, module and a SHA-256 of known bytes before any helper runs. A
# preflight failure is a hard error; it is never converted into a skip or into a
# different hashing implementation.
class PowerShellPreflightError(RuntimeError):
    """The Windows PowerShell 5.1 child environment is not usable."""


@dataclass(frozen=True)
class PowerShellRuntime:
    executable: Path
    pshome: Path
    module_path: str
    module_path_source: str
    configured_module_path: str | None
    ps_version: str
    ps_edition: str
    command_type: str
    command_module: str
    command_version: str
    utility_manifest: str
    file_version: str
    product_version: str
    identity_sha256: str

    def as_dict(self) -> dict[str, str | None]:
        return {
            "executable": str(self.executable),
            "pshome": str(self.pshome),
            "module_path": self.module_path,
            "module_path_source": self.module_path_source,
            "configured_module_path": self.configured_module_path,
            "ps_version": self.ps_version,
            "ps_edition": self.ps_edition,
            "command_type": self.command_type,
            "command_module": self.command_module,
            "command_version": self.command_version,
            "utility_manifest": self.utility_manifest,
            "file_version": self.file_version,
            "product_version": self.product_version,
            "identity_sha256": self.identity_sha256,
        }


_PREFLIGHT_BYTES = bytes(range(256))
_PREFLIGHT_SHA256 = hashlib.sha256(_PREFLIGHT_BYTES).hexdigest()

# The probe runs with the same controlled environment passed to the helpers. It
# is intentionally small: version/edition, absolute exe and $PSHOME, the real
# module path, the command's type/source module/version, the built-in Utility
# manifest, file metadata and a digest of known bytes. If `Get-FileHash` is
# missing the probe exits non-zero and the caller records that exact stderr.
#
# Windows PowerShell 5.1 exposes Get-FileHash from its Utility module as a
# *function*, not a Cmdlet. Filtering `Get-Command -CommandType Cmdlet` hid it
# even in a clean environment (run 48624310199); the probe therefore accepts the
# command untyped and validates the exact type, module, hash and manifest.
_PREFLIGHT_PROBE = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$file = Join-Path ([System.IO.Path]::GetTempPath()) ('clipper-ps-preflight-' + [guid]::NewGuid().ToString('N') + '.bin')
[System.IO.File]::WriteAllBytes($file, [byte[]](0..255))
try {
  $command = Get-Command Get-FileHash -ErrorAction Stop
  $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
  $exe = Join-Path $PSHOME 'powershell.exe'
  $version = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($exe)
  $utility = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1'
  [ordered]@{
    ps_version = $PSVersionTable.PSVersion.ToString()
    ps_edition = [string]$PSVersionTable.PSEdition
    pshome = [string]$PSHOME
    exe = [string]$exe
    module_path = [string]$env:PSModulePath
    command_type = [string]$command.CommandType
    command_module = [string]$command.ModuleName
    command_version = [string]$command.Version
    utility_manifest = [string]$utility
    file_version = [string]$version.FileVersion
    product_version = [string]$version.ProductVersion
    hash = $hash
  } | ConvertTo-Json -Compress
} finally {
  try { [System.IO.File]::Delete($file) } catch { }
}
"""


def _system_root() -> Path:
    return Path(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows")


def resolve_powershell_executable() -> Path:
    """Return the absolute Windows PowerShell 5.1 executable, never a PATH hit."""

    if os.name != "nt":
        raise PowerShellPreflightError("Windows PowerShell 5.1 is Windows-only")
    system_root = _system_root()
    candidates = (
        system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe",
        system_root / "Sysnative" / "WindowsPowerShell" / "v1.0" / "powershell.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise PowerShellPreflightError(
        "Windows PowerShell 5.1 (powershell.exe) was not found at an absolute "
        f"system path; tried {', '.join(str(item) for item in candidates)}"
    )


def builtin_module_path(executable: Path | None = None) -> Path:
    """The real `$PSHOME\\Modules` beside the verified executable."""

    exe = executable or resolve_powershell_executable()
    modules = exe.parent / "Modules"
    manifest = (
        modules
        / "Microsoft.PowerShell.Utility"
        / "Microsoft.PowerShell.Utility.psd1"
    )
    if not manifest.is_file():
        raise PowerShellPreflightError(
            "Windows PowerShell built-in module manifest is missing: "
            f"{manifest}"
        )
    return modules


def _base_child_environment() -> dict[str, str]:
    """Inherit the job environment except the pwsh-owned PSModulePath."""

    return {
        key: value
        for key, value in os.environ.items()
        if key.upper() != "PSMODULEPATH"
    }


def _module_path_variants(executable: Path) -> list[tuple[str, str | None]]:
    builtin = builtin_module_path(executable)
    program_files = Path(
        os.environ.get("ProgramFiles") or r"C:\Program Files"
    ) / "WindowsPowerShell" / "Modules"
    profile_text = os.environ.get("USERPROFILE") or ""
    profile = (
        Path(profile_text) / "Documents" / "WindowsPowerShell" / "Modules"
        if profile_text
        else None
    )

    standard: list[Path] = []
    seen: set[str] = set()
    for candidate in (builtin, program_files, profile):
        if candidate is None or not candidate.is_dir():
            continue
        key = str(candidate).casefold()
        if key in seen:
            continue
        seen.add(key)
        standard.append(candidate)

    return [
        ("builtin-only", str(builtin)),
        ("windows-powershell", ";".join(str(item) for item in standard)),
        # Documented 5.1 workaround: remove the variable and let Windows
        # PowerShell rebuild its own default module path. Kept as a fallback,
        # still proven by the same digest/version/module probe.
        ("clean", None),
    ]


def _same_path(left: str, right: Path) -> bool:
    if not left:
        return False
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(
        os.path.abspath(str(right))
    )


def _validate_preflight(
    info: dict,
    executable: Path,
    variant: str,
) -> None:
    def fail(message: str) -> None:
        raise PowerShellPreflightError(f"{variant}: {message}; probe={info!r}")

    version = str(info.get("ps_version") or "")
    if not version.startswith("5.1."):
        fail(f"expected Windows PowerShell 5.1, got {version!r}")
    if str(info.get("ps_edition") or "") != "Desktop":
        fail(f"expected PSEdition Desktop, got {info.get('ps_edition')!r}")

    pshome = str(info.get("pshome") or "")
    if not _same_path(pshome, executable.parent):
        fail(f"$PSHOME {pshome!r} is not beside {executable}")

    reported_exe = str(info.get("exe") or "")
    if not _same_path(reported_exe, executable):
        fail(f"child exe {reported_exe!r} is not {executable}")

    command_type = str(info.get("command_type") or "")
    if command_type not in ("Function", "Cmdlet"):
        fail(
            "Get-FileHash is not the expected PowerShell command type: "
            f"{command_type!r}"
        )

    module_name = str(info.get("command_module") or "")
    if not module_name.startswith("Microsoft.PowerShell.Utility"):
        fail(f"Get-FileHash resolved from unexpected module {module_name!r}")
    if not str(info.get("command_version") or ""):
        fail("Get-FileHash reported no module version")

    manifest = str(info.get("utility_manifest") or "")
    if not manifest or not Path(manifest).is_file():
        fail(f"built-in Utility manifest is missing: {manifest!r}")

    actual_hash = str(info.get("hash") or "").lower()
    if actual_hash != _PREFLIGHT_SHA256:
        fail(
            "Get-FileHash digest mismatch for the known 256-byte file: "
            f"{actual_hash!r} != {_PREFLIGHT_SHA256!r}"
        )


def _run_preflight(
    executable: Path,
    variant: str,
    configured_module_path: str | None,
) -> PowerShellRuntime:
    env = _base_child_environment()
    if configured_module_path is not None:
        env["PSModulePath"] = configured_module_path

    try:
        proc = subprocess.run(
            [
                str(executable),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _PREFLIGHT_PROBE,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise PowerShellPreflightError(
            f"{variant}: preflight timed out after 30s"
        ) from exc

    if proc.returncode != 0:
        raise PowerShellPreflightError(
            f"{variant}: preflight exit {proc.returncode}; "
            f"stdout={proc.stdout!r}; stderr={proc.stderr!r}"
        )

    text = proc.stdout.strip().lstrip("\ufeff")
    try:
        info = json.loads(text)
    except json.JSONDecodeError:
        # A hosted shell can put a warning line before the JSON. Use the last
        # object-looking line, but still fail if there is no JSON at all.
        candidates = [
            line.strip()
            for line in text.splitlines()
            if line.strip().startswith("{") and line.strip().endswith("}")
        ]
        if not candidates:
            raise PowerShellPreflightError(
                f"{variant}: preflight emitted no JSON; "
                f"stdout={proc.stdout!r}; stderr={proc.stderr!r}"
            )
        try:
            info = json.loads(candidates[-1])
        except json.JSONDecodeError as exc:
            raise PowerShellPreflightError(
                f"{variant}: preflight emitted invalid JSON; "
                f"stdout={proc.stdout!r}; stderr={proc.stderr!r}"
            ) from exc

    if not isinstance(info, dict):
        raise PowerShellPreflightError(
            f"{variant}: preflight JSON is not an object; probe={info!r}"
        )
    _validate_preflight(info, executable, variant)
    return PowerShellRuntime(
        executable=executable,
        pshome=Path(str(info["pshome"])),
        module_path=str(info.get("module_path") or ""),
        module_path_source=variant,
        configured_module_path=configured_module_path,
        ps_version=str(info["ps_version"]),
        ps_edition=str(info["ps_edition"]),
        command_type=str(info["command_type"]),
        command_module=str(info["command_module"]),
        command_version=str(info["command_version"]),
        utility_manifest=str(info["utility_manifest"]),
        file_version=str(info.get("file_version") or ""),
        product_version=str(info.get("product_version") or ""),
        identity_sha256=str(info["hash"]),
    )


@functools.lru_cache(maxsize=1)
def powershell_preflight() -> PowerShellRuntime:
    """Bounded, cached proof that the 5.1 child can resolve Get-FileHash."""

    executable = resolve_powershell_executable()
    try:
        variants = _module_path_variants(executable)
    except PowerShellPreflightError as exc:
        raise PowerShellPreflightError(
            f"Windows PowerShell launcher preflight failed for {executable}: {exc}"
        ) from exc

    failures: list[str] = []
    for variant, configured in variants:
        try:
            return _run_preflight(executable, variant, configured)
        except PowerShellPreflightError as exc:
            failures.append(f"- {exc}")

    raise PowerShellPreflightError(
        "Windows PowerShell 5.1 launcher preflight failed for "
        f"{executable}:\n" + "\n".join(failures)
    )


def powershell_env() -> dict[str, str]:
    """Environment for every 5.1 child, using the preflight-proven strategy."""

    runtime = powershell_preflight()
    env = _base_child_environment()
    if runtime.configured_module_path is not None:
        env["PSModulePath"] = runtime.configured_module_path
    return env


def powershell_command(script: Path, *script_args: str) -> list[str]:
    return [
        str(powershell_executable()),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        *[str(arg) for arg in script_args],
    ]


def powershell_executable() -> Path:
    return powershell_preflight().executable


def run_powershell_script(
    script: Path,
    *,
    cwd: Path | str | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        powershell_command(script),
        cwd=str(cwd) if cwd is not None else None,
        env=powershell_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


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
        command = powershell_command(
            HELPER_SPEC,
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
        )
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
            env=powershell_env(),
            capture_output=True,
            text=True,
            timeout=180,
        )
        payload = json.loads(result_path.read_text("utf-8")) if result_path.is_file() else {}
        return proc, payload

    def start_helper(
        self,
        *,
        result_name: str = "helper-result.json",
        extra: list[str] | None = None,
    ) -> tuple[subprocess.Popen, Path]:
        """Launch the spec helper with the preflight-proven 5.1 environment."""

        command, result_path = self.helper_argv(result_name=result_name, extra=extra)
        proc = subprocess.Popen(
            command,
            cwd=str(self.tmp),
            env=powershell_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return proc, result_path


def wait_for(
    path: Path,
    *,
    timeout: float = 20.0,
    proc: subprocess.Popen | None = None,
) -> None:
    """Wait for a readiness flag, surfacing the child's exit/output on timeout.

    A bare "timed out" hides the real cause (for example a 5.1 child that died
    before writing the flag). When *proc* is given, kill and drain it so the
    timeout message carries the actual exit code and stderr.
    """

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)

    detail = f"timed out waiting for {path}"
    if proc is not None:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", ""
        detail += (
            f"; child exit={proc.returncode}; "
            f"stdout={stdout!r}; stderr={stderr!r}"
        )
    raise TimeoutError(detail)


def kill(proc) -> None:
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass
