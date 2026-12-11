"""Installed-product driver for the packaged compact runtime QA.

The harness never imports product code itself and never writes an apply outcome.
This helper imports the exact installed ``_internal`` tree, calls only the same
approved download/stage/consent functions the desktop app calls after its user
boundary, and prints one JSON object:

  * ``stage``   - discover the runner-only release, prove the compact offer,
                  download and verify the signed payload, and stage the exact
                  signed chain into the provisioned transaction root;
  * ``consent`` - record the app's own per-attempt fallback consent. This is the
                  same record the desktop writes on an explicit user action.

Applying, relaunching and the automatic full fallback are never performed here.
The real packaged launcher and the real relaunched app own those steps, so the
outcome record can only be written by the product.

Exit 0 means the mode-specific contract held, 2 a product failure, 3 a harness
or configuration refusal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ATTEMPT_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)
DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
VERSION_RE = re.compile(r"\d+(?:\.\d+){1,3}\Z")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def emit(payload: dict, code: int) -> int:
    print(json.dumps(payload, indent=2, sort_keys=True))
    return code


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def import_installed(install_root: Path):
    internal = install_root / "_internal"
    if not internal.is_dir():
        raise RuntimeError(f"installed _internal tree missing: {internal}")
    sys.path.insert(0, str(internal))
    import clipper  # noqa: F401
    import clipper.update as update  # noqa: WPS433
    import clipper.compact_offer as compact_offer  # noqa: WPS433

    module_file = Path(update.__file__).resolve()
    if internal.resolve() not in module_file.parents:
        raise RuntimeError(
            f"imported update.py from outside the installed tree: {module_file}"
        )
    return clipper, update, compact_offer, module_file


def module_identity(clipper, update, module_file: Path, expected_key: str) -> dict:
    key = expected_key.lower()
    keys = tuple(str(item).lower() for item in update.UPDATE_PUBLIC_KEYS)
    return {
        "module_file": str(module_file),
        "module_sha256": sha256(module_file),
        "product_version": getattr(clipper, "__version__", None),
        "update_version": getattr(update, "__version__", None),
        "compact_switched": bool(getattr(update, "COMPACT_UPDATES", False)),
        "compact_available": bool(update.compact_updates_available()),
        "pinned_key": key,
        "pinned_key_present": key in keys,
        "update_public_keys": list(update.UPDATE_PUBLIC_KEYS),
        "python_version": sys.version.split()[0],
    }


def stage(
    update,
    compact_offer,
    args: argparse.Namespace,
    identity: dict,
) -> dict:
    result: dict = {"ok": False, "mode": "stage", "module_identity": identity}
    release = update.check_for_update()
    if release is None:
        result["error"] = "no newer release was offered"
        return result
    if str(release.version) != args.target_version:
        result["error"] = (
            f"offered release {release.version} is not {args.target_version}"
        )
        return result
    if str(release.tag) != args.tag:
        result["error"] = f"offered tag {release.tag} is not {args.tag}"
        return result
    if str(release.payload_base_version or "") != args.base_version:
        result["error"] = (
            f"offered base {release.payload_base_version!r} is not "
            f"{args.base_version!r}"
        )
        return result

    offer = compact_offer.build_offer(
        release,
        install_root=Path(args.install_root),
        transaction_root=Path(args.transaction_root),
    )
    result["offer"] = None if offer is None else {
        "version": offer.version,
        "base_version": offer.base_version,
        "download_bytes": offer.download_bytes,
        "eligible": offer.eligible,
        "reason": offer.reason,
    }
    if offer is None or not offer.eligible:
        result["error"] = "compact offer is absent or ineligible"
        return result

    archive, summary = compact_offer.download_offer(
        release, install_root=Path(args.install_root)
    )
    staged = compact_offer.stage_for_runner(
        release,
        archive,
        Path(args.transaction_root),
        install_root=Path(args.install_root),
    )
    archive_sha = sha256(Path(archive))
    result["archive"] = {
        "path": str(archive),
        "bytes": int(Path(archive).stat().st_size),
        "sha256": archive_sha,
    }
    result["plan_summary"] = summary
    result["staged"] = staged
    contract = {
        "payload_bytes_ok": (
            int(result["archive"]["bytes"]) == int(args.expected_payload_bytes)
        ),
        "payload_sha_ok": archive_sha == args.expected_payload_sha256,
        "envelope_digest_ok": (
            str(staged.get("envelope_digest") or "")
            == args.expected_envelope_sha256
        ),
        "base_manifest_digest_ok": (
            str(staged.get("base_manifest_digest") or "")
            == args.expected_base_manifest_sha256
        ),
        "target_version_ok": str(staged.get("version") or "") == args.target_version,
        "base_version_ok": (
            str(staged.get("base_version") or "") == args.base_version
        ),
        "complete": bool(staged.get("complete")),
        "verified_files": int(staged.get("verified_files") or 0),
    }
    result["contract"] = contract
    result["ok"] = all(
        [
            contract["payload_bytes_ok"],
            contract["payload_sha_ok"],
            contract["envelope_digest_ok"],
            contract["base_manifest_digest_ok"],
            contract["target_version_ok"],
            contract["base_version_ok"],
            contract["complete"],
            contract["verified_files"] > 0,
        ]
    )
    return result


def validate_staged_summary(
    raw,
    *,
    target_version: str,
    base_version: str,
    envelope_sha256: str,
) -> tuple[dict | None, str]:
    """Return the projected consent summary, or a precise refusal reason.

    The stage response is a diagnostic envelope; the full response contains
    ``staged``. This is the one consumer-side place that accepts either the
    projected summary or the wrapped response and validates the identity fields.
    A missing, empty or mismatched field is a refusal, never a default.
    """

    if isinstance(raw, dict) and isinstance(raw.get("staged"), dict):
        raw = raw["staged"]
    if not isinstance(raw, dict):
        return None, "staged summary missing"
    version = str(raw.get("version") or "").strip()
    base = str(raw.get("base_version") or "").strip()
    digest = str(raw.get("envelope_digest") or "").strip().lower()
    if not VERSION_RE.fullmatch(version):
        return None, "staged version missing or invalid"
    if not VERSION_RE.fullmatch(base):
        return None, "staged base version missing or invalid"
    if version != target_version:
        return None, "staged version does not match the run"
    if base != base_version:
        return None, "staged base version does not match the run"
    if not DIGEST_RE.fullmatch(digest):
        return None, "staged envelope digest missing or invalid"
    if digest != str(envelope_sha256 or "").strip().lower():
        return None, "staged envelope digest does not match the signed asset"
    return {"version": version, "base_version": base, "envelope_digest": digest}, ""


def consent(
    compact_offer,
    args: argparse.Namespace,
    identity: dict,
) -> dict:
    result: dict = {"ok": False, "mode": "consent", "module_identity": identity}
    attempt_id = str(args.attempt_id or "").strip().lower()
    if not ATTEMPT_ID_RE.fullmatch(attempt_id):
        result["error"] = "attempt id is not a UUID string"
        return result
    staged, reason = validate_staged_summary(
        read_json(Path(args.staged_json)),
        target_version=args.target_version,
        base_version=args.base_version,
        envelope_sha256=args.expected_envelope_sha256,
    )
    if staged is None:
        result["error"] = reason
        return result
    envelope_digest = staged["envelope_digest"]

    path = compact_offer.record_fallback_attempt(
        attempt_id=attempt_id,
        version=args.target_version,
        base_version=args.base_version,
        tag=args.tag,
        envelope_digest=envelope_digest,
        install_root=Path(args.install_root),
        transaction_root=Path(args.transaction_root),
    )
    record = read_json(Path(path)) if path else None
    result["attempt_id"] = attempt_id
    result["record"] = str(path) if path else None
    result["record_payload"] = record
    result["ok"] = (
        path is not None
        and isinstance(record, dict)
        and str(record.get("attempt_id") or "") == attempt_id
        and str(record.get("version") or "") == args.target_version
        and str(record.get("base_version") or "") == args.base_version
        and str(record.get("tag") or "") == args.tag
        and str(record.get("envelope_digest") or "").lower() == envelope_digest
    )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True, choices=("stage", "consent"))
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--transaction-root", required=True)
    parser.add_argument("--target-version", required=True)
    parser.add_argument("--base-version", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--expected-public-key", required=True)
    parser.add_argument("--expected-payload-sha256", default="")
    parser.add_argument("--expected-payload-bytes", type=int, default=0)
    parser.add_argument("--expected-envelope-sha256", default="")
    parser.add_argument("--expected-base-manifest-sha256", default="")
    parser.add_argument("--staged-json", default="")
    parser.add_argument("--attempt-id", default="")
    args = parser.parse_args(argv)

    if not DIGEST_RE.fullmatch(args.expected_public_key.lower()):
        return emit({"ok": False, "error": "expected public key is not a digest"}, 3)
    try:
        clipper, update, compact_offer, module_file = import_installed(
            Path(args.install_root)
        )
    except Exception as exc:  # noqa: BLE001 - report the exact import refusal
        return emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 3)

    identity = module_identity(clipper, update, module_file, args.expected_public_key)
    if (
        not identity["compact_switched"]
        or not identity["compact_available"]
        or not identity["pinned_key_present"]
    ):
        return emit(
            {
                "ok": False,
                "error": "the installed build does not enable compact updates with the pinned key",
                "module_identity": identity,
            },
            3,
        )
    if str(identity["product_version"]) != args.base_version:
        return emit(
            {
                "ok": False,
                "error": "the installed product version is not the expected base",
                "module_identity": identity,
            },
            3,
        )

    try:
        if args.mode == "stage":
            result = stage(update, compact_offer, args, identity)
        else:
            result = consent(compact_offer, args, identity)
    except Exception as exc:  # noqa: BLE001 - report the exact product failure
        result = {
            "ok": False,
            "mode": args.mode,
            "module_identity": identity,
            "error": f"{type(exc).__name__}: {exc}",
        }
    return emit(result, 0 if result.get("ok") else 2)


if __name__ == "__main__":
    raise SystemExit(main())
