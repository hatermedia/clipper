"""Verify the detached Ed25519 signature over a release SHA256SUMS file.

Uses the exact published 0.9.10 pure-stdlib verifier vendored at
``lane/tools/vendor/clipper/signing.py``. The expected production key is passed in by
the caller (pins.json) so the lane never trusts a key read from mutable state.

Usage:
  python verify-signature.py <checksums> <signature> <pinned_public_key_hex>
Exit 0 only when the signature is valid for the exact pinned key.
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "vendor"))

from clipper.signing import parse_signature, verify  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 3:
        print("usage: verify-signature.py <checksums> <signature> <key_hex>", file=sys.stderr)
        return 2
    checksums, signature_path, key_hex = argv
    data = Path(checksums).read_bytes()
    raw = Path(signature_path).read_bytes()
    if len(raw) == 64:
        signature = raw
    else:
        signature = parse_signature(raw)
    key = bytes.fromhex(str(key_hex).strip())
    if len(key) != 32:
        print(f"signature_ok=False reason=bad-key-length key_bytes={len(key)}")
        return 1
    ok = verify(key, data, signature)
    print(
        f"signature_ok={str(ok).lower()} key={key.hex()} "
        f"checksums_bytes={len(data)} signature_bytes={len(raw)}"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
