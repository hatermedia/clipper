"""Source-integration driver for the production compact lane.

The installed desktop has no headless download/apply entry point, and the
installed payload is CPython 3.13 while the hosted runner's default Python is
3.12; importing ``<install>\\_internal`` from 3.12 fails on the 3.13 extension
modules. This driver therefore runs the **byte-identical published 0.9.10
modules** vendored under ``lane/py/clipper`` with the hosted Python, proves the
installed payload's ``update.py`` has the same SHA-256, and uses real
``urllib`` requests to the runner-only loopback fixture with the
production-pinned key.

The unmodified packaged ``ClipperLauncher.exe`` performs the actual apply and
relaunch. This is explicitly source integration, not a packaged headless click.

Modes:
  check          check_for_update() only
  offer          check_for_update() + compact_offer.build_offer()
  download-stage check + offer + download_offer + stage_for_runner()
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_pins(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def canonical_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True)
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--transaction-root", required=True)
    parser.add_argument("--mode", choices=("check", "offer", "download-stage", "fallback-live"), required=True)
    args = parser.parse_args(argv)

    install_root = Path(args.install_root)
    internal = install_root / "_internal"
    sys.path.insert(0, str(HERE))
    import clipper.update as update  # noqa: E402
    import clipper.compact_offer as compact_offer  # noqa: E402

    module_file = Path(update.__file__).resolve()
    vendored = False
    try:
        module_file.relative_to((HERE / "clipper").resolve())
        vendored = True
    except ValueError:
        vendored = False

    installed_update = internal / "clipper" / "update.py"
    vendored_update = HERE / "clipper" / "update.py"
    installed_sha = canonical_sha256(installed_update) if installed_update.is_file() else ""
    vendored_sha = canonical_sha256(vendored_update)
    identity_ok = bool(installed_sha) and installed_sha == vendored_sha

    pins = load_pins(Path(args.pins))
    pinned_key = str(pins["pinned_public_key"]).lower()
    keys = tuple(str(k).lower() for k in update.UPDATE_PUBLIC_KEYS)

    result: dict = {
        "ok": True,
        "mode": args.mode,
        "python_version": sys.version.split()[0],
        "module_file": str(module_file),
        "source_mode": "vendored_exact_0.9.10",
        "vendored_source": vendored,
        "product_version": getattr(update, "__version__", None),
        "installed_update_sha256": installed_sha,
        "vendored_update_sha256": vendored_sha,
        "installed_module_identity": identity_ok,
        "compact_switch": bool(getattr(update, "COMPACT_UPDATES", False)),
        "pinned_key": pinned_key,
        "pinned_key_present": pinned_key in keys,
        "update_public_keys": list(update.UPDATE_PUBLIC_KEYS),
    }
    if not vendored:
        result["ok"] = False
        result["error"] = "did not import the vendored exact 0.9.10 package"
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2
    if not identity_ok:
        result["ok"] = False
        result["error"] = "installed payload update.py is missing or differs from the vendored exact bytes"
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2
    if not result["compact_switch"] or not result["pinned_key_present"]:
        result["ok"] = False
        result["error"] = "vendored build does not enable compact updates with the pinned key"
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2

    try:
        release = update.check_for_update()
        result["release"] = release.to_dict()
        result["has_compact_payload"] = bool(release.has_compact_payload)
        result["has_installer"] = bool(release.has_installer)
        result["compact_updates_available"] = bool(update.compact_updates_available())

        if args.mode in ("offer", "download-stage", "fallback-live"):
            offer = compact_offer.build_offer(release, install_root=install_root)
            if offer is None:
                result["offer"] = None
                result["blockers"] = compact_offer.describe_blockers(release)
                if args.mode != "fallback-live":
                    result["ok"] = False
                    result["error"] = "no compact offer"
                    print(json.dumps(result, indent=2, sort_keys=True))
                    return 2
            else:
                result["offer"] = {
                    "version": offer.version,
                    "base_version": offer.base_version,
                    "download_bytes": offer.download_bytes,
                    "eligible": offer.eligible,
                    "reason": offer.reason,
                    "label": offer.label(),
                }
                if args.mode != "fallback-live" and not offer.eligible:
                    result["ok"] = False
                    result["error"] = f"compact offer is not eligible: {offer.reason}"
                    print(json.dumps(result, indent=2, sort_keys=True))
                    return 2

        if args.mode == "fallback-live":
            result["compact_decision"] = {
                "offer_is_none": result.get("offer") is None,
                "eligible": bool(result.get("offer", {}).get("eligible")) if result.get("offer") else False,
                "reason": (result.get("offer", {}) or {}).get("reason", "no_offer"),
                "release_has_compact_trio": bool(release.has_compact_payload),
                "release_has_installer": bool(release.has_installer),
            }
            destination = update.cached_installer_path(release)
            installer = update.download_installer(release, destination=destination)
            result["installer_path"] = str(installer)
            result["installer_bytes"] = int(Path(installer).stat().st_size)
            result["installer_sha256"] = update.sha256_file(installer)
            pinned_installer = str(pins["candidate"]["installer"]["sha256"]).lower()
            pinned_bytes = int(pins["candidate"]["installer"]["bytes"])
            result["ok"] = (
                result["installer_bytes"] == pinned_bytes
                and result["installer_sha256"].lower() == pinned_installer
            )
            if not result["ok"]:
                result["error"] = "downloaded installer does not match the pinned signed bytes"

        if args.mode == "download-stage":
            archive, summary = compact_offer.download_offer(release, install_root=install_root)
            staged = compact_offer.stage_for_runner(
                release,
                archive,
                args.transaction_root,
                install_root=install_root,
            )
            result["archive"] = str(archive)
            result["archive_bytes"] = int(Path(archive).stat().st_size)
            result["plan_summary"] = summary
            result["staged"] = staged
            result["ok"] = bool(staged.get("complete")) and int(staged.get("verified_files") or 0) > 0
    except Exception as exc:  # noqa: BLE001 - report the exact production failure
        result["ok"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())

