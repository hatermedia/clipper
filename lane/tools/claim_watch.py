"""Capture the automatic-Setup claim exactly as the helper writes it.

The helper writes ``setup-claim.txt`` as UTF-16LE without a BOM, containing the
``/CLIPPERCLAIM`` value, then Setup asserts and removes it after a verified
install. This watcher copies the first observed bytes so the lane can prove the
encoding and the 32-hex id instead of inferring them from the product code.

Read-only: it never creates, edits or removes the claim.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transaction-root", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--stop-file", default="")
    args = parser.parse_args(argv)

    claim = Path(args.transaction_root) / "setup-claim.txt"
    stop = Path(args.stop_file) if args.stop_file else None
    observed = None
    seen = False
    disappeared = False
    deadline = time.time() + max(1, args.timeout)

    while time.time() < deadline:
        if stop is not None and stop.exists():
            break
        if claim.is_file():
            try:
                raw = claim.read_bytes()
            except OSError:
                raw = b""
            seen = True
            if observed is None:
                text = raw.decode("utf-16-le", errors="replace")
                lines = text.splitlines()
                observed = {
                    "bytes": len(raw),
                    "bom": raw.startswith(b"\xff\xfe"),
                    "scheme": lines[0] if lines else "",
                    "claim_id": lines[1].strip() if len(lines) > 1 else "",
                    "target_version": lines[3].strip() if len(lines) > 3 else "",
                    "installer_sha256": lines[4].strip() if len(lines) > 4 else "",
                    "envelope_sha256": lines[5].strip() if len(lines) > 5 else "",
                    "lines": lines,
                    "text_prefix": text[:200],
                    "sha256": __import__("hashlib").sha256(raw).hexdigest(),
                    "time": time.time(),
                }
        elif seen:
            disappeared = True
            break
        time.sleep(0.05)

    result = {
        "ok": observed is not None,
        "seen": seen,
        "disappeared": disappeared,
        "claim": observed,
        "note": "read-only observation; the helper/Setup own creation and removal",
    }
    Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0 if observed is not None else 2


if __name__ == "__main__":
    raise SystemExit(main())
