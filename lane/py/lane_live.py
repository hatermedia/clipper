"""Source-integration driver using the exact installed 0.9.10 payload modules.

The installed desktop binary has no headless download/apply entry point, so the
network/plan/download/stage path is exercised with the exact production payload
source files under ``<install>\\_internal\\clipper``. Nothing is patched: real
``urllib`` requests go to the runner-only loopback fixture, real checksum and
Ed25519 verification use the production-pinned key shipped in that payload, and
the unmodified packaged ``ClipperLauncher.exe`` performs the actual apply.

Modes:
  check          check_for_update() only
  offer          check_for_update() + compact_offer.build_offer()
  download-stage check + offer + download_offer + stage_for_runner()
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load_pins(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True)
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--transaction-root", required=True)
    parser.add_argument("--mode", choices=("check", "offer", "download-stage"), required=True)
    args = parser.parse_args(argv)

    install_root = Path(args.install_root)
    internal = install_root / "_internal"
    if not internal.is_dir():
        print(json.dumps({"ok": False, "error": f"missing payload: {internal}"}, indent=2))
        return 2

    sys.path.insert(0, str(internal))
    import clipper.update as update  # noqa: E402
    import clipper.compact_offer as compact_offer  # noqa: E402

    module_file = Path(update.__file__).resolve()
    inside = False
    try:
        module_file.relative_to(internal.resolve())
        inside = True
    except ValueError:
        inside = False
    pins = load_pins(Path(args.pins))
    pinned_key = str(pins["pinned_public_key"]).lower()
    keys = tuple(str(k).lower() for k in update.UPDATE_PUBLIC_KEYS)

    result: dict = {
        "ok": True,
        "mode": args.mode,
        "python_version": sys.version.split()[0],
        "module_file": str(module_file),
        "module_inside_installed_payload": inside,
        "product_version": getattr(update, "__version__", None),
        "compact_switch": bool(getattr(update, "COMPACT_UPDATES", False)),
        "pinned_key": pinned_key,
        "pinned_key_present": pinned_key in keys,
        "update_public_keys": list(update.UPDATE_PUBLIC_KEYS),
    }
    if not inside:
        result["ok"] = False
        result["error"] = "clipper.update was not imported from the installed payload"
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2
    if not result["compact_switch"] or not result["pinned_key_present"]:
        result["ok"] = False
        result["error"] = "installed payload does not enable compact updates with the pinned key"
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2

    try:
        release = update.check_for_update()
        result["release"] = release.to_dict()
        result["has_compact_payload"] = bool(release.has_compact_payload)
        result["has_installer"] = bool(release.has_installer)
        result["compact_updates_available"] = bool(update.compact_updates_available())

        if args.mode in ("offer", "download-stage"):
            offer = compact_offer.build_offer(release, install_root=install_root)
            if offer is None:
                result["offer"] = None
                result["blockers"] = compact_offer.describe_blockers(release)
                result["ok"] = False
                result["error"] = "no compact offer"
                print(json.dumps(result, indent=2, sort_keys=True))
                return 2
            result["offer"] = {
                "version": offer.version,
                "base_version": offer.base_version,
                "download_bytes": offer.download_bytes,
                "eligible": offer.eligible,
                "reason": offer.reason,
                "label": offer.label(),
            }
            if not offer.eligible:
                result["ok"] = False
                result["error"] = f"compact offer is not eligible: {offer.reason}"
                print(json.dumps(result, indent=2, sort_keys=True))
                return 2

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
