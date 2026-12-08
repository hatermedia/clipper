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


def _wait_for_exit(pid: int, timeout: float) -> bool:
    """Return True when *pid* is gone, False on timeout. Never signals it."""

    import time

    if pid <= 0:
        return True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except (OSError, ProcessLookupError):
            return True
        except PermissionError:
            # Alive but not ours to signal; keep waiting.
            pass
        time.sleep(0.25)
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return True
    return False


def apply_staged_update(
    config: ProvisionedConfig,
    *,
    wait_pid: int = 0,
    wait_timeout: float = 120.0,
    apply: bool = True,
) -> dict:
    """Swap a verified staged tree into place, after last-moment verification.

    This is the actual install step. It is deliberately separate from recovery:

    * it requires a staged tree whose manifest matches a signature-verified
      checksums file, using the same pinned keys as recovery;
    * it re-verifies immediately before the first rename, so a stage that changed
      after the offer cannot be installed;
    * it waits for the running app to exit, so the install directory is never
      replaced while Clipper is using it;
    * it never deletes: the previous tree becomes the journaled backup, and an
      interrupted swap is recovered by the independent `recover` path.

    With ``apply=False`` it performs all validation and returns the plan, which is
    what the desktop uses to decide whether to offer the button at all.
    """

    from clipper.update_activate import (
        STATE_COMMITTED,
        ActivationBlocked,
        ActivationError,
        activate,
        recover_interrupted_activation,
    )
    from clipper.update_recovery import (
        default_inputs,
        verify_backup_matches_manifest,
        verify_signed_manifest,
    )

    staging_root = config.transaction_root / "staged"
    if not staging_root.is_dir():
        raise EntryError("no staged update is available to apply")

    journal_path = config.transaction_root / "activation.json"
    if journal_path.is_file():
        # Resolve anything in flight before starting a new transaction.
        recover_interrupted_activation(config.transaction_root)

    # The expected version comes from the staged manifest's sibling file, not the
    # journal: a committed journal is cleared during recovery, and the trust
    # anchor must be the signed manifest rather than mutable state.
    version = None
    for candidate in config.transaction_root.glob("ClipperManifest-*.json"):
        version = candidate.stem.split("-", 1)[1]
        break
    if version is None and journal_path.is_file():
        try:
            journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
            version = str(journal.get("version") or "") or None
        except (OSError, ValueError):
            version = None
    if version is None:
        raise EntryError("no signed manifest is present in the transaction root")

    inputs = default_inputs(config.transaction_root, version)
    manifest = verify_signed_manifest(inputs, config.public_keys)
    verified = verify_backup_matches_manifest(staging_root, manifest, allow_extra=True)

    plan = {
        "action": "activate",
        "version": manifest.get("version"),
        "verified_files": verified,
        "staging_root": str(staging_root),
        "install_dir": str(config.install_dir),
        "applied": False,
    }
    if not apply:
        return plan

    # Last-moment validation already happened above; now wait for the app to exit
    # before touching the install directory.
    if not _wait_for_exit(wait_pid, wait_timeout):
        raise EntryError("Clipper did not exit; refusing to replace the install")

    backup_dir = config.transaction_root / f"backup-{version}"
    try:
        result = activate(
            config.install_dir,
            staging_root,
            manifest,
            version=str(manifest.get("version") or version),
            base_version="",
            state_root=config.transaction_root,
        )
    except (ActivationError, ActivationBlocked) as exc:
        raise EntryError(str(exc)) from exc

    plan["applied"] = result.state == STATE_COMMITTED
    plan["state"] = result.state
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
            )
            return emit({"applied": bool(result.get("applied")), **{
                k: result.get(k) for k in ("version", "verified_files", "state")
            }}, 0)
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

