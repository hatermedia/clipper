"""Read-only authentication of a published compact base release.

The packaged QA harness calls this before it may claim anything about compact
mode. It never downloads, executes, stages, signs, or publishes; it only proves
that the supplied base assets are the exact public bytes:

* ``ClipperManifest-<base>.json`` describes the extracted base payload exactly;
* the base manifest digest, base portable digest, and base installer digest are
  the ones listed in the signed ``SHA256SUMS-<base>.txt``;
* that checksum file carries a valid Ed25519 signature by the pinned release key.

Anything less exits non-zero and writes ``ok: false``. A passing report is
authentication only. It is NOT the compact runtime proof, which the harness
reports separately and does not yet claim.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "packaging"))

from prepare_compact_release import (  # noqa: E402
    CompactReleaseError,
    _checksum_map,
    _parse_checksum_lines,
    authenticate_base,
    load_manifest,
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def authenticate(args: argparse.Namespace) -> dict:
    manifest = load_manifest(args.base_manifest)
    version = str(manifest.get("version") or "")
    if version != args.base_version:
        raise CompactReleaseError(
            f"base manifest reports {version!r}, not {args.base_version!r}"
        )

    _manifest, authenticated = authenticate_base(
        args.base_manifest,
        args.base_payload,
        args.base_checksums,
        args.base_signature,
        list(args.public_key),
        allow_unsigned_base=False,
    )
    if not authenticated:
        raise CompactReleaseError("the base checksums are not signed by the release key")

    entries = _parse_checksum_lines(args.base_checksums.read_bytes(), args.base_checksums)
    sums = _checksum_map(entries)
    required = {
        args.base_manifest.name: args.base_manifest,
        args.base_portable.name: args.base_portable,
        args.base_installer.name: args.base_installer,
    }
    digests = {}
    for name, path in required.items():
        listed = sums.get(name.lower())
        if listed is None:
            raise CompactReleaseError(f"{args.base_checksums.name} does not list {name}")
        actual = _sha256(path)
        if actual != listed:
            raise CompactReleaseError(
                f"base digest mismatch for {name}: signed file says {listed}, asset is {actual}"
            )
        digests[name] = actual

    return {
        "ok": True,
        "base_version": version,
        "authenticated": True,
        "checksum_entries": len(entries),
        "manifest_sha256": digests[args.base_manifest.name],
        "portable_sha256": digests[args.base_portable.name],
        "installer_sha256": digests[args.base_installer.name],
        "checksums_sha256": _sha256(args.base_checksums),
        "signature_sha256": _sha256(args.base_signature),
        "payload_files": len(manifest.get("files") or []),
        "note": "authentication only; compact runtime proof is reported separately",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-version", required=True)
    parser.add_argument("--base-manifest", type=Path, required=True)
    parser.add_argument("--base-payload", type=Path, required=True)
    parser.add_argument("--base-checksums", type=Path, required=True)
    parser.add_argument("--base-signature", type=Path, required=True)
    parser.add_argument("--base-portable", type=Path, required=True)
    parser.add_argument("--base-installer", type=Path, required=True)
    parser.add_argument("--public-key", action="append", default=[])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        if not args.public_key:
            raise CompactReleaseError("at least one --public-key is required")
        report = authenticate(args)
        code = 0
    except (CompactReleaseError, OSError, ValueError) as exc:
        report = {"ok": False, "authenticated": False, "error": str(exc)}
        code = 1

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
