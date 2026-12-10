"""Desktop-facing helper for the compact update offer.

Keeps the GUI thin. This module only *describes* whether a compact update is
available and, on an explicit user action, hands off to the stable runner. It
never installs anything itself and never replaces files.

Two independent gates:

1. ``compact_updates_available()`` in :mod:`clipper.update` requires both the
   operator switch and a configured trusted key. It is dark by default.
2. This module additionally requires that the stable runner is present *and*
   provisioned for the exact install root, so an offer is never shown when there
   is no safe way to apply it.

The download is the *payload archive* only. Applying it is a separate, explicit
step performed by the runner, which waits for the app to exit and re-verifies the
staged tree before swapping. No directory is ever replaced while this process is
running.

Apply outcomes are plain JSON written by the runner under
``<transaction_root>/outcomes/apply-<version>.json``. ``read_apply_outcomes`` is
the read-only contract the desktop may use to report what actually happened.

A new launcher can additionally echo the app's per-attempt id plus the digest of
the signed envelope it authenticated, and state what the live install looks like
afterwards. When that outcome proves a specific consented attempt left the signed
base install intact, the desktop may run the ordinary signed *full* installer
once. ``record_fallback_attempt``, ``fallback_decision``,
``prove_authenticated_base_parity`` and ``consume_fallback_attempt`` are the
app-side half of that contract; the parity proof reuses the existing signed
envelope/base-manifest verifiers, and every unproven, unresolved, stale or busy
case keeps the existing manual fallback. The automatic hand-off additionally
requires the *signed* envelope to declare ``setup_interlock_protocol: 1``; a
missing or other declaration is a legacy/manual Setup and never receives a
claim. A terminal ``rolled_back`` journal is accepted only when its exact bytes
match this operation, and the helper archives it under the lock before Setup.
The claim is UTF-16LE without a BOM, so ordinary Unicode install/state paths are
supported without lossy re-encoding.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import update
from .update_manifest import (
    ManifestError,
    SETUP_INTERLOCK_PROTOCOL,
    validate_setup_interlock_protocol,
)

OUTCOME_SCHEMA = 1
OUTCOME_KIND = "compact-apply-outcome"
OUTCOME_DIR = "outcomes"

# --------------------------------------------------------------------------- #
# Automatic signed full-installer fallback
# --------------------------------------------------------------------------- #
# A compact "Restart and install" may leave the old install provably intact
# (``unchanged`` or ``rolled_back``). Only for that exact attempt, and only with
# the user's fresh consent for that exact release, may the app automatically run
# the ordinary signed full installer once. Everything below is the app-owned half
# of that contract; the launcher owns the authenticated outcome half.
FALLBACK_DIR = "fallback"
FALLBACK_SCHEMA = 1
FALLBACK_KIND = "compact-fallback-consent"
FALLBACK_CONSENT = "restart-and-install"
# Consent is bound to one click. It must be recent enough that a relaunch still
# describes the same intent, and the outcome must have been written in the small
# window after that click. These bounds are not used to decide whether Setup is
# still writing: that is proven by the transaction lock and the outcome itself.
FALLBACK_CONSENT_MAX_AGE = 24 * 60 * 60
FALLBACK_OUTCOME_MAX_DELAY = 6 * 60 * 60
FALLBACK_CLOCK_SKEW = 5 * 60
FALLBACK_RECORD_RETENTION = 30 * 24 * 60 * 60

# The launcher's machine-readable install states. Only a state that proves the
# signed base tree is still live may feed an automatic full install.
INSTALL_STATE_INSTALLED = "installed"
INSTALL_STATE_UNCHANGED = "unchanged"
INSTALL_STATE_ROLLED_BACK = "rolled_back"
INSTALL_STATE_UNRESOLVED = "unresolved"
KNOWN_SAFE_INSTALL_STATES = frozenset(
    {INSTALL_STATE_UNCHANGED, INSTALL_STATE_ROLLED_BACK}
)

# Capabilities the launcher must advertise before the app hands it an attempt id.
# A launcher that does not advertise them is left alone (no flags, manual path),
# which is what keeps this change compatible with the 0.9.11 launcher.
LAUNCHER_FALLBACK_CAPABILITIES = frozenset({"attempt-id", "progress"})

_ATTEMPT_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_VERSION_RE = re.compile(r"\d+(?:\.\d+){1,3}\Z")
_TAG_RE = re.compile(r"v?[0-9][0-9A-Za-z._+-]*\Z")


class CompactOfferError(RuntimeError):
    """The compact route cannot be offered or started."""


@dataclass(frozen=True)
class CompactOffer:
    """What the desktop may show, and what it would download."""

    version: str
    base_version: str
    download_bytes: int
    eligible: bool
    reason: str

    @property
    def download_mb(self) -> float:
        return self.download_bytes / (1024 * 1024)

    def label(self) -> str:
        """Short, honest text for the update bar."""

        if not self.eligible:
            return f"Clipper {self.version} is available"
        return (
            f"Clipper {self.version} is available \u00b7 "
            f"smaller update, {self.download_mb:.1f} MB"
        )


# --------------------------------------------------------------------------- #
# Provisioned runner and volume checks
# --------------------------------------------------------------------------- #
def runner_path(install_root: Path | None = None) -> Path | None:
    """The stable runner that lives beside the install root, if provisioned.

    NSIS places it at ``GetParent($INSTDIR)\\ClipperLauncher``, i.e. a sibling of
    the install directory, not a sibling of the per-user data directory. Deriving
    it from the transaction root was wrong and pointed at a path the installer
    never creates.
    """

    root = Path(install_root) if install_root is not None else update._local_install_root()
    if root is None:
        return None
    candidate = Path(root).parent / "ClipperLauncher" / "ClipperLauncher.exe"
    return candidate if candidate.is_file() else None


def _nearest_existing(path: Path) -> Path:
    current = Path(path)
    while not current.exists() and current.parent != current:
        current = current.parent
    return current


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
    except OSError:
        return True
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


def _same_volume(a: Path, b: Path) -> bool:
    try:
        return os.stat(_nearest_existing(a)).st_dev == os.stat(
            _nearest_existing(b)
        ).st_dev
    except OSError:
        return Path(a).drive.lower() == Path(b).drive.lower()


def _free_bytes(path: Path) -> int:
    try:
        return int(shutil.disk_usage(_nearest_existing(path)).free)
    except OSError:
        return 0


def _provisioned_runner(install_root: Path) -> dict | None:
    """Return the runner, config, and exact roots the installer provisioned.

    A runner without a config, a config for a different install, a disabled
    recovery switch, no pinned trust key, or linked/nested roots is not a stable
    hand-off target. Returning ``None`` makes the caller use the full installer
    instead.
    """

    root = Path(install_root)
    exe = runner_path(root)
    if exe is None:
        return None
    config = exe.parent / "launcher.json"
    if not config.is_file() or _is_reparse(config) or _is_reparse(exe):
        return None
    try:
        raw = json.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        return None
    install_value = str(raw.get("install_dir") or "").strip()
    transaction_value = str(raw.get("transaction_root") or "").strip()
    if not install_value or not transaction_value:
        return None
    install = Path(install_value)
    transaction = Path(transaction_value)
    if not install.is_absolute() or not transaction.is_absolute():
        return None
    try:
        if install.resolve() != root.resolve():
            return None
    except OSError:
        return None
    if _is_reparse(install) or _is_reparse(transaction):
        return None
    if _nested(install, transaction):
        return None
    # The stable runner may only apply a compact update when its provisioned
    # switch is on and this build has a pinned release key. Without either there
    # is no safe rollback authority, so the compact route stays closed.
    if not update.signature_enforced():
        return None
    if raw.get("recovery_enabled") is not True:
        return None
    configured_keys = raw.get("public_keys") or []
    if not isinstance(configured_keys, list):
        return None
    if configured_keys:
        normalised = tuple(
            str(key).strip().lower() for key in configured_keys if str(key).strip()
        )
        pinned = tuple(key.lower() for key in update.UPDATE_PUBLIC_KEYS)
        if not normalised or normalised != pinned:
            return None
    return {
        "runner": exe,
        "config": config,
        "install_root": install,
        "transaction_root": transaction,
    }


def _default_transaction_root() -> Path:
    return Path(update._default_state_root())


# --------------------------------------------------------------------------- #
# Launcher capability negotiation
# --------------------------------------------------------------------------- #
def _parse_launcher_capabilities(raw: bytes | str) -> frozenset[str]:
    """Read the capability document a new launcher prints on request.

    Unknown runs, empty output, malformed JSON and an unexpected schema all mean
    "no capabilities": the caller then keeps the old, flag-less handoff rather
    than guessing at an interface the launcher never promised.
    """

    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return frozenset()
    else:
        text = str(raw or "").lstrip("\ufeff")
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return frozenset()
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        return frozenset()
    names: set[str] = set()
    declared = payload.get("capabilities")
    if isinstance(declared, list):
        for item in declared:
            if isinstance(item, str) and item.strip():
                names.add(item.strip().lower().replace("_", "-"))
    for key, value in payload.items():
        if not isinstance(key, str) or value is not True:
            continue
        names.add(key.strip().lower().replace("_", "-"))
    return frozenset(names)


def launcher_capabilities(
    install_root: Path | None = None,
    *,
    runner: Path | str | None = None,
    timeout: float = 6.0,
) -> frozenset[str]:
    """Ask the provisioned launcher which optional apply flags it understands.

    New launchers answer a side-effect-free ``capabilities`` command with a small
    JSON document. An older launcher rejects the unknown command before it does
    anything, so the app falls back to the exact 0.9.11 handoff: no flags, no
    attempt correlation, and therefore only the existing manual full-installer
    offer. The process runs hidden with its working directory outside the install
    root, so probing can never hold the payload folder open.
    """

    if runner is None:
        root = (
            Path(install_root)
            if install_root is not None
            else update._local_install_root()
        )
        if root is None:
            return frozenset()
        provisioned = _provisioned_runner(root)
        if provisioned is None:
            return frozenset()
        exe = provisioned["runner"]
        config = provisioned["config"]
    else:
        exe = Path(runner)
        config = exe.parent / "launcher.json"
    try:
        if not exe.is_file() or not config.is_file():
            return frozenset()
        completed = subprocess.run(
            [str(exe), "--config", str(config), "--json", "capabilities"],
            cwd=str(exe.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=max(1.0, float(timeout)),
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return frozenset()
    if completed.returncode != 0:
        return frozenset()
    return _parse_launcher_capabilities(completed.stdout)


# --------------------------------------------------------------------------- #
# Per-attempt consent for an automatic full-installer fallback
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FallbackDecision:
    """Whether the automatic signed fallback may run, and why not."""

    automatic: bool
    reason: str


def new_attempt_id() -> str:
    """A fresh correlation id for exactly one compact handoff."""

    return str(uuid.uuid4())


def _fallback_root(transaction_root: Path | str | None = None) -> Path:
    root = (
        Path(transaction_root)
        if transaction_root is not None
        else _default_transaction_root()
    )
    return root / FALLBACK_DIR


def _normalised_digest(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if _DIGEST_RE.fullmatch(text) else ""


def _tag_matches_version(tag: str, version: str) -> bool:
    cleaned = tag[1:] if tag.lower().startswith("v") else tag
    return cleaned == version


def _safe_timestamp(value: Any) -> float:
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return 0.0
    return stamp if stamp > 0 else 0.0


def _same_path(left: Any, right: Any) -> bool:
    if not left or not right:
        return False
    try:
        return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(
            os.path.abspath(str(right))
        )
    except (OSError, ValueError):
        return False


def _path_inside(path: Any, root: Any) -> bool:
    """True only when *path* resolves inside *root* (never the root itself)."""

    if not path or not root:
        return False
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def record_fallback_attempt(
    *,
    attempt_id: str,
    version: str,
    base_version: str,
    tag: str,
    envelope_digest: str,
    install_root: Path | str,
    transaction_root: Path | str | None = None,
    now: float | None = None,
) -> Path | None:
    """Persist exactly one consented compact attempt before the handoff.

    This is the app's side of the correlation: a random id, the exact target and
    base versions, the release tag and the digest of the signed envelope the app
    staged, plus the roots it was proved against. It is written atomically and is
    never overwritten. A failure returns ``None`` so the caller can still do the
    ordinary install, just without arming an automatic fallback.
    """

    attempt_id = str(attempt_id or "").strip().lower()
    version = str(version or "").strip()
    base_version = str(base_version or "").strip()
    tag = str(tag or "").strip()
    digest = _normalised_digest(envelope_digest)
    if not _ATTEMPT_ID_RE.fullmatch(attempt_id):
        return None
    if not _VERSION_RE.fullmatch(version) or not _VERSION_RE.fullmatch(base_version):
        return None
    if not _TAG_RE.fullmatch(tag) or not _tag_matches_version(tag, version):
        return None
    if not digest:
        return None
    root = Path(transaction_root) if transaction_root is not None else None
    install = str(install_root or "").strip()
    transaction = str(root if root is not None else "")
    if not install or not transaction:
        return None
    stamp = _safe_timestamp(now if now is not None else time.time())
    if stamp <= 0:
        return None
    folder = _fallback_root(transaction)
    target = folder / f"attempt-{attempt_id}.json"
    payload = {
        "schema": FALLBACK_SCHEMA,
        "kind": FALLBACK_KIND,
        "consent": FALLBACK_CONSENT,
        "attempt_id": attempt_id,
        "version": version,
        "base_version": base_version,
        "tag": tag,
        "envelope_digest": digest,
        "install_root": install,
        "transaction_root": transaction,
        "created_at": stamp,
    }
    temp = target.with_name(target.name + ".part")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if target.exists():
            return None
        temp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(temp, target)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    _prune_fallback_attempts(folder, stamp)
    return target


def _prune_fallback_attempts(folder: Path, now: float) -> None:
    """Best-effort cleanup of updater-owned records only."""

    for pattern in ("attempt-*.json", "attempt-*.json.used", "attempt-*.json.part"):
        try:
            candidates = list(folder.glob(pattern))
        except OSError:
            continue
        for path in candidates:
            try:
                if now - path.stat().st_mtime > FALLBACK_RECORD_RETENTION:
                    path.unlink(missing_ok=True)
            except OSError:
                continue


def _valid_attempt(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    if value.get("schema") != FALLBACK_SCHEMA or value.get("kind") != FALLBACK_KIND:
        return None
    if str(value.get("consent") or "") != FALLBACK_CONSENT:
        return None
    return _decision_record(value)


def _decision_record(value: Any) -> dict | None:
    """Normalise the fields a fallback decision needs, or ``None``.

    Deliberately does not require the file wrapper keys, so a record read from
    disk and the already-normalised summary it produced both work.
    """

    if not isinstance(value, dict):
        return None
    attempt_id = str(value.get("attempt_id") or "").strip().lower()
    if not _ATTEMPT_ID_RE.fullmatch(attempt_id):
        return None
    version = str(value.get("version") or "").strip()
    base_version = str(value.get("base_version") or "").strip()
    tag = str(value.get("tag") or "").strip()
    digest = _normalised_digest(value.get("envelope_digest"))
    created_at = _safe_timestamp(value.get("created_at"))
    install_root = str(value.get("install_root") or "").strip()
    transaction_root = str(value.get("transaction_root") or "").strip()
    if not (
        _VERSION_RE.fullmatch(version)
        and _VERSION_RE.fullmatch(base_version)
        and _TAG_RE.fullmatch(tag)
        and _tag_matches_version(tag, version)
        and digest
        and created_at > 0
        and install_root
        and transaction_root
    ):
        return None
    return {
        "attempt_id": attempt_id,
        "version": version,
        "base_version": base_version,
        "tag": tag,
        "envelope_digest": digest,
        "created_at": created_at,
        "install_root": install_root,
        "transaction_root": transaction_root,
        "record_path": str(value.get("record_path") or ""),
    }


def read_fallback_attempts(
    transaction_root: Path | str | None = None,
) -> list[dict]:
    """Return unconsumed consent records, newest first. Never writes anything."""

    folder = _fallback_root(transaction_root)
    if not folder.is_dir():
        return []
    results: list[dict] = []
    for path in folder.glob("attempt-*.json"):
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        attempt = _valid_attempt(value)
        if attempt is None:
            continue
        attempt["record_path"] = str(path)
        results.append(attempt)
    results.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
    return results


def latest_fallback_attempt(
    transaction_root: Path | str | None = None,
) -> dict | None:
    """The newest unconsumed consent record, or ``None``."""

    attempts = read_fallback_attempts(transaction_root)
    return attempts[0] if attempts else None


def find_fallback_attempt(
    attempt_id: str,
    transaction_root: Path | str | None = None,
) -> dict | None:
    """The unconsumed record for one exact attempt id, or ``None``.

    An outcome must be correlated with *its own* consent record, never with
    whichever record happens to be newest.
    """

    cleaned = str(attempt_id or "").strip().lower()
    if not _ATTEMPT_ID_RE.fullmatch(cleaned):
        return None
    path = _fallback_root(transaction_root) / f"attempt-{cleaned}.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    attempt = _valid_attempt(value)
    if attempt is None or attempt["attempt_id"] != cleaned:
        return None
    attempt["record_path"] = str(path)
    return attempt


def consume_fallback_attempt(
    attempt: dict | None,
    transaction_root: Path | str | None = None,
) -> bool:
    """Atomically claim one consent record. Exactly one caller can win.

    The rename is the whole synchronisation: a second process (or a second launch
    of this one) either finds the file already gone or loses the rename, and then
    must not start Setup.
    """

    if not isinstance(attempt, dict):
        return False
    attempt_id = str(attempt.get("attempt_id") or "").strip().lower()
    if not _ATTEMPT_ID_RE.fullmatch(attempt_id):
        return False
    folder = _fallback_root(transaction_root)
    target = folder / f"attempt-{attempt_id}.json"
    used = folder / f"attempt-{attempt_id}.json.used"
    try:
        os.replace(target, used)
    except OSError:
        return False
    return True


def fallback_attempt_pending(
    attempt: dict | None,
    transaction_root: Path | str | None = None,
) -> bool:
    """True when this consent record is still unclaimed on disk."""

    if not isinstance(attempt, dict):
        return False
    attempt_id = str(attempt.get("attempt_id") or "").strip().lower()
    if not _ATTEMPT_ID_RE.fullmatch(attempt_id):
        return False
    target = _fallback_root(transaction_root) / f"attempt-{attempt_id}.json"
    try:
        return target.is_file()
    except OSError:
        return False


def discard_fallback_attempt(
    attempt_id: str,
    transaction_root: Path | str | None = None,
) -> None:
    """Remove an unspent record after its handoff never started."""

    cleaned = str(attempt_id or "").strip().lower()
    if not _ATTEMPT_ID_RE.fullmatch(cleaned):
        return
    folder = _fallback_root(transaction_root)
    for path in (
        folder / f"attempt-{cleaned}.json",
        folder / f"attempt-{cleaned}.json.part",
        folder / f"attempt-{cleaned}.json.used",
    ):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def outcome_correlation(value: dict) -> dict | None:
    """Extract the launcher's authenticated correlation fields, or ``None``.

    ``None`` means this outcome cannot drive an automatic fallback: it is either
    from an older launcher that never wrote the fields, or internally incomplete.
    The caller keeps its existing manual behaviour in both cases.
    """

    if not isinstance(value, dict):
        return None
    attempt_id = str(value.get("attempt_id") or "").strip().lower()
    digest = _normalised_digest(
        value.get("envelope_digest")
        or value.get("envelope_sha256")
        or value.get("authenticated_envelope_digest")
    )
    state = str(value.get("install_state") or "").strip().lower()
    if not _ATTEMPT_ID_RE.fullmatch(attempt_id) or not digest:
        return None
    if state not in {
        INSTALL_STATE_INSTALLED,
        INSTALL_STATE_UNCHANGED,
        INSTALL_STATE_ROLLED_BACK,
        INSTALL_STATE_UNRESOLVED,
    }:
        return None
    version = str(value.get("version") or "").strip()
    base_version = str(value.get("base_version") or "").strip()
    status = str(value.get("status") or "").strip().lower()
    applied = value.get("applied")
    recorded_at = _safe_timestamp(value.get("recorded_at"))
    if not (
        _VERSION_RE.fullmatch(version)
        and (not base_version or _VERSION_RE.fullmatch(base_version))
        and isinstance(applied, bool)
        and applied == (status == "applied")
        and recorded_at > 0
    ):
        return None
    return {
        "attempt_id": attempt_id,
        "envelope_digest": digest,
        "install_state": state,
        "version": version,
        "base_version": base_version,
        "status": status,
        "applied": applied,
        "recorded_at": recorded_at,
        "transaction_root": str(value.get("transaction_root") or ""),
        "install_root": str(value.get("install_dir") or ""),
    }


def fallback_decision(
    attempt: dict | None,
    correlation: dict | None,
    *,
    now: float,
    installed_version: str | None,
    install_root: Path | str | None,
) -> FallbackDecision:
    """Decide whether one consent record and one outcome may run Setup once.

    Pure and total: every unsafe or uncertain combination returns ``False`` with
    a short machine reason. ``busy`` is deliberately absent; the caller checks
    the transaction lock separately, because a busy transaction is retryable
    while the reasons here are terminal for this consent.
    """

    if not isinstance(attempt, dict):
        return FallbackDecision(False, "no-consent")
    record = _decision_record(attempt)
    if record is None:
        return FallbackDecision(False, "invalid-consent")
    if not isinstance(correlation, dict):
        return FallbackDecision(False, "no-authenticated-outcome")
    if correlation.get("version") != record["version"]:
        return FallbackDecision(False, "version-mismatch")
    # A failure outcome may omit base_version (the launcher only echoes it when
    # it has a plan). The envelope digest already binds the exact signed base the
    # app staged; the installed-state proof below re-proves it locally.
    recorded_base = str(correlation.get("base_version") or "")
    if recorded_base and recorded_base != record["base_version"]:
        return FallbackDecision(False, "base-version-mismatch")
    if correlation.get("envelope_digest") != record["envelope_digest"]:
        return FallbackDecision(False, "envelope-mismatch")
    if correlation.get("attempt_id") != record["attempt_id"]:
        return FallbackDecision(False, "attempt-mismatch")
    if not _same_path(
        correlation.get("transaction_root"), record["transaction_root"]
    ):
        return FallbackDecision(False, "transaction-mismatch")
    if correlation.get("status") not in {"failed", "refused"}:
        return FallbackDecision(False, "not-a-failure")
    if correlation.get("applied") is not False:
        return FallbackDecision(False, "not-a-failure")
    if correlation.get("install_state") not in KNOWN_SAFE_INSTALL_STATES:
        return FallbackDecision(False, "install-not-known-safe")
    if not installed_version:
        return FallbackDecision(False, "no-installed-state")
    if installed_version != record["base_version"]:
        return FallbackDecision(False, "installed-state-mismatch")
    if not _same_path(install_root, record["install_root"]):
        return FallbackDecision(False, "install-root-mismatch")
    created_at = record["created_at"]
    stamp = _safe_timestamp(now)
    if stamp <= 0 or created_at - stamp > FALLBACK_CLOCK_SKEW:
        return FallbackDecision(False, "consent-time-invalid")
    if stamp - created_at > FALLBACK_CONSENT_MAX_AGE:
        return FallbackDecision(False, "stale-consent")
    recorded_at = _safe_timestamp(correlation.get("recorded_at"))
    if recorded_at < created_at - FALLBACK_CLOCK_SKEW:
        return FallbackDecision(False, "outcome-before-consent")
    if recorded_at > created_at + FALLBACK_OUTCOME_MAX_DELAY:
        return FallbackDecision(False, "stale-outcome")
    return FallbackDecision(True, "known-safe")


@dataclass(frozen=True)
class BaseParityProof:
    """The authenticated signed base a fallback may run Setup over.

    Produced only by :func:`prove_authenticated_base_parity`, using the existing
    signed envelope/base-manifest verifiers from ``update_recovery``. The strings
    are the exact facts the full-installer helper must revalidate under its lock.
    ``setup_interlock_protocol`` is the *signed* envelope capability (exactly 1);
    ``journal_sha256`` pins the one terminal ``rolled_back`` journal this proof
    accepted, so the helper can archive exactly those bytes under its lock rather
    than trusting a journal that changed after the proof.
    """

    envelope_path: str
    envelope_sha256: str
    base_version: str
    target_version: str
    install_root: str
    transaction_root: str
    verified_files: int
    installer_name: str = ""
    installer_sha256: str = ""
    lock_path: str = ""
    journal_path: str = ""
    marker_path: str = ""
    claim_path: str = ""
    target_manifest_sha256: str = ""
    setup_interlock_protocol: int = 0
    journal_sha256: str = ""

    def as_interlock(self) -> dict[str, str]:
        """The plain fields the helper script re-checks before Setup runs."""

        return {
            "transaction_root": self.transaction_root,
            "install_root": self.install_root,
            "lock_path": self.lock_path,
            "journal_path": self.journal_path,
            "envelope_path": self.envelope_path,
            "envelope_sha256": self.envelope_sha256,
            "base_version": self.base_version,
            "target_version": self.target_version,
            "installer_sha256": self.installer_sha256,
            "marker_path": self.marker_path,
            "claim_path": self.claim_path,
            "target_manifest_sha256": self.target_manifest_sha256,
            "setup_interlock_protocol": str(self.setup_interlock_protocol),
            "journal_sha256": self.journal_sha256,
        }


def _terminal_journal_fingerprint(
    transaction: Path,
    *,
    install_root: Path,
    base_version: str,
    target_version: str,
    target_manifest_sha256: str,
) -> tuple[bool, str]:
    """Return ``(accepted, sha256)`` for the transaction journal.

    A missing journal is accepted with an empty fingerprint. A present journal is
    accepted only when it is the *terminal* ``rolled_back`` record of this exact
    operation: same signed target manifest digest, versions and install root, with
    its staging/backup paths inside the transaction root. Prepared, swapped,
    verified, committed, malformed, linked or foreign journals are refused; the
    helper repeats this check under the lock and archives only matching bytes.
    """

    from . import update_activate

    path = update_activate.journal_path(transaction)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return True, ""
    except OSError:
        return False, ""
    if stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        return False, ""
    if getattr(info, "st_file_attributes", 0) & 0x400:
        return False, ""
    journal = update_activate.read_journal(transaction)
    if journal is None:
        return False, ""
    if journal.state != update_activate.STATE_ROLLED_BACK:
        return False, ""
    if (
        journal.version != target_version
        or journal.base_version != base_version
        or journal.target_manifest_sha256 != target_manifest_sha256
        or not _same_path(journal.install_dir, install_root)
    ):
        return False, ""
    for candidate in (journal.staging_dir, journal.backup_dir):
        if not _path_inside(candidate, transaction):
            return False, ""
    try:
        return True, update.sha256_file(path).lower()
    except (OSError, update.UpdateError):
        return False, ""


def prove_authenticated_base_parity(
    attempt: dict | None,
    correlation: dict | None,
    *,
    installer_name: str = "",
) -> tuple[BaseParityProof | None, str]:
    """Prove the live install is exactly the authenticated signed base.

    Reuses the existing trust chain rather than re-implementing any crypto:

    * ``update_recovery.select_signed_authority`` verifies the Ed25519-signed
      checksums and the signed envelope against the pinned release key, and
      selects the base manifest by the digest the envelope records;
    * ``update_recovery.verify_backup_matches_manifest`` re-hashes the complete
      live install tree against that signed base manifest;
    * ``update.installed_release_proof`` re-proves the running registered build;
    * the authenticated ``SHA256SUMS-<target>.txt`` names the full installer
      digest, which binds a later API-resolved tag to this exact signed release.

    This hashes the install tree and must run off the Qt UI thread. Returns
    ``(proof, "")`` or ``(None, reason)``; every failure is a refusal.
    """

    record = _decision_record(attempt)
    if record is None:
        return None, "invalid-consent"
    if not isinstance(correlation, dict):
        return None, "no-authenticated-outcome"
    if (
        correlation.get("attempt_id") != record["attempt_id"]
        or correlation.get("envelope_digest") != record["envelope_digest"]
        or correlation.get("version") != record["version"]
    ):
        return None, "identity-mismatch"
    root = Path(record["install_root"])
    transaction = Path(record["transaction_root"])
    try:
        from . import update_recovery

        authority = update_recovery.select_signed_authority(
            transaction, update.UPDATE_PUBLIC_KEYS
        )
    except Exception:  # noqa: BLE001 - missing/invalid signatures are a refusal
        return None, "signed-chain-unavailable"
    try:
        envelope_sha256 = update.sha256_file(authority.envelope_path).lower()
    except Exception:  # noqa: BLE001 - unreadable envelope is a refusal
        return None, "envelope-unreadable"
    if envelope_sha256 != record["envelope_digest"]:
        return None, "envelope-mismatch"
    if (
        str(authority.version) != record["version"]
        or str(authority.base_version) != record["base_version"]
    ):
        return None, "release-identity-mismatch"
    if str(authority.target_manifest.get("version")) != record["version"]:
        return None, "target-manifest-mismatch"
    try:
        protocol = validate_setup_interlock_protocol(
            authority.envelope.get("setup_interlock_protocol")
            if isinstance(getattr(authority, "envelope", None), dict)
            else None
        )
    except ManifestError:
        return None, "setup-interlock-malformed"
    if protocol != SETUP_INTERLOCK_PROTOCOL:
        # Missing or another protocol is a legacy/manual Setup. It must keep the
        # ordinary full-installer flow and must never receive an automatic
        # claim it does not understand.
        return None, "setup-interlock-unsupported"
    envelope = authority.envelope if isinstance(authority.envelope, dict) else {}
    target_manifest_sha256 = str(
        envelope.get("target_manifest_sha256") or ""
    ).lower()
    if not _DIGEST_RE.fullmatch(target_manifest_sha256):
        return None, "target-manifest-mismatch"
    try:
        from . import update_activate

        if update_activate.setup_interlock_present(transaction):
            return None, "setup-interrupted"
    except Exception:  # noqa: BLE001 - uncertainty is never a hand-off
        return None, "setup-interrupted"
    try:
        live = update.installed_release_proof()
    except Exception:  # noqa: BLE001 - no local proof means no automatic install
        live = None
    if live is None or live[1] != record["base_version"] or not _same_path(
        live[0], root
    ):
        return None, "installed-state-changed"
    if update._local_version_file_ok(root) != record["base_version"]:
        return None, "installed-version-changed"
    try:
        verified_files = update_recovery.verify_backup_matches_manifest(
            root, authority.base_manifest, allow_extra=True
        )
    except Exception:  # noqa: BLE001 - any mismatch means "not the signed base"
        return None, "base-parity-mismatch"

    installer_sha256 = ""
    validated_name = ""
    if installer_name:
        try:
            validated_name = update._safe_installer_name(
                installer_name, record["version"]
            )
            name_version = update._installer_name_version(validated_name)
            if name_version is None or update.parse_version(
                name_version
            ) != update.parse_version(record["version"]):
                return None, "installer-version-mismatch"
            checksums_text = authority.checksums_path.read_bytes().decode("utf-8")
            listing = update.parse_checksums(checksums_text)
        except (OSError, UnicodeDecodeError, update.UpdateError):
            return None, "signed-sums-unreadable"
        candidate = listing.get(validated_name.lower(), "")
        if not _DIGEST_RE.fullmatch(candidate or ""):
            return None, "installer-not-in-signed-sums"
        installer_sha256 = candidate

    try:
        from . import update_activate

        lock_path = str(update_activate.transaction_lock_path(transaction))
        journal_path = str(update_activate.journal_path(transaction))
        marker_path = str(update_activate.setup_interlock_path(transaction))
        claim_path = str(update_activate.setup_claim_path(transaction))
    except Exception:  # noqa: BLE001 - without an interlock path there is no handoff
        return None, "interlock-paths-unavailable"

    for value in (
        str(transaction),
        str(root),
        lock_path,
        journal_path,
        marker_path,
        claim_path,
        str(authority.envelope_path),
    ):
        if not value or any(char in value for char in ("\x00", "\r", "\n")):
            # Unicode paths are supported by the UTF-16LE claim, but a control
            # line break would change the claim's structure. Refuse the
            # automatic hand-off instead of writing a silently different path;
            # the manual full installer remains available.
            return None, "interlock-path-not-claim-safe"

    journal_ok, journal_sha256 = _terminal_journal_fingerprint(
        transaction,
        install_root=root,
        base_version=record["base_version"],
        target_version=record["version"],
        target_manifest_sha256=target_manifest_sha256,
    )
    if not journal_ok:
        # A prepared/swapped/verified journal is unresolved; a journal for a
        # different operation is not this attempt's evidence. Only the exact
        # terminal rolled_back record is allowed, and its bytes are pinned so
        # the helper can archive precisely what this proof inspected.
        return None, "activation-journal-blocked"

    return (
        BaseParityProof(
            envelope_path=str(authority.envelope_path),
            envelope_sha256=envelope_sha256,
            base_version=record["base_version"],
            target_version=record["version"],
            install_root=str(root),
            transaction_root=str(transaction),
            verified_files=int(verified_files),
            installer_name=validated_name,
            installer_sha256=installer_sha256,
            lock_path=lock_path,
            journal_path=journal_path,
            marker_path=marker_path,
            claim_path=claim_path,
            target_manifest_sha256=target_manifest_sha256,
            setup_interlock_protocol=protocol,
            journal_sha256=journal_sha256,
        ),
        "",
    )


def transaction_settled(
    transaction_root: Path | str | None = None,
) -> tuple[bool, str]:
    """Prove no launcher transaction is still in flight before an auto launch.

    Elapsed time is never used for this. A durable automatic-Setup marker/claim,
    a journal that still needs recovery, an unavailable lock, or an actual lock
    holder all mean "not settled"; only a record-free, acquirable lock over a
    journal that is absent or terminal ``rolled_back`` does. The full-installer
    helper later revalidates and archives exactly that terminal journal under the
    same byte lock it takes before Setup.
    """

    from . import update_activate

    root = (
        Path(transaction_root)
        if transaction_root is not None
        else _default_transaction_root()
    )
    try:
        if update_activate.setup_interlock_present(root):
            return False, "setup-interrupted"
    except Exception:  # noqa: BLE001 - uncertainty is never settled
        return False, "setup-interrupted"
    try:
        if update_activate.recovery_needed(root):
            return False, "recovery-pending"
    except Exception:  # noqa: BLE001 - unreadable journal is uncertainty
        return False, "recovery-unreadable"
    try:
        with update_activate.transaction_lock(root):
            return True, ""
    except update_activate.SetupInterlockBlocked:
        return False, "setup-interrupted"
    except update_activate.TransactionBusy:
        return False, "busy"
    except Exception:  # noqa: BLE001 - lock unavailable is uncertainty
        return False, "lock-unavailable"


# --------------------------------------------------------------------------- #
# Offer
# --------------------------------------------------------------------------- #
def build_offer(
    release: update.ReleaseInfo | None,
    install_root: Path | None = None,
    transaction_root: Path | None = None,
) -> CompactOffer | None:
    """Return a compact offer, or ``None`` when the route is not usable.

    Returns ``None`` (not an error) for every ordinary "not available" case: the
    feature is off, the build has no trusted key, the release has no compact
    assets, the runner is not provisioned for this exact install root, or the
    transaction root is on another volume. That keeps the caller's fallback
    simple: show the normal full-installer prompt.
    """

    if release is None:
        return None
    if not update.compact_updates_available():
        return None
    if not release.has_compact_payload:
        return None

    root = Path(install_root) if install_root is not None else update._local_install_root()
    if root is None:
        return None
    transaction = (
        Path(transaction_root)
        if transaction_root is not None
        else _default_transaction_root()
    )
    try:
        from . import update_activate

        if update_activate.setup_interlock_present(transaction):
            return None
    except Exception:  # noqa: BLE001 - uncertainty never offers a compact update
        return None
    provisioned = _provisioned_runner(root)
    if provisioned is None:
        return None
    try:
        if provisioned["transaction_root"].resolve() != transaction.resolve():
            return None
    except OSError:
        return None
    if not _same_volume(root, transaction):
        return None

    try:
        plan = update.plan_compact_update(release, install_root=root)
    except update.UpdateError:
        return None

    if not plan.eligible:
        return CompactOffer(
            version=release.version,
            base_version=release.payload_base_version or "",
            download_bytes=0,
            eligible=False,
            reason=plan.reason,
        )

    if plan.install_root is None:
        return None
    try:
        if Path(plan.install_root).resolve() != root.resolve():
            return None
    except OSError:
        return None

    return CompactOffer(
        version=release.version,
        base_version=release.payload_base_version or "",
        download_bytes=int(plan.payload_bytes or 0),
        eligible=True,
        reason="eligible",
    )


def download_offer(
    release: update.ReleaseInfo,
    progress: update.DownloadProgress | None = None,
    timeout: float = 60.0,
    install_root: Path | None = None,
) -> tuple[Path, dict]:
    """Download and verify the compact payload archive. Does not install.

    Returns the archive path and the plan summary. Trust comes from the signed
    checksums via :func:`update.download_compact_payload`; a failure raises
    ``UpdateError`` and the caller should fall back to the full installer.
    """

    if not update.compact_updates_available():
        raise CompactOfferError("compact updates are not enabled in this build")
    plan = update.plan_compact_update(release, install_root=install_root)
    if not plan.eligible:
        raise CompactOfferError(f"compact update is not eligible: {plan.reason}")

    archive = update.download_compact_payload(plan, progress=progress, timeout=timeout)
    return archive, dict(plan.plan_summary or {})


# --------------------------------------------------------------------------- #
# Staging the exact signed chain
# --------------------------------------------------------------------------- #
def _checked_asset_name(name: str, pattern, kind: str) -> str:
    try:
        return update._safe_asset_name(name, pattern, kind)  # noqa: SLF001
    except update.UpdateError as exc:
        raise CompactOfferError(str(exc)) from exc


def stage_for_runner(
    release: update.ReleaseInfo,
    archive: Path,
    transaction_root: Path,
    install_root: Path | None = None,
) -> dict:
    """Stage an update while holding the shared transaction lock.

    If another process owns the transaction, staging is refused without writing
    anything.
    """

    from . import update_activate

    try:
        with update_activate.transaction_lock(transaction_root):
            return _stage_for_runner(
                release, archive, transaction_root, install_root=install_root
            )
    except update_activate.SetupInterlockBlocked as exc:
        raise CompactOfferError(str(exc)) from exc
    except update_activate.TransactionBusy as exc:
        raise CompactOfferError(
            "another update transaction is active; refusing to stage"
        ) from exc


def _stage_for_runner(
    release: update.ReleaseInfo,
    archive: Path,
    transaction_root: Path,
    install_root: Path | None = None,
) -> dict:
    """Stage the verified archive into a layout the runner can actually consume.

    Everything lands directly under ``transaction_root``:

    * ``staged/`` holds the reconstructed tree;
    * the signed base manifest keeps its **exact signed basename**
      (``ClipperManifest-<base>.json``);
    * ``SHA256SUMS-<target>.txt`` and its ``.sig`` are the exact signed bytes;
    * ``ClipperPayload-<target>.json`` is the signed envelope, which carries the
      target manifest digest and names the base manifest digest.

    The install directory is never touched. The transaction root must be the one
    the provisioned launcher names, on the same volume as the install, with room
    for the complete target tree.
    """

    root = Path(install_root) if install_root is not None else update._local_install_root()
    if root is None:
        raise CompactOfferError("this build has no installed root")
    transaction_root = Path(transaction_root)
    from . import update_activate

    if update_activate.setup_interlock_present(transaction_root):
        raise CompactOfferError(
            "an automatic Setup was interrupted; compact updates are paused "
            "until support reconciles the install"
        )

    provisioned = _provisioned_runner(root)
    if provisioned is None:
        raise CompactOfferError(
            "the stable runner is not provisioned for this install root"
        )
    try:
        if provisioned["transaction_root"].resolve() != transaction_root.resolve():
            raise CompactOfferError(
                "the transaction root does not match the provisioned launcher"
            )
    except OSError as exc:
        raise CompactOfferError("the transaction root is unusable") from exc
    if not _same_volume(root, transaction_root):
        raise CompactOfferError(
            "the transaction root is on a different volume from the install"
        )

    try:
        from . import update_activate

        if update_activate.recovery_needed(transaction_root):
            # A stale journal over a healthy verified tree is reconciled here;
            # an unresolved one blocks the new stage instead of being overwritten.
            update_activate.recover_interrupted_activation(
                transaction_root,
                install_dir=root,
                public_keys=update.UPDATE_PUBLIC_KEYS,
            )
            if update_activate.recovery_needed(transaction_root):
                raise CompactOfferError("an earlier update could not be reconciled")
    except CompactOfferError:
        raise
    except Exception as exc:
        raise CompactOfferError(
            f"an earlier update could not be reconciled: {exc}"
        ) from exc

    plan = update.plan_compact_update(release, install_root=root)
    if not plan.eligible:
        raise CompactOfferError(f"compact update is not eligible: {plan.reason}")
    if plan.install_root is None:
        raise CompactOfferError("the plan is not bound to an install root")
    try:
        if Path(plan.install_root).resolve() != root.resolve():
            raise CompactOfferError("the plan was proved against a different install root")
    except OSError as exc:
        raise CompactOfferError("the install root is unusable") from exc

    if not plan.signed_manifest_bytes or not plan.signed_signature_bytes:
        raise CompactOfferError("the plan has no signed materials to stage")

    version = str(plan.release.version if plan.release else release.version)
    base_version = str(plan.release.payload_base_version if plan.release else "")
    base_name = _checked_asset_name(
        plan.base_manifest_name
        or (plan.release.payload_base_manifest_name if plan.release else ""),
        update._BASE_MANIFEST_NAME_RE,
        "base manifest",
    )
    envelope_name = _checked_asset_name(
        plan.envelope_name
        or (plan.release.payload_envelope_name if plan.release else ""),
        update._PAYLOAD_ENVELOPE_NAME_RE,
        "payload envelope",
    )
    if plan.base_manifest_name and base_name != plan.base_manifest_name:
        raise CompactOfferError("the signed base manifest name changed")
    if plan.envelope_name and envelope_name != plan.envelope_name:
        raise CompactOfferError("the signed envelope name changed")
    base_name_version = update._BASE_MANIFEST_NAME_RE.fullmatch(base_name).group(1)
    envelope_version = update._PAYLOAD_ENVELOPE_NAME_RE.fullmatch(envelope_name).group(1)
    if base_name_version != base_version or envelope_version != version:
        raise CompactOfferError("the signed asset names do not match their versions")

    envelope = plan.envelope if isinstance(plan.envelope, dict) else {}
    target_manifest = envelope.get("target_manifest")
    if not isinstance(target_manifest, dict):
        raise CompactOfferError("the plan has no target manifest")
    target_bytes = int(target_manifest.get("total_bytes") or 0)
    if _free_bytes(transaction_root) < target_bytes + 16 * 1024 * 1024:
        raise CompactOfferError(
            "there is not enough free space on the install volume to stage the update"
        )

    transaction_root.mkdir(parents=True, exist_ok=True)
    staging = transaction_root / "staged"

    try:
        # Stage under the transaction root; stage_payload creates a random
        # ``staged-*`` child there, which we then move to the exact path.
        result = update.stage_compact_update(plan, archive, transaction_root)
    except (ManifestError, update.UpdateError) as exc:
        raise CompactOfferError(str(exc)) from exc

    built = Path(result.staging_root)
    if built != staging:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        built.replace(staging)

    # Write the signed chain the runner verifies against: the exact base manifest
    # under the name the release signed, the exact checksums/signature bytes, and
    # the signed envelope. No signed basename is ever rewritten.
    checksums_name = f"SHA256SUMS-{version}.txt"
    (transaction_root / base_name).write_bytes(plan.signed_manifest_bytes)
    (transaction_root / checksums_name).write_bytes(plan.signed_checksums_bytes)
    (transaction_root / f"{checksums_name}.sig").write_bytes(
        plan.signed_signature_bytes
    )
    if plan.signed_envelope_bytes:
        (transaction_root / envelope_name).write_bytes(plan.signed_envelope_bytes)

    # Remove artifacts from an earlier target so the runner's authority selection
    # can never be ambiguous. Only exact updater-owned names in this root.
    keep = {base_name, checksums_name, f"{checksums_name}.sig", envelope_name}
    for pattern in (
        "ClipperManifest-*.json",
        "SHA256SUMS-*.txt",
        "SHA256SUMS-*.txt.sig",
        "ClipperPayload-*.json",
    ):
        for candidate in transaction_root.glob(pattern):
            if candidate.name not in keep and candidate.is_file():
                candidate.unlink(missing_ok=True)

    return {
        "staging_root": str(staging),
        "verified_files": result.verified_files,
        "complete": result.complete,
        "version": version,
        "base_version": base_version,
        "base_manifest_name": base_name,
        "envelope_name": envelope_name,
        "envelope_digest": (
            hashlib.sha256(plan.signed_envelope_bytes).hexdigest()
            if plan.signed_envelope_bytes
            else ""
        ),
        "base_manifest_digest": hashlib.sha256(plan.signed_manifest_bytes).hexdigest(),
        "install_root": str(root),
        "transaction_root": str(transaction_root),
    }


def hand_off_to_runner(
    install_root: Path,
    *,
    wait_pid: int,
    launcher: Path | None = None,
    transaction_root: Path | None = None,
) -> dict:
    """Ask the stable runner to apply the staged update after this app exits.

    The runner re-verifies the staged tree with its pinned keys, waits for
    ``wait_pid`` to exit, then swaps. The caller must not have changed anything in
    the install directory; it only asks for a handoff.

    If *transaction_root* is supplied it must be the exact provisioned root. The
    runner path and config always come from the install root, never from the
    caller's mutable state.
    """

    root = Path(install_root)
    exe = Path(launcher) if launcher is not None else runner_path(root)
    if exe is None or not exe.is_file():
        raise CompactOfferError("the stable runner is not provisioned")
    config = exe.parent / "launcher.json"
    if not config.is_file():
        raise CompactOfferError("the stable runner has no provisioned config")

    provisioned = _provisioned_runner(root)
    if provisioned is None:
        raise CompactOfferError(
            "the stable runner is not provisioned for this install root"
        )
    if exe.resolve() != provisioned["runner"].resolve():
        raise CompactOfferError("the runner path is not the provisioned launcher")
    transaction = provisioned["transaction_root"]
    if transaction_root is not None:
        try:
            if Path(transaction_root).resolve() != transaction.resolve():
                raise CompactOfferError(
                    "the transaction root does not match the provisioned launcher"
                )
        except OSError as exc:
            raise CompactOfferError("the transaction root is unusable") from exc

    if not (transaction / "staged").is_dir():
        raise CompactOfferError("no staged update is available to apply")
    if not list(transaction.glob("ClipperPayload-*.json")):
        raise CompactOfferError("the staged update has no signed envelope")
    if not list(transaction.glob("ClipperManifest-*.json")):
        raise CompactOfferError("the staged update has no signed base manifest")
    if not _same_volume(root, transaction):
        raise CompactOfferError(
            "the transaction root is on a different volume from the install"
        )
    if _free_bytes(transaction) < 8 * 1024 * 1024:
        raise CompactOfferError(
            "there is not enough free space to finish the update safely"
        )

    return {
        "runner": str(exe),
        "config": str(config),
        "wait_pid": int(wait_pid),
        "install_root": str(root),
        "transaction_root": str(transaction),
    }


# --------------------------------------------------------------------------- #
# Durable apply outcomes (read-only contract)
# --------------------------------------------------------------------------- #
def _outcome_root(transaction_root: Path | None = None) -> Path:
    root = Path(transaction_root) if transaction_root is not None else _default_transaction_root()
    return root / OUTCOME_DIR


def read_apply_outcomes(transaction_root: Path | None = None) -> list[dict]:
    """Return recorded apply outcomes, newest first. Never writes anything.

    Each item is plain JSON with at least::

        schema         1
        kind           "compact-apply-outcome"
        version        release version the outcome is keyed by
        base_version   version the update replaced
        status         "applied" | "failed" | "refused"
        applied        bool
        relaunched     bool
        verified_files int
        detail         short, plain-text reason (empty on success)
        recorded_at    Unix timestamp (float)

    A missing or unreadable outcome file is skipped; this reader never raises for
    corrupt data and never interprets a file as executable content.
    """

    folder = _outcome_root(transaction_root)
    if not folder.is_dir():
        return []
    results: list[tuple[float, dict]] = []
    for path in folder.glob("apply-*.json"):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            stamp = path.stat().st_mtime
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(value, dict):
            continue
        if value.get("schema") != OUTCOME_SCHEMA or value.get("kind") != OUTCOME_KIND:
            continue
        results.append((float(value.get("recorded_at") or stamp), value))
    results.sort(key=lambda item: item[0], reverse=True)
    return [value for _stamp, value in results]


def latest_apply_outcome(transaction_root: Path | None = None) -> dict | None:
    """Return the newest recorded apply outcome, or ``None``."""

    outcomes = read_apply_outcomes(transaction_root)
    return outcomes[0] if outcomes else None


def describe_blockers(release: update.ReleaseInfo | None) -> dict:
    """Return a precise reason the compact route is unavailable, for logs."""

    if release is None:
        return {"available": False, "reason": "no_release"}
    if not update.compact_updates_available():
        return {
            "available": False,
            "reason": "dark",
            "detail": "compact updates need the operator switch and a trusted key",
        }
    if not release.has_compact_payload:
        return {"available": False, "reason": "no_assets"}
    install_root = update._local_install_root()
    if install_root is None:
        return {"available": False, "reason": "not_installed"}
    try:
        from . import update_activate

        if update_activate.setup_interlock_present(_default_transaction_root()):
            return {
                "available": False,
                "reason": "setup_interrupted",
                "detail": (
                    "an automatic Setup was interrupted; compact updates stay "
                    "paused until support reconciles the install"
                ),
            }
    except Exception:  # noqa: BLE001 - uncertainty is not availability
        return {"available": False, "reason": "setup_interrupted"}
    provisioned = _provisioned_runner(install_root)
    if provisioned is None:
        return {
            "available": False,
            "reason": "no_runner",
            "detail": "the stable runner is not provisioned for this install root",
        }
    try:
        if provisioned["transaction_root"].resolve() != _default_transaction_root().resolve():
            return {
                "available": False,
                "reason": "runner_config_mismatch",
                "detail": "the provisioned transaction root is not the state root",
            }
    except OSError:
        return {"available": False, "reason": "runner_config_mismatch"}
    if not _same_volume(install_root, provisioned["transaction_root"]):
        return {
            "available": False,
            "reason": "cross_volume",
            "detail": "the transaction root is on another volume",
        }
    plan = update.plan_compact_update(release, install_root=install_root)
    if not plan.eligible:
        return {"available": False, "reason": plan.reason}
    try:
        payload = json.loads(json.dumps(plan.report()))
    except (TypeError, ValueError):
        payload = {}
    return {"available": True, "reason": "eligible", "plan": payload}
