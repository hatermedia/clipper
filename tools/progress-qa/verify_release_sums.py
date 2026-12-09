"""Verify a versioned, Ed25519-signed SHA256SUMS file with the pinned key.

Read-only: it imports the candidate source from --source, verifies the detached
signature exactly as the app does (clipper.update.verify_checksums_signature),
and confirms the expected installer digest is present. It writes nothing; run it
with PYTHONDONTWRITEBYTECODE=1 (the harness does) so importing creates no files.

Usage:
    python -B verify_release_sums.py --source <qa-scripts> \
        --sums SHA256SUMS-0.9.11.txt --signature SHA256SUMS-0.9.11.txt.sig \
        --asset ClipperSetup-0.9.11.exe --sha256 <hex> \
        --public-key <64 hex> [--label candidate]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--sums", required=True)
    parser.add_argument("--signature", required=True)
    parser.add_argument("--asset", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--public-key", required=True)
    parser.add_argument("--label", default="candidate")
    args = parser.parse_args(argv)

    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    source = Path(args.source).resolve()
    sys.path.insert(0, str(source / "src"))
    from clipper import update  # noqa: PLC0415 - after sys.path setup

    pin = args.public_key.strip().lower()
    check("pin_shape", len(pin) == 64 and all(c in "0123456789abcdef" for c in pin), pin)

    shipped = [str(key).strip().lower() for key in update.UPDATE_PUBLIC_KEYS]
    check(
        "pin_matches_shipped_anchor",
        pin in shipped,
        f"pin_in_UPDATE_PUBLIC_KEYS={pin in shipped}; shipped={len(shipped)}",
    )

    sums_path = Path(args.sums)
    signature_path = Path(args.signature)
    check("sums_exists", sums_path.is_file(), str(sums_path))
    check("signature_exists", signature_path.is_file(), str(signature_path))

    sums_bytes = b""
    signature_text = ""
    if sums_path.is_file():
        sums_bytes = sums_path.read_bytes()
    if signature_path.is_file():
        signature_text = signature_path.read_text(encoding="ascii", errors="strict")

    signature_ok = False
    if sums_bytes and signature_text:
        signature_ok = update.verify_checksums_signature(
            sums_bytes, signature_text, (pin,)
        )
    check("signature_valid", signature_ok, f"key={pin[:16]}...")

    entries: dict[str, str] = {}
    if sums_bytes:
        entries = update.parse_checksums(sums_bytes.decode("utf-8", errors="replace"))
    expected = args.sha256.strip().lower()
    actual = entries.get(args.asset.strip().lower(), "")
    check("asset_digest_present", actual == expected, f"{args.asset}={actual or '<missing>'}")

    report = {
        "label": args.label,
        "asset": args.asset,
        "sha256": expected,
        "sums": str(sums_path),
        "signature": str(signature_path),
        "public_key": pin,
        "sums_entries": len(entries),
        "checks": checks,
        "ok": all(item["ok"] for item in checks),
    }
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
