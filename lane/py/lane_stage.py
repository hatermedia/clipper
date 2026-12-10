"""Real stager driver for the 0.9.11 compact lane.

Uses the exact published 0.9.10 ``update.stage_compact_update`` path (vendored
under ``lane/py/clipper``) with private-fixture metadata. It writes the exact
signed chain the installed launcher verifies. The install directory is only
read.

Modes
-----
stage         stage the real payload and write the signed chain
corrupt-stage copy the payload, flip one byte, expect the real stager to refuse
tamper-stage  stage the real payload, then damage one staged file so the real
              launcher must refuse the tree
"""

from __future__ import annotations

import argparse
import lzma
import zipfile
import zlib
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import clipper.update as update  # noqa: E402
from clipper.update_manifest import ManifestError  # noqa: E402

from lane_fixture import (  # noqa: E402
    assert_policy,
    install_fixture_network,
    load_pins,
    release_payload,
)


def signed_chain_names(pins: dict) -> tuple[str, str, str, str]:
    candidate = pins["candidate"]
    version = str(candidate["version"])
    return (
        str(candidate["base_manifest"]["name"]),
        str(candidate["envelope"]["name"]),
        f"SHA256SUMS-{version}.txt",
        f"SHA256SUMS-{version}.txt.sig",
    )


def clean_partial_staging(txn: Path) -> None:
    for child in sorted(txn.glob("staged-*")):
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)


def write_signed_chain(txn: Path, plan) -> dict:
    txn.mkdir(parents=True, exist_ok=True)
    base_name = plan.base_manifest_name
    envelope_name = plan.envelope_name
    version = str(plan.release.version if plan.release else "")
    checksums_name = f"SHA256SUMS-{version}.txt"
    signature_name = checksums_name + ".sig"

    if not plan.signed_manifest_bytes or not plan.signed_envelope_bytes:
        raise RuntimeError("eligible plan did not carry the signed fixture bytes")
    if not plan.signed_checksums_bytes or not plan.signed_signature_bytes:
        raise RuntimeError("eligible plan did not carry the signed checksums")

    (txn / base_name).write_bytes(plan.signed_manifest_bytes)
    (txn / envelope_name).write_bytes(plan.signed_envelope_bytes)
    (txn / checksums_name).write_bytes(plan.signed_checksums_bytes)
    (txn / signature_name).write_bytes(plan.signed_signature_bytes)

    keep = {base_name, envelope_name, checksums_name, signature_name}
    for pattern in (
        "ClipperManifest-*.json",
        "ClipperPayload-*.json",
        "SHA256SUMS-*.txt",
        "SHA256SUMS-*.txt.sig",
    ):
        for candidate in txn.glob(pattern):
            if candidate.name not in keep and candidate.is_file():
                candidate.unlink(missing_ok=True)
    return {
        "base_manifest": base_name,
        "envelope": envelope_name,
        "checksums": checksums_name,
        "signature": signature_name,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True)
    parser.add_argument("--asset-dir", required=True)
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--transaction-root", required=True)
    parser.add_argument("--mode", choices=("stage", "corrupt-stage", "tamper-stage"), required=True)
    args = parser.parse_args(argv)

    pins = load_pins(Path(args.pins))
    asset_dir = Path(args.asset_dir)
    install_root = Path(args.install_root)
    txn = Path(args.transaction_root)
    assert_policy(pins)

    release = update.ReleaseInfo.from_dict(release_payload(pins, True))
    install_fixture_network(release, asset_dir)
    plan = update.plan_compact_update(release, install_root=install_root)
    if not plan.eligible:
        print(json.dumps({"ok": False, "stage": "plan", "reason": plan.reason}, indent=2))
        return 2

    payload = asset_dir / str(pins["candidate"]["payload"]["name"])
    if not payload.is_file():
        print(json.dumps({"ok": False, "stage": "payload", "error": "missing payload"}, indent=2))
        return 2

    txn.mkdir(parents=True, exist_ok=True)
    clean_partial_staging(txn)

    if args.mode == "corrupt-stage":
        corrupt = txn / "corrupt-payload.zip"
        data = bytearray(payload.read_bytes())
        if not data:
            print(json.dumps({"ok": False, "stage": "corrupt", "error": "empty payload"}, indent=2))
            return 2
        middle = len(data) // 2
        data[middle] ^= 0xFF
        corrupt.write_bytes(bytes(data))
        try:
            update.stage_compact_update(plan, corrupt, txn)
        except (ManifestError, update.UpdateError, OSError, zipfile.BadZipFile, lzma.LZMAError, zlib.error, EOFError, ValueError) as exc:
            clean_partial_staging(txn)
            corrupt.unlink(missing_ok=True)
            print(json.dumps({"ok": True, "refused": True, "error": str(exc)}, indent=2))
            return 0
        clean_partial_staging(txn)
        corrupt.unlink(missing_ok=True)
        print(json.dumps({"ok": False, "refused": False, "error": "corrupt payload was staged"}, indent=2))
        return 2

    result = update.stage_compact_update(plan, payload, txn)
    built = Path(result.staging_root)
    staging = txn / "staged"
    if built != staging:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        built.replace(staging)

    chain = write_signed_chain(txn, plan)

    if args.mode == "tamper-stage":
        marker = staging / "BUILD_INFO.txt"
        if not marker.is_file():
            print(json.dumps({"ok": False, "stage": "tamper", "error": "staged BUILD_INFO.txt missing"}, indent=2))
            return 2
        with marker.open("ab") as handle:
            handle.write(b"\n# lane tamper\n")

    metadata = sum(
        (txn / name).stat().st_size
        for name in (chain["envelope"], chain["base_manifest"], chain["checksums"], chain["signature"])
    )
    print(
        json.dumps(
            {
                "ok": True,
                "mode": args.mode,
                "complete": bool(result.complete),
                "verified_files": int(result.verified_files),
                "staging_root": str(staging),
                "version": str(plan.release.version if plan.release else ""),
                "base_version": str(plan.release.payload_base_version if plan.release else ""),
                "payload_bytes": int(payload.stat().st_size),
                "metadata_bytes": int(metadata),
                "chain": chain,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

