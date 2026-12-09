"""Frozen stable entry for Clipper launch and interrupted-update recovery.

This module is compiled into its own small executable that lives OUTSIDE the
install payload tree, so it keeps working when the install directory itself is
missing (the precise state an interrupted compact activation leaves behind).

It deliberately keeps a narrow import surface: only standard library modules and
``clipper.update_recovery``, which itself imports nothing heavy. Building it with
PyInstaller produces a self-contained directory with no imports from the target
install, so replacing ``Clipper.exe`` can never remove the recoverer.

Commands
--------
``launch``
    Normal entry. Verifies the install is present and structurally complete, then
    starts ``Clipper.exe``. With recovery disabled (the default) it does not
    attempt recovery; it reports the problem and exits non-zero.

``recover``
    Restores a verified backup for an interrupted transaction. Only performs a
    move when the backup matches a manifest listed in a signature-verified
    checksums file. Otherwise it fails closed and changes nothing.

``route``
    The routing decision used by the installed shortcut: if the install is
    healthy, launch it; otherwise, if recovery is enabled and a journal exists,
    recover and then launch. This is the only place the two paths are combined.

Configuration
-------------
Expected paths and the trusted key come from a provisioned config file next to
the launcher, not from environment variables and not from a lone registry value.
The config is written by the installer and is never read from the payload tree.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

CONFIG_NAME = "launcher.json"
OUTCOME_SCHEMA = 1
OUTCOME_KIND = "compact-apply-outcome"
OUTCOME_DIR = "outcomes"
_SAFE_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\Z")

# Trusted release keys are pinned at build time into a generated module that ships
# inside the launcher. The provisioned config may NOT supply or extend them: a
# per-user writable file cannot vouch for a backup, or anyone who can write the
# profile could sign their own payload.
try:
    from ._launcher_keys import BUILTIN_PUBLIC_KEYS as _PINNED_KEYS
except Exception:  # pragma: no cover - source checkouts have no generated module
    _PINNED_KEYS = ()

BUILTIN_PUBLIC_KEYS: tuple[str, ...] = tuple(k.lower() for k in _PINNED_KEYS)


class EntryError(RuntimeError):
    """The stable entry cannot proceed. Nothing was changed."""


@dataclass(frozen=True)
class ProvisionedConfig:
    install_dir: Path
    transaction_root: Path
    public_keys: tuple[str, ...]
    recovery_enabled: bool
    exe_name: str = "Clipper.exe"

    @property
    def exe_path(self) -> Path:
        return self.install_dir / self.exe_name


def default_config_path() -> Path:
    """The config sits beside this launcher, outside the payload tree."""

    return Path(sys.executable).resolve().parent / CONFIG_NAME


def _is_reparse(path: Path) -> bool:
    try:
        info = Path(path).lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _nested(a: Path, b: Path) -> bool:
    try:
        left = Path(a).resolve()
        right = Path(b).resolve()
        try:
            left.relative_to(right)
            return True
        except ValueError:
            pass
        try:
            right.relative_to(left)
            return True
        except ValueError:
            return False
    except OSError:
        return True


def load_config(path: Path | None = None) -> ProvisionedConfig:
    """Read the provisioned config. Refuses anything incomplete or unsafe."""

    path = Path(path) if path is not None else default_config_path()
    if not path.is_file():
        raise EntryError(f"launcher config not found: {path}")
    try:
        # PowerShell Set-Content -Encoding UTF8 writes a BOM; accept it.
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EntryError(f"launcher config is unreadable: {path}") from exc
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        raise EntryError("launcher config has an unsupported schema")

    install_dir = str(raw.get("install_dir") or "").strip()
    transaction_root = str(raw.get("transaction_root") or "").strip()
    if not install_dir or not transaction_root:
        raise EntryError("launcher config is missing required paths")
    install_path = Path(install_dir)
    transaction_path = Path(transaction_root)
    if not install_path.is_absolute() or not transaction_path.is_absolute():
        raise EntryError("launcher config paths must be absolute")
    if _is_reparse(install_path) or _is_reparse(transaction_path):
        raise EntryError("launcher config points at a reparse point")
    if _nested(install_path, transaction_path):
        raise EntryError("launcher config paths must be separate")
    exe_name = str(raw.get("exe_name") or "Clipper.exe")
    if (
        not exe_name
        or Path(exe_name).name != exe_name
        or any(char in exe_name for char in ("/", "\\", ":"))
        or exe_name in {".", ".."}
    ):
        raise EntryError("launcher config exe_name is unsafe")

    keys = raw.get("public_keys") or []
    if not isinstance(keys, list):
        raise EntryError("launcher config public_keys must be a list")
    keys = tuple(str(k).strip().lower() for k in keys if str(k).strip())

    # Trust is pinned in the binary. A config may only *echo* the builtin keys; it
    # can never add to or replace them. This closes the config-edit attack where a
    # user-writable file supplies a key that vouches for an arbitrary backup.
    trusted = tuple(k.lower() for k in BUILTIN_PUBLIC_KEYS)
    if keys and keys != trusted:
        raise EntryError(
            "launcher config public_keys do not match the keys pinned in this build"
        )
    if not trusted:
        # No pinned key: recovery is impossible, never infer trust from config.
        keys = ()
    else:
        keys = trusted
    for key in keys:
        if len(key) != 64:
            raise EntryError("pinned public key is malformed")
        try:
            int(key, 16)
        except ValueError as exc:
            raise EntryError("pinned public key is malformed") from exc

    enabled = raw.get("recovery_enabled", False)
    if not isinstance(enabled, bool):
        raise EntryError("launcher config recovery_enabled must be a boolean")
    # Recovery without a key could never authenticate; treat it as disabled rather
    # than letting a misconfigured install try and fail repeatedly.
    if enabled and not keys:
        enabled = False

    return ProvisionedConfig(
        install_dir=install_path,
        transaction_root=transaction_path,
        public_keys=keys,
        recovery_enabled=enabled,
        exe_name=exe_name,
    )


def _install_healthy(config: ProvisionedConfig) -> bool:
    """Structurally complete install: executable plus the package marker."""

    exe = config.exe_path
    marker = config.install_dir / "_internal" / "clipper" / "__init__.py"
    return exe.is_file() and marker.is_file()


def _journal_present(config: ProvisionedConfig) -> bool:
    return (config.transaction_root / "activation.json").is_file()


def launch(config: ProvisionedConfig, *, argv: list[str] | None = None) -> int:
    """Start the installed app. Returns its exit code."""

    exe = config.exe_path
    if not exe.is_file():
        raise EntryError(f"Clipper is not installed at {exe}")
    completed = subprocess.run([str(exe), *(argv or [])])
    return int(completed.returncode)


def _legacy_signed_inputs(config: ProvisionedConfig):
    """Signed manifest-only transaction inputs (no compact envelope).

    This is the pre-compact recovery chain: one manifest on disk, listed in a
    signature-verified checksums file. It is still signed; an unsigned manifest is
    never accepted.
    """

    from clipper.update_recovery import (
        RecoveryTrustError,
        default_inputs,
        verify_signed_manifest,
    )

    candidates = []
    for manifest in sorted(Path(config.transaction_root).glob("ClipperManifest-*.json")):
        name = manifest.name
        if not (name.startswith("ClipperManifest-") and name.endswith(".json")):
            continue
        version = name[len("ClipperManifest-") : -len(".json")]
        if not _SAFE_VERSION.fullmatch(version):
            continue
        inputs = default_inputs(config.transaction_root, version)
        if not inputs.checksums_path.is_file():
            continue
        try:
            verify_signed_manifest(inputs, config.public_keys)
        except (RecoveryTrustError, OSError):
            continue
        candidates.append(inputs)
    if not candidates:
        raise RecoveryTrustError("no signed manifest in the transaction root verifies")
    if len(candidates) > 1:
        raise RecoveryTrustError("multiple signed manifests are present")
    return candidates[0]


def recover(config: ProvisionedConfig, *, apply: bool) -> dict:
    """Recover a pending transaction while holding the transaction lock."""

    from clipper.update_activate import TransactionBusy, transaction_lock

    try:
        with transaction_lock(config.transaction_root):
            return _recover_authenticated(config, apply=apply)
    except TransactionBusy as exc:
        raise EntryError(
            "another update transaction is active; refusing to recover"
        ) from exc


def _recover_authenticated(config: ProvisionedConfig, *, apply: bool) -> dict:
    """Run authenticated recovery. Delegates all trust checks to the package.

    A compact transaction is recovered through the signed envelope, with the
    backup manifest selected by the base digest the envelope records. A
    manifest-only (pre-compact) transaction falls back to its one signed manifest;
    an unsigned or ambiguous transaction is refused.
    """

    from clipper.update_recovery import (
        RecoveryTrustError,
        TrustedInputs,
        recover as _recover,
        select_signed_authority,
    )

    try:
        authority = select_signed_authority(
            config.transaction_root, config.public_keys
        )
    except RecoveryTrustError:
        inputs = _legacy_signed_inputs(config)
    else:
        inputs = TrustedInputs(
            authority.base_manifest_path,
            authority.checksums_path,
            authority.signature_path,
        )
    return _recover(
        install_dir=config.install_dir,
        transaction_root=config.transaction_root,
        inputs=inputs,
        public_keys=config.public_keys,
        apply=apply,
    )


def _install_has_provenance(install_dir: Path) -> bool:
    """True when *install_dir* carries a real BUILD_INFO naming a version.

    The tree being replaced must be identifiable as a Clipper install of a known
    version, so an arbitrary folder is never silently adopted as the known-good
    old version and then backed up.
    """

    return _installed_version(install_dir) is not None


def _installed_version(install_dir: Path) -> str | None:
    info = Path(install_dir) / "BUILD_INFO.txt"
    try:
        first = info.read_text(encoding="utf-8", errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return None
    value = first.strip()
    if not value.lower().startswith("clipper "):
        return None
    version = value.split(None, 1)[1].strip() if len(value.split(None, 1)) > 1 else ""
    if not version or not _SAFE_VERSION.fullmatch(version):
        return None
    return version


def _version_tuple(value: str) -> tuple[int, ...] | None:
    try:
        from clipper.update import parse_version

        return parse_version(value)
    except Exception:
        return None


def _version_is_newer(candidate: str, current: str) -> bool:
    left = _version_tuple(candidate)
    right = _version_tuple(current)
    if left is None or right is None:
        return False
    return left > right


def _signed_authority(config: ProvisionedConfig):
    """Return the verified signed chain for this transaction, or raise."""

    from clipper.update_recovery import RecoveryTrustError, select_signed_authority

    try:
        return select_signed_authority(config.transaction_root, config.public_keys)
    except RecoveryTrustError as exc:
        raise EntryError(f"staged update failed verification: {exc}") from exc


def _outcome_path(config: ProvisionedConfig, version: str) -> Path:
    safe = version if _SAFE_VERSION.fullmatch(version or "") else "unknown"
    return Path(config.transaction_root) / OUTCOME_DIR / f"apply-{safe}.json"


def _write_apply_outcome(config: ProvisionedConfig, result: dict) -> Path:
    """Write a plain-data, durable apply outcome keyed by release version."""

    version = str(result.get("version") or "")
    target = _outcome_path(config, version)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": OUTCOME_SCHEMA,
        "kind": OUTCOME_KIND,
        "version": version,
        "base_version": str(result.get("base_version") or ""),
        "status": str(result.get("status") or ("applied" if result.get("applied") else "failed")),
        "applied": bool(result.get("applied")),
        "relaunched": bool(result.get("relaunched")),
        "verified_files": int(result.get("verified_files") or 0),
        "base_verified_files": int(result.get("base_verified_files") or 0),
        "detail": str(result.get("detail") or "")[:500],
        "install_dir": str(config.install_dir),
        "transaction_root": str(config.transaction_root),
        "recorded_at": time.time(),
    }
    partial = target.with_suffix(".json.part")
    partial.write_text(
        json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
    )
    os.replace(partial, target)
    return target


def _rescue_version(config: ProvisionedConfig) -> str:
    """Best-effort version label for an outcome written after a refusal."""

    try:
        for candidate in sorted(Path(config.transaction_root).glob("ClipperPayload-*.json")):
            name = candidate.name
            if name.startswith("ClipperPayload-") and name.endswith(".json"):
                value = name[len("ClipperPayload-") : -len(".json")]
                if _SAFE_VERSION.fullmatch(value):
                    return value
    except OSError:
        pass
    return ""


_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_ERROR_INVALID_PARAMETER = 87


def _open_process_handle(pid: int):
    """Open a non-destructive Windows process handle, or return ``None``.

    ``os.kill(pid, 0)`` is NOT a liveness probe on Windows: it maps to
    ``TerminateProcess`` and kills the target. Every Windows liveness/exit check
    here uses ``OpenProcess`` plus ``WaitForSingleObject`` instead.
    """

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(
        _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
    )
    if not handle:
        return None, ctypes.get_last_error()
    return handle, 0


def _close_process_handle(handle) -> None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle(handle)


def _wait_windows_handle(handle, timeout_ms: int) -> int:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    return int(kernel32.WaitForSingleObject(handle, int(timeout_ms)))


def _pid_alive(pid: int) -> bool:
    """True only when *pid* names a live process. Never signals it.

    On Windows this opens a ``SYNCHRONIZE`` handle and asks whether it is
    signalled (exited). Access denied is treated as alive: if the process cannot
    be observed, there is no safe proof that it exited. The handle is always
    closed.
    """

    if pid <= 0:
        return False
    if os.name == "nt":
        handle, error = _open_process_handle(pid)
        if handle is None:
            # Invalid parameter means no such process. Access denied (or any
            # other failure) means we cannot prove it exited.
            return error != _ERROR_INVALID_PARAMETER
        try:
            result = _wait_windows_handle(handle, 0)
        finally:
            _close_process_handle(handle)
        if result == _WAIT_OBJECT_0:
            return False
        # WAIT_TIMEOUT = alive; WAIT_FAILED = cannot prove exit, so alive.
        return True

    # POSIX: signal 0 is a genuine, non-destructive existence probe.
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _wait_for_exit(pid: int, timeout: float) -> bool:
    """Return True when *pid* is gone, False on timeout or an unsafe wait.

    A Windows handle is opened once and held for the whole wait, so the observed
    process object cannot be recycled into a different process mid-wait. An
    access-denied or failed handle is never reported as a safe exit.
    """

    import time

    if pid <= 0:
        return True
    if os.name == "nt":
        handle, error = _open_process_handle(pid)
        if handle is None:
            return error == _ERROR_INVALID_PARAMETER
        try:
            deadline = time.monotonic() + max(0.0, float(timeout))
            while True:
                remaining = max(0, int((deadline - time.monotonic()) * 1000))
                result = _wait_windows_handle(handle, min(remaining, 0xFFFFFFFE))
                if result == _WAIT_OBJECT_0:
                    return True
                if result == _WAIT_TIMEOUT:
                    if time.monotonic() >= deadline:
                        return False
                    continue
                # WAIT_FAILED or an unexpected result: never claim exit.
                return False
        finally:
            _close_process_handle(handle)

    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.25)
    return not _pid_alive(pid)


def _spawn_app(config: ProvisionedConfig) -> bool:
    """Start the installed app detached. Returns False when it cannot start.

    Used only after an activation has been verified, so this can never run an
    unverified tree. It does not wait: the caller is the short-lived runner, not
    the app's parent for the rest of the session.
    """

    exe = config.exe_path
    if not exe.is_file():
        return False
    try:
        subprocess.Popen(
            [str(exe)],
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    except OSError:
        return False
    return True


def apply_staged_update(
    config: ProvisionedConfig,
    *,
    wait_pid: int = 0,
    wait_timeout: float = 120.0,
    apply: bool = True,
    relaunch: bool = False,
) -> dict:
    """Apply a staged update while holding the transaction lock.

    A concurrent stage/apply/reconciliation owns the transaction: no files are
    replaced and no outcome is written when the lock cannot be acquired.
    """

    from clipper.update_activate import TransactionBusy, transaction_lock

    try:
        with transaction_lock(config.transaction_root):
            return _apply_staged_update_with_outcome(
                config,
                wait_pid=wait_pid,
                wait_timeout=wait_timeout,
                apply=apply,
                relaunch=relaunch,
            )
    except TransactionBusy as exc:
        raise EntryError(
            "another update transaction is active; refusing to apply"
        ) from exc


def _apply_staged_update_with_outcome(
    config: ProvisionedConfig,
    *,
    wait_pid: int = 0,
    wait_timeout: float = 120.0,
    apply: bool = True,
    relaunch: bool = False,
) -> dict:
    """Swap a verified staged tree into place, then restart the verified app.

    This is the actual install step behind "Restart and install". It is
    deliberately separate from recovery and never trusts the mutable journal for
    planning:

    * it selects the signed envelope from the transaction root and verifies it
      against the pinned keys, then selects the base manifest by the digest the
      envelope records, before and after the wait;
    * it never calls the journal-driven repair path during planning;
    * it waits for the running app to exit, so the install directory is not
      replaced while Clipper is using it;
    * after the wait it re-verifies the stage again and re-binds the exact
      intended version, so files changed during the wait cannot slip through;
    * it requires the current install to carry real provenance (a BUILD_INFO
      naming a version) and to match the signed base manifest before treating it
      as the known-good old tree, and refuses a replayed (not strictly newer)
      version;
    * it never deletes: the previous tree becomes the journaled backup, and an
      interrupted swap is recovered by the independent `recover` path.

    With ``relaunch=True`` it starts the newly installed app exactly once, but
    only after activation committed and the live tree verifies against the signed
    target manifest. A swap that fails simply leaves the old app in place, so the
    user can launch it again; a commit whose relaunch cannot start is reported so
    the caller can tell the user to open Clipper themselves.

    With ``apply=False`` it performs all validation and returns the plan, which is
    what the desktop uses to decide whether to show the button. Only a real apply
    writes a durable ``outcomes/apply-<version>.json`` record.
    """

    if not apply:
        return _apply_staged_update(
            config,
            wait_pid=wait_pid,
            wait_timeout=wait_timeout,
            apply=False,
            relaunch=relaunch,
        )
    try:
        result = _apply_staged_update(
            config,
            wait_pid=wait_pid,
            wait_timeout=wait_timeout,
            apply=True,
            relaunch=relaunch,
        )
    except BaseException as exc:
        # Record the refusal/failure as plain data, then preserve the exception.
        try:
            _write_apply_outcome(
                config,
                {
                    "version": _rescue_version(config),
                    "status": "refused" if isinstance(exc, EntryError) else "failed",
                    "applied": False,
                    "detail": f"{type(exc).__name__}: {exc}",
                },
            )
        except OSError:
            pass
        raise
    try:
        result["outcome_path"] = str(_write_apply_outcome(config, result))
    except OSError as exc:
        result["outcome_error"] = str(exc)
    return result


def _apply_staged_update(
    config: ProvisionedConfig,
    *,
    wait_pid: int,
    wait_timeout: float,
    apply: bool,
    relaunch: bool,
) -> dict:
    from clipper.update_activate import (
        STATE_COMMITTED,
        ActivationBlocked,
        ActivationError,
        activate,
    )
    from clipper.update_manifest import manifest_digest
    from clipper.update_recovery import verify_backup_matches_manifest

    staging_root = Path(config.transaction_root) / "staged"
    if not staging_root.is_dir():
        raise EntryError("no staged update is available to apply")
    if _is_reparse(config.install_dir) or _is_reparse(staging_root):
        raise EntryError("the install or stage is a reparse point; refusing")
    if _is_reparse(config.transaction_root):
        raise EntryError("the transaction root is a reparse point; refusing")
    if _nested(config.install_dir, config.transaction_root):
        raise EntryError("the install and transaction roots must be separate")

    authority = _signed_authority(config)
    version = authority.version
    target_manifest = authority.target_manifest
    base_manifest = authority.base_manifest
    if str(target_manifest.get("version")) != version:
        raise EntryError("signed envelope target manifest version does not match")
    if not _version_is_newer(version, authority.base_version):
        raise EntryError("the update target is not newer than its base version")
    installed = _installed_version(config.install_dir)
    if installed is None:
        raise EntryError("the current install has no version provenance; refusing")
    if not _version_is_newer(version, installed):
        raise EntryError(
            f"Clipper {version} is not newer than the installed {installed}; refusing"
        )

    try:
        verified = verify_backup_matches_manifest(
            staging_root, target_manifest, allow_extra=True
        )
    except Exception as exc:  # noqa: BLE001 - every mismatch is a refusal
        raise EntryError(f"staged tree does not match the signed manifest: {exc}") from exc

    plan = {
        "action": "activate",
        "version": version,
        "base_version": authority.base_version,
        "verified_files": verified,
        "staging_root": str(staging_root),
        "install_dir": str(config.install_dir),
        "applied": False,
        "relaunched": False,
        "status": "validated",
    }
    if not apply:
        return plan

    # Wait for the app to exit, then re-verify: the stage or the signed chain
    # could have changed in the window between planning and the swap.
    if not _wait_for_exit(wait_pid, wait_timeout):
        raise EntryError("Clipper did not exit; refusing to replace the install")

    try:
        after = _signed_authority(config)
        if (
            after.envelope_path.resolve() != authority.envelope_path.resolve()
            or after.base_manifest_path.resolve()
            != authority.base_manifest_path.resolve()
            or manifest_digest(after.target_manifest)
            != manifest_digest(target_manifest)
            or manifest_digest(after.base_manifest) != manifest_digest(base_manifest)
        ):
            raise EntryError("the signed update changed while waiting; refusing to install")
        verify_backup_matches_manifest(
            staging_root, target_manifest, allow_extra=False
        )
    except EntryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise EntryError(f"staged update changed while waiting: {exc}") from exc

    # The tree being replaced must look like a real install, so we do not treat an
    # arbitrary folder as the known-good old version, and it must match the signed
    # old-version manifest the envelope authenticated.
    if not _install_has_provenance(config.install_dir):
        raise EntryError("the current install has no version provenance; refusing")
    installed = _installed_version(config.install_dir)
    if installed is None or not _version_is_newer(version, installed):
        raise EntryError("the current install is not older than the signed target")
    try:
        base_verified = verify_backup_matches_manifest(
            config.install_dir, base_manifest, allow_extra=True
        )
    except Exception as exc:  # noqa: BLE001
        raise EntryError(
            f"the current install does not match its signed manifest: {exc}"
        ) from exc

    try:
        result = activate(
            config.install_dir,
            staging_root,
            target_manifest,
            version=version,
            base_version=str(base_manifest.get("version") or ""),
            state_root=config.transaction_root,
            base_manifest=base_manifest,
        )
    except (ActivationError, ActivationBlocked) as exc:
        # Activation restores the old tree before raising, so the previous app is
        # intact and can simply be launched again: no relaunch here.
        raise EntryError(str(exc)) from exc

    plan["applied"] = result.state == STATE_COMMITTED
    plan["state"] = result.state
    plan["status"] = "applied" if plan["applied"] else str(result.state)
    plan["base_verified_files"] = base_verified
    if not plan["applied"]:
        return plan

    # Prove the live tree is the signed target before starting anything. This is
    # the last gate between "committed" and "run it".
    try:
        verify_backup_matches_manifest(
            config.install_dir, target_manifest, allow_extra=True
        )
    except Exception as exc:  # noqa: BLE001
        plan["status"] = "applied"
        plan["relaunch_error"] = f"committed tree failed verification: {exc}"
        return plan

    if relaunch:
        plan["relaunched"] = _spawn_app(config)
        if not plan["relaunched"]:
            plan["relaunch_error"] = "the updated app could not be started"
    return plan


def _reconcile_pending(config: ProvisionedConfig) -> str:
    """Resolve a pending transaction through the signed activation authority.

    This is deliberately not the legacy backup-only ``recover`` path: the journal
    is only a hint, and a missing/corrupt signed chain yields ``unresolved`` with
    no mutation and no launch.
    """

    from clipper import update_activate

    try:
        status = update_activate.recover_interrupted_activation(
            config.transaction_root,
            install_dir=config.install_dir,
            public_keys=config.public_keys,
        )
    except Exception as exc:  # noqa: BLE001 - uncertainty is a refusal
        raise EntryError(f"pending update could not be reconciled: {exc}") from exc
    if status == "unresolved" or update_activate.recovery_needed(
        config.transaction_root
    ):
        raise EntryError(
            "pending update could not be verified; the install was left unchanged"
        )
    return status


def route(config: ProvisionedConfig, *, argv: list[str] | None = None) -> dict:
    """The decision the installed shortcut makes.

    Order:
      1. reconcile any pending signed transaction (before/after swap);
      2. healthy install -> launch;
      3. recovery disabled / no journal -> do not touch anything, report non-zero.

    A pending transaction is handled while holding the same cross-process lock as
    stage/apply. If another process owns that lock, or the signed chain does not
    verify, nothing is moved and nothing is launched.
    """

    from clipper.update_activate import TransactionBusy, transaction_lock

    pending = _journal_present(config)
    lock_exists = (
        config.transaction_root / "transaction.lock"
    ).is_file()

    status = "none"
    if pending or lock_exists:
        try:
            with transaction_lock(config.transaction_root):
                if _journal_present(config):
                    if not config.recovery_enabled:
                        raise EntryError(
                            "an interrupted update is pending but recovery is disabled "
                            "in this build."
                        )
                    status = _reconcile_pending(config)
                if not _install_healthy(config):
                    raise EntryError(
                        "Clipper is missing or incomplete after reconciliation."
                    )
        except TransactionBusy as exc:
            raise EntryError(
                "another update transaction is active; nothing was launched"
            ) from exc
        action = "recovered_and_launched" if status != "none" else "launched"
    else:
        if _install_healthy(config):
            action = "launched"
        elif not config.recovery_enabled:
            raise EntryError(
                "Clipper is missing or incomplete and recovery is disabled in this build."
            )
        elif not pending:
            raise EntryError(
                "Clipper is missing or incomplete and there is no interrupted update "
                "to recover."
            )
        else:  # pragma: no cover - pending implies the lock branch above
            raise EntryError("an interrupted update is pending")

    code = launch(config, argv=argv)
    return {
        "action": action,
        "exit": code,
        "recovery": status,
        "status": "recovered" if action == "recovered_and_launched" else "launched",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ClipperLauncher")
    parser.add_argument("--config", default=None)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("launch", "route"):
        cmd = sub.add_parser(name)
        cmd.add_argument("app_args", nargs=argparse.REMAINDER)

    rec = sub.add_parser("recover")
    rec.add_argument("--apply", action="store_true")

    app = sub.add_parser("apply")
    app.add_argument("--wait-pid", type=int, default=0)
    app.add_argument("--relaunch", action="store_true",
                     help="start the updated app once after a verified commit")
    app.add_argument("--plan-only", action="store_true",
                     help="validate and report; do not replace anything")

    args = parser.parse_args(argv)

    def emit(payload: dict, code: int) -> int:
        if args.json:
            print(json.dumps(payload))
        else:
            for key, value in payload.items():
                print(f"{key}: {value}")
        return code

    try:
        config = load_config(Path(args.config) if args.config else None)
        if args.command == "recover":
            result = recover(config, apply=bool(args.apply))
            return emit({"recovered": True, **{
                k: result.get(k) for k in ("action", "applied", "verified_files", "manifest_version")
            }}, 0)
        if args.command == "apply":
            result = apply_staged_update(
                config,
                wait_pid=int(args.wait_pid),
                apply=not bool(args.plan_only),
                relaunch=bool(args.relaunch) and not bool(args.plan_only),
            )
            # A committed swap that could not relaunch is still an installed
            # update, but the user must be told to open Clipper themselves, so
            # that case exits non-zero with a clear reason instead of looking
            # like a silent no-op.
            relaunch_error = result.get("relaunch_error")
            payload = {"applied": bool(result.get("applied")), **{
                k: result.get(k) for k in (
                    "version", "verified_files", "state", "status", "relaunched",
                    "outcome_path", "outcome_error",
                )
            }}
            payload = {k: v for k, v in payload.items() if v is not None}
            if relaunch_error:
                payload["relaunch_error"] = relaunch_error
            return emit(payload, 3 if relaunch_error and result.get("applied") else 0)
        if args.command == "launch":
            return launch(config, argv=list(getattr(args, "app_args", []) or []))
        if args.command == "route":
            result = route(config, argv=list(getattr(args, "app_args", []) or []))
            return emit(result, int(result.get("exit", 0)))
    except EntryError as exc:
        return emit({"error": str(exc)}, 2)
    except Exception as exc:  # recovery errors and anything unexpected
        return emit({"error": f"{type(exc).__name__}: {exc}"}, 2)
    return 0

