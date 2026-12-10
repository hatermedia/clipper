"""Bounded stock-_ssl probe for per-process CA trust.

Run with SSL_CERT_FILE pointing at the runner-local CA PEM. Hits the running
loopback fixture with hostname verification and no TLS bypass. Prints one JSON
line; exit 0 only on a valid 200 response.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.request

url = sys.argv[1] if len(sys.argv) > 1 else "https://api.github.com/repos/hatermedia/clipper/releases/tags/v0.9.11"
result = {"cafile": os.environ.get("SSL_CERT_FILE", ""), "url": url}
try:
    context = ssl.create_default_context()
    with urllib.request.urlopen(url, timeout=10, context=context) as response:
        body = response.read(256)
    result.update({"ok": True, "status": int(response.status), "bytes": len(body)})
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0)
except Exception as exc:  # noqa: BLE001 - report the exact stock-ssl failure
    result.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(1)
