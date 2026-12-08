"""Desktop-facing helper for the compact update offer.

Keeps the GUI thin. This module only *describes* whether a compact update is
available and, on an explicit user action, hands off to the stable runner. It
never installs anything itself and never replaces files.

Two independent gates:

1. ``compact_updates_available()`` in :mod:`clipper.update` requires both the
   operator switch and a configured trusted key. It is dark by default.
2. This module additionally requires that the stable runner is present, so an
   offer is never shown when there is no safe way to apply it.

The download is the *payload archive* only. Applying it is a separate, explicit
step performed by the runner, which waits for the app to exit and re-verifies the
staged tree before swapping. No directory is ever replaced while this process is
running.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import update
from .update_manifest import ManifestError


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


def build_offer(release: update.ReleaseInfo | None) -> CompactOffer | None:
    """Return a compact offer, or ``None`` when the route is not usable.

    Returns ``None`` (not an error) for every ordinary "not available" case: the
    feature is off, the build has no trusted key, the release has no compact
    assets, or the runner is not provisioned. That keeps the caller's fallback
    simple: show the normal full-installer prompt.
    """

    if release is None:
        return None
    if not update.compact_updates_available():
        return None
    if not release.has_compact_payload:
        return None

    install_root = update._local_install_root()
    if install_root is None:
        return None
    transaction_root = update._default_state_root()
    if runner_path(install_root) is None:
        return None

    try:
        plan = update.plan_compact_update(release)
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
) -> tuple[Path, dict]:
    """Download and verify the compact payload archive. Does not install.

    Returns the archive path and the plan summary. Trust comes from the signed
    checksums via :func:`update.download_compact_payload`; a failure raises
    ``UpdateError`` and the caller should fall back to the full installer.
    """

    if not update.compact_updates_available():
        raise CompactOfferError("compact updates are not enabled in this build")
    plan = update.plan_compact_update(release)
    if not plan.eligible:
        raise CompactOfferError(f"compact update is not eligible: {plan.reason}")

    archive = update.download_compact_payload(plan, progress=progress, timeout=timeout)
    return archive, dict(plan.plan_summary or {})


def stage_for_runner(
    release: update.ReleaseInfo,
    archive: Path,
    transaction_root: Path,
) -> dict:
    """Stage the verified archive into a layout the runner can actually consume.

    Everything lands directly under ``transaction_root``:

    * ``staged/`` holds the reconstructed tree;
    * ``ClipperManifest-<version>.json`` is the exact signed manifest bytes;
    * ``SHA256SUMS-<version>.txt`` and its ``.sig`` are the exact signed bytes;
    * ``ClipperPayload-<version>.json`` is the signed envelope, which carries the
      target manifest digest.

    ``stage_payload`` does not emit any of those on its own, so without this the
    runner would find a stage but no trust anchor. The install directory is never
    touched.
    """

    plan = update.plan_compact_update(release)
    if not plan.eligible:
        raise CompactOfferError(f"compact update is not eligible: {plan.reason}")
    if not plan.signed_manifest_bytes or not plan.signed_signature_bytes:
        raise CompactOfferError("the plan has no signed materials to stage")

    from . import update_activate

    transaction_root = Path(transaction_root)
    staging = transaction_root / "staged"

    try:
        # Stage under the transaction root; stage_payload creates a random
        # ``staged-*`` child there, which we then move to the exact path.
        result = update.stage_compact_update(plan, archive, transaction_root)
    except (ManifestError, update.UpdateError) as exc:
        raise CompactOfferError(str(exc)) from exc

    import shutil
    built = Path(result.staging_root)
    if built != staging:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        built.replace(staging)

    version = str(plan.release.version if plan.release else release.version)
    # Write the signed chain the runner verifies against: manifest, checksums,
    # signature, envelope. These are the exact bytes the plan validated.
    (transaction_root / f"ClipperManifest-{version}.json").write_bytes(
        plan.signed_manifest_bytes
    )
    (transaction_root / f"SHA256SUMS-{version}.txt").write_bytes(
        plan.signed_checksums_bytes
    )
    (transaction_root / f"SHA256SUMS-{version}.txt.sig").write_bytes(
        plan.signed_signature_bytes
    )
    if plan.signed_envelope_bytes:
        (transaction_root / f"ClipperPayload-{version}.json").write_bytes(
            plan.signed_envelope_bytes
        )

    return {
        "staging_root": str(result.staging_root),
        "verified_files": result.verified_files,
        "complete": result.complete,
        "version": version,
    }


def hand_off_to_runner(
    install_root: Path,
    *,
    wait_pid: int,
    launcher: Path | None = None,
) -> dict:
    """Ask the stable runner to apply the staged update after this app exits.

    The runner re-verifies the staged tree with its pinned keys, waits for
    ``wait_pid`` to exit, then swaps. The caller must not have changed anything in
    the install directory; it only asks for a handoff.
    """

    exe = launcher or runner_path(install_root)
    if exe is None:
        raise CompactOfferError("the stable runner is not provisioned")
    config = exe.parent / "launcher.json"
    if not config.is_file():
        raise CompactOfferError("the stable runner has no provisioned config")
    return {
        "runner": str(exe),
        "config": str(config),
        "wait_pid": int(wait_pid),
    }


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
    transaction_root = update._default_state_root()
    if runner_path(install_root) is None:
        return {
            "available": False,
            "reason": "no_runner",
            "detail": "the stable runner is not provisioned beside the install",
        }
    plan = update.plan_compact_update(release)
    if not plan.eligible:
        return {"available": False, "reason": plan.reason}
    try:
        payload = json.loads(json.dumps(plan.report()))
    except (TypeError, ValueError):
        payload = {}
    return {"available": True, "reason": "eligible", "plan": payload}

