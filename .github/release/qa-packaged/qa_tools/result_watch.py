"""Capture the helper's durable full-installer result before the app clears it.

The detached helper writes ``%LOCALAPPDATA%\\Clipper\\update-result.json`` after
Setup exits. The relaunched app may consume and remove that file during its own
startup, so the harness cannot rely on reading it later. This watcher copies the
first matching result and never edits or removes the product file.

Read-only. Exit 0 only when an ``installed`` result for the exact version/tag key
was copied.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--path", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--stop-file", default="")
    args = parser.parse_args(argv)

    source = Path(args.path)
    stop = Path(args.stop_file) if args.stop_file else None
    deadline = time.time() + max(1, args.timeout)
    key = f"{args.version}:{args.tag}"
    captured = None

    while time.time() < deadline:
        if stop is not None and stop.exists():
            break
        try:
            raw = source.read_bytes()
        except OSError:
            raw = b""
        if raw:
            if raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                isinstance(payload, dict)
                and str(payload.get("outcome") or "") == "installed"
                and str(payload.get("key") or "") == key
            ):
                captured = payload
                Path(args.out).write_text(
                    json.dumps(payload, indent=2, sort_keys=True),
                    encoding="utf-8",
                )
                break
        time.sleep(0.05)

    result = {
        "ok": captured is not None,
        "key": key,
        "captured": captured,
        "note": "read-only copy; the app/helper own the product result file",
    }
    print(json.dumps(result, sort_keys=True))
    return 0 if captured is not None else 2


if __name__ == "__main__":
    raise SystemExit(main())
