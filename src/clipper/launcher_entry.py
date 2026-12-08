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
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

CONFIG_NAME = "launcher.json"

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
        install_dir=Path(install_dir),
        transaction_root=Path(transaction_root),
        public_keys=keys,
        recovery_enabled=enabled,
        exe_name=str(raw.get("exe_name") or "Clipper.exe"),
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


def recover(config: ProvisionedConfig, *, apply: bool) -> dict:
    """Run authenticated recovery. Delegates all trust checks to the package."""

    from clipper.update_recovery import default_inputs, recover as _recover

    # The signed manifest filename carries the version; prefer it over the journal
    # so a cleared or edited journal cannot point at the wrong trust anchor.
    version = None
    for candidate in config.transaction_root.glob("ClipperManifest-*.json"):
        version = candidate.stem.split("-", 1)[1]
        break
    if version is None:
        journal_path = config.transaction_root / "activation.json"
        if journal_path.is_file():
            try:
                journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
                version = str(journal.get("version") or "") or None
            except (OSError, ValueError):
                version = None
    if version is None:
        raise EntryError("no signed manifest is present in the transaction root")

    return _recover(
        install_dir=config.install_dir,
        transaction_root=config.transaction_root,
        inputs=default_inputs(config.transaction_root, version),
        public_keys=config.public_keys,
        apply=apply,
    )


