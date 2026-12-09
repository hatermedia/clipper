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
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from . import update
from .update_manifest import ManifestError

OUTCOME_SCHEMA = 1
OUTCOME_KIND = "compact-apply-outcome"
OUTCOME_DIR = "outcomes"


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
