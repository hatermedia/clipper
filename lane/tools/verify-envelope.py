"""Static signed-envelope verification for the 0.9.11 compact fixture.

No network, no install root, no execution of product binaries. Uses the exact
published 0.9.13 manifest code vendored at ``lane/tools/vendor/clipper``.

Usage:
  python verify-envelope.py --envelope <json> --base-manifest <json>
      --target-sums <txt> --base-version 0.9.10 --target-version 0.9.11
Exit 0 only when the envelope, base manifest and signed sums agree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "vendor"))

from clipper.update_manifest import (  # noqa: E402
    ManifestError,
    load_manifest_bytes,
    manifest_digest,
)


def sums_map(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        parts = text.split(None, 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            raise ValueError(f"malformed checksums line: {text}")
        result[parts[1].strip().lstrip("*").lower()] = parts[0].lower()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--envelope", required=True)
    parser.add_argument("--base-manifest", required=True)
    parser.add_argument("--target-sums", required=True)
    parser.add_argument("--base-version", required=True)
    parser.add_argument("--target-version", required=True)
    args = parser.parse_args(argv)

    envelope_path = Path(args.envelope)
    base_path = Path(args.base_manifest)
    sums = sums_map(Path(args.target_sums))
    problems: list[str] = []

    envelope_bytes = envelope_path.read_bytes()
    base_bytes = base_path.read_bytes()
    try:
        envelope = json.loads(envelope_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "problems": [f"envelope malformed: {exc}"]}))
        return 2
    try:
        base_manifest = load_manifest_bytes(base_bytes)
    except ManifestError as exc:
        print(json.dumps({"ok": False, "problems": [f"base manifest malformed: {exc}"]}))
        return 2

    if str(envelope.get("target_version")) != args.target_version:
        problems.append("envelope target_version mismatch")
    if str(envelope.get("base_version")) != args.base_version:
        problems.append("envelope base_version mismatch")
    if str(base_manifest.get("version")) != args.base_version:
        problems.append("base manifest version mismatch")

    embedded = envelope.get("target_manifest")
    if not isinstance(embedded, dict):
        problems.append("envelope has no target_manifest")
    else:
        if str(embedded.get("version")) != args.target_version:
            problems.append("embedded target manifest version mismatch")
        if manifest_digest(embedded) != envelope.get("target_manifest_sha256"):
            problems.append("embedded target manifest digest mismatch")

    base_digest = hashlib.sha256(base_bytes).hexdigest()
    envelope_digest = hashlib.sha256(envelope_bytes).hexdigest()
    if envelope.get("base_manifest_sha256") != base_digest:
        problems.append("envelope base_manifest_sha256 does not match the base bytes")

    if sums.get(envelope_path.name.lower()) != envelope_digest:
        problems.append("target sums do not list the envelope digest")
    if sums.get(base_path.name.lower()) != base_digest:
        problems.append("target sums do not list the base manifest digest")

    result = {
        "ok": not problems,
        "problems": problems,
        "envelope_name": envelope_path.name,
        "base_manifest_name": base_path.name,
        "target_version": envelope.get("target_version"),
        "base_version": envelope.get("base_version"),
        "envelope_sha256": envelope_digest,
        "base_manifest_sha256": base_digest,
        "target_manifest_sha256": envelope.get("target_manifest_sha256"),
        "target_manifest_files": len(embedded.get("files", [])) if isinstance(embedded, dict) else 0,
        "target_manifest_bytes": int(embedded.get("total_bytes", 0)) if isinstance(embedded, dict) else 0,
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