def _install_has_provenance(install_dir: Path) -> bool:
    """True when *install_dir* carries a real BUILD_INFO naming a version.

    The tree being replaced must be identifiable as a Clipper install of a known
    version, so an arbitrary folder is never silently adopted as the known-good
    old version and then backed up.
    """

    info = Path(install_dir) / "BUILD_INFO.txt"
    try:
        first = info.read_text(encoding="utf-8", errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return False
    return first.strip().lower().startswith("clipper ") and len(first.strip()) > len("Clipper ")


def _pid_alive(pid: int) -> bool:
    """True only when *pid* names a live process. Never signals it.

    ``os.kill(pid, 0)`` is the portable liveness probe, but Windows reports two
    very different failures through it:

    * a missing process raises ``OSError`` (``ERROR_INVALID_PARAMETER``);
    * a live process this process may not open raises ``PermissionError``.

    ``PermissionError`` subclasses ``OSError``, so the "alive but not ours" case
    must be caught FIRST. Otherwise an access-denied running app is misread as
    exited and the install gets replaced underneath it, which is exactly the
    failure this wait exists to prevent.
    """

    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        # Alive, just not something we are allowed to open or signal.
        return True
    except OSError:
        return False
    return True


def _wait_for_exit(pid: int, timeout: float) -> bool:
    """Return True when *pid* is gone, False on timeout. Never signals it."""

    import time

    if pid <= 0:
        return True
    deadline = time.monotonic() + timeout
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


def _authenticated_base_manifest(config: ProvisionedConfig, envelope: dict) -> dict:
    """Return the signed manifest that describes the tree being replaced.

    The compact scheme authenticates the *target* payload through the signed
    envelope. The old tree needs the same treatment before it becomes the
    rollback backup, so this binds it to the base digest and version the signed
    envelope records. A tree that does not match is never adopted as the
    known-good old version.
    """

    from clipper.update_manifest import (
        ManifestError,
        load_manifest_bytes,
        manifest_digest,
    )

    expected_digest = str(envelope.get("base_manifest_sha256") or "")
    base_version = str(envelope.get("base_version") or "")
    if not expected_digest or not base_version:
        raise EntryError("the signed update does not name the old version it replaces")

    for candidate in sorted(config.transaction_root.glob("ClipperManifest-*.json")):
        try:
            manifest = load_manifest_bytes(candidate.read_bytes())
        except (OSError, ManifestError):
            continue
        if str(manifest.get("version")) != base_version:
            continue
        if manifest_digest(manifest) != expected_digest:
            continue
        return manifest
    raise EntryError(
        "the signed manifest for the old version is missing or does not match"
    )


def apply_staged_update(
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

    * it reads the signed manifest, checksums, and signature from the transaction
      root and verifies them against the pinned keys, before and after the wait;
    * it never calls the journal-driven repair path during planning;
    * it waits for the running app to exit, so the install directory is not
      replaced while Clipper is using it;
    * after the wait it re-verifies the stage again and re-binds the exact
      intended version, so files changed during the wait cannot slip through;
    * it requires the current install to carry real provenance (a BUILD_INFO
      naming a version) and to match the signed manifest for the old version
      before treating it as the known-good old tree;
    * it never deletes: the previous tree becomes the journaled backup, and an
      interrupted swap is recovered by the independent `recover` path.

    With ``relaunch=True`` it starts the newly installed app exactly once, but
    only after activation committed and the live tree verifies against the signed
    target manifest. A swap that fails simply leaves the old app in place, so the
    user can launch it again; a commit whose relaunch cannot start is reported so
    the caller can tell the user to open Clipper themselves.

    With ``apply=False`` it performs all validation and returns the plan, which is
    what the desktop uses to decide whether to show the button.
    """

    from clipper.update_activate import (
        STATE_COMMITTED,
        ActivationBlocked,
        ActivationError,
        activate,
    )
    from clipper.update_recovery import (
        default_inputs,
        verify_backup_matches_manifest,
        verify_signed_envelope,
    )

    staging_root = config.transaction_root / "staged"
    if not staging_root.is_dir():
        raise EntryError("no staged update is available to apply")

    # Trust chain for a compact update:
    #   1. the signed checksums list the envelope (and the base manifest);
    #   2. the envelope carries the target manifest and its digest;
    #   3. the staged tree must match that target manifest.
    # The runner therefore verifies the envelope, not a "target manifest file",
    # because the compact scheme never signs a standalone target manifest.
    envelope_path = None
    for candidate in config.transaction_root.glob("ClipperPayload-*.json"):
        envelope_path = candidate
        break
    if envelope_path is None:
        raise EntryError("no signed envelope is present in the transaction root")
    version = envelope_path.stem.split("-", 1)[1]

    inputs = default_inputs(config.transaction_root, version)
    try:
        target_manifest = verify_signed_envelope(inputs, envelope_path, config.public_keys)
    except Exception as exc:  # noqa: BLE001 - surface trust failures as EntryError
        raise EntryError(f"staged update failed verification: {exc}") from exc
    if str(target_manifest.get("version")) != version:
        raise EntryError("envelope target manifest version does not match its filename")

    try:
        verified = verify_backup_matches_manifest(
            staging_root, target_manifest, allow_extra=True
        )
    except Exception as exc:  # noqa: BLE001
        raise EntryError(f"staged tree does not match the signed manifest: {exc}") from exc

    plan = {
        "action": "activate",
        "version": version,
        "verified_files": verified,
        "staging_root": str(staging_root),
        "install_dir": str(config.install_dir),
        "applied": False,
        "relaunched": False,
    }
    if not apply:
        return plan

    # Wait for the app to exit, then re-verify: the stage or the envelope could
    # have changed in the window between planning and the swap.
    if not _wait_for_exit(wait_pid, wait_timeout):
        raise EntryError("Clipper did not exit; refusing to replace the install")

    try:
        envelope_bytes = envelope_path.read_bytes()
        target_manifest = verify_signed_envelope(inputs, envelope_path, config.public_keys)
        if str(target_manifest.get("version")) != version:
            raise EntryError("signed envelope changed while waiting; refusing to install")
        verify_backup_matches_manifest(staging_root, target_manifest, allow_extra=False)
        # Parse the exact bytes that were just verified, and refuse if the file
        # changed underneath the check, so the base it names cannot be swapped in
        # the gap between verification and planning.
        if envelope_path.read_bytes() != envelope_bytes:
            raise EntryError("signed envelope changed while waiting; refusing to install")
        envelope = json.loads(envelope_bytes.decode("utf-8"))
    except EntryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise EntryError(f"staged update changed while waiting: {exc}") from exc

    # The tree being replaced must look like a real install, so we do not treat an
    # arbitrary folder as the known-good old version, and it must match the signed
    # old-version manifest the envelope authenticated.
    if not _install_has_provenance(config.install_dir):
        raise EntryError("the current install has no version provenance; refusing")
    base_manifest = _authenticated_base_manifest(config, envelope)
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
        )
    except (ActivationError, ActivationBlocked) as exc:
        # Activation restores the old tree before raising, so the previous app is
        # intact and can simply be launched again: no relaunch here.
        raise EntryError(str(exc)) from exc

    plan["applied"] = result.state == STATE_COMMITTED
    plan["state"] = result.state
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
        plan["relaunch_error"] = f"committed tree failed verification: {exc}"
        return plan

    if relaunch:
        plan["relaunched"] = _spawn_app(config)
        if not plan["relaunched"]:
            plan["relaunch_error"] = "the updated app could not be started"
    return plan


def route(config: ProvisionedConfig, *, argv: list[str] | None = None) -> dict:
    """The decision the installed shortcut makes.

    Order:
      1. healthy install -> launch
      2. interrupted transaction, recovery enabled -> recover, then launch
      3. recovery disabled -> do not touch anything, report and exit non-zero
    """

    if _install_healthy(config):
        code = launch(config, argv=argv)
        return {"action": "launched", "exit": code}

    if not config.recovery_enabled:
        raise EntryError(
            "Clipper is missing or incomplete and recovery is disabled in this build."
        )

    if not _journal_present(config):
        raise EntryError(
            "Clipper is missing or incomplete and there is no interrupted update to recover."
        )

    result = recover(config, apply=True)
    if not result.get("applied"):
        raise EntryError("recovery did not apply; the install was left unchanged")

    if not _install_healthy(config):
        raise EntryError("recovery completed but the install is still incomplete")

    code = launch(config, argv=argv)
    return {"action": "recovered_and_launched", "exit": code, "verified_files": result.get("verified_files", 0)}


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
                k: result.get(k) for k in ("version", "verified_files", "state", "relaunched")
            }}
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

