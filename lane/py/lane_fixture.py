"""Private-fixture plan / eligibility probe for the 0.9.11 compact lane.

This runs the exact published 0.9.10 updater code vendored under
``lane/py/clipper`` (see VENDORED-SOURCE.txt). It never contacts the network:
the three private-fixture metadata fetches and the release-by-tag lookup are
replaced *in this process only* with bytes from the pinned draft assets. No
product file, binary, or pin is modified.

Modes
-----
plan        build the real ReleaseInfo and call update.plan_compact_update
ineligible  build a release with no compact trio and prove compact_offer.build_offer
            returns None (the desktop's fallback decision)
damaged     same as plan; the caller has already damaged the installed base, so
            the expected result is eligible=false with a base_* reason

Output is one JSON object on stdout. Exit 0 only when the requested semantic
held; any unexpected shape exits 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import clipper.update as update  # noqa: E402
import clipper.compact_offer as compact_offer  # noqa: E402


def load_pins(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def release_payload(pins: dict, with_compact: bool) -> dict:
    repo = str(pins["repository"])
    candidate = pins["candidate"]
    tag = str(candidate["tag"])
    base = f"https://github.com/{repo}/releases/download/{tag}/"

    def url(name: str) -> str:
        return base + name

    data = {
        "version": str(candidate["version"]),
        "tag": tag,
        "name": f"Clipper {candidate['version']}",
        "notes": "private prepublication fixture",
        "page_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "published_at": "2026-12-10T00:00:00Z",
        "installer_name": str(candidate["installer"]["name"]),
        "installer_url": url(str(candidate["installer"]["name"])),
        "installer_size": int(candidate["installer"]["bytes"]),
        "checksums_name": str(candidate["checksums"]["name"]),
        "checksums_url": url(str(candidate["checksums"]["name"])),
        "signature_name": str(candidate["signature"]["name"]),
        "signature_url": url(str(candidate["signature"]["name"])),
    }
    if with_compact:
        data.update(
            {
                "payload_name": str(candidate["payload"]["name"]),
                "payload_url": url(str(candidate["payload"]["name"])),
                "payload_size": int(candidate["payload"]["bytes"]),
                "payload_envelope_name": str(candidate["envelope"]["name"]),
                "payload_envelope_url": url(str(candidate["envelope"]["name"])),
                "payload_base_version": str(pins["baseline"]["version"]),
                "payload_base_manifest_name": str(candidate["base_manifest"]["name"]),
                "payload_base_manifest_url": url(str(candidate["base_manifest"]["name"])),
            }
        )
    return data


def install_fixture_network(release: "update.ReleaseInfo", asset_dir: Path) -> None:
    """Replace only the network reads used by plan_compact_update."""

    required = ["fetch_release_by_tag", "_fetch_bytes", "_fetch_text"]
    missing = [name for name in required if not hasattr(update, name)]
    if missing:
        raise RuntimeError(f"vendored update module is missing: {missing}")

    def fetch_bytes(url: str, timeout: float = 30.0, limit: int = 4 * 1024 * 1024) -> bytes:
        name = str(url).rsplit("/", 1)[-1]
        path = asset_dir / name
        if not path.is_file():
            raise update.UpdateError(f"fixture asset missing: {name}")
        data = path.read_bytes()
        if len(data) > limit:
            raise update.UpdateError(f"fixture asset exceeds limit: {name}")
        return data

    def fetch_text(url: str, timeout: float = 30.0) -> str:
        return fetch_bytes(url, timeout).decode("utf-8")

    update.fetch_release_by_tag = lambda tag, timeout=10.0: release  # type: ignore[assignment]
    update._fetch_bytes = fetch_bytes  # type: ignore[assignment]
    update._fetch_text = fetch_text  # type: ignore[assignment]


def assert_policy(pins: dict) -> None:
    if not bool(getattr(update, "COMPACT_UPDATES", False)):
        raise RuntimeError("vendored 0.9.10 build does not enable compact updates")
    pinned = str(pins["pinned_public_key"]).lower()
    keys = tuple(str(k).lower() for k in update.UPDATE_PUBLIC_KEYS)
    if pinned not in keys:
        raise RuntimeError(
            "vendored 0.9.10 build does not pin the expected production key"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True)
    parser.add_argument("--asset-dir", required=True)
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--mode", choices=("plan", "ineligible", "damaged"), required=True)
    args = parser.parse_args(argv)

    pins = load_pins(Path(args.pins))
    asset_dir = Path(args.asset_dir)
    install_root = Path(args.install_root)
    assert_policy(pins)

    with_compact = args.mode != "ineligible"
    release = update.ReleaseInfo.from_dict(release_payload(pins, with_compact))
    install_fixture_network(release, asset_dir)

    result: dict = {
        "mode": args.mode,
        "vendored_version": getattr(update, "__version__", None),
        "compact_switch": bool(getattr(update, "COMPACT_UPDATES", False)),
        "pinned_key": str(pins["pinned_public_key"]).lower(),
        "pinned_key_present": str(pins["pinned_public_key"]).lower()
        in tuple(str(k).lower() for k in update.UPDATE_PUBLIC_KEYS),
        "has_compact_payload": bool(release.has_compact_payload),
    }

    if args.mode == "ineligible":
        offer = compact_offer.build_offer(release)
        plan = update.plan_compact_update(release, install_root=install_root)
        result["offer_is_none"] = offer is None
        result["plan"] = plan.report()
        result["ok"] = offer is None and plan.eligible is False
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 2

    plan = update.plan_compact_update(release, install_root=install_root)
    result["plan"] = plan.report()
    if args.mode == "plan":
        result["ok"] = bool(plan.eligible)
    else:
        result["ok"] = (plan.eligible is False) and str(plan.reason).startswith("base_")
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
