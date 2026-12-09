"""Same-version loopback probe for the 0.9.11 preflight.

Serves a synthetic public-style latest/tag response for the already-installed
0.9.10 with NO assets. The packaged app's discovery must hit it, authenticate
the runner-only TLS cert, and make no upgrade/download request. Strict host and
path checks; every response and body byte is logged.
"""

from __future__ import annotations

import argparse
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = "hatermedia/clipper"
VERSION = "0.9.10"
API_HOST = "api.github.com"
ASSET_HOST = "github.com"

RELEASE = {
    "tag_name": f"v{VERSION}",
    "name": f"Clipper v{VERSION}",
    "body": "Preflight same-version probe; no assets, no upgrade.",
    "draft": False,
    "prerelease": False,
    "published_at": "2026-12-10T00:00:00Z",
    "html_url": f"https://{ASSET_HOST}/{REPO}/releases/tag/v{VERSION}",
    "assets": [],
}


class Handler(BaseHTTPRequestHandler):
    server_version = "ClipperPreflight/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        return

    def _record(self, status: int, sent: int, asset: str = "") -> None:
        entry = {
            "time": time.time(),
            "host": self.headers.get("Host", ""),
            "method": self.command,
            "path": self.path,
            "status": int(status),
            "bytes_sent": int(sent),
            "asset": asset,
        }
        with self.server.access_lock:
            with self.server.access_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, sort_keys=True) + "\n")

    def _send(self, status: int, body: bytes, content_type: str, asset: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
            self._record(status, len(body), asset)
        except BrokenPipeError:
            self._record(status, 0, asset)

    def do_GET(self) -> None:  # noqa: N802
        host = (self.headers.get("Host", "").split(":", 1)[0] or "").lower()
        path = self.path
        if "?" in path or "#" in path:
            self._send(400, b"query strings are not allowed", "text/plain")
            return
        if host == API_HOST and path in (
            f"/repos/{REPO}/releases/latest",
            f"/repos/{REPO}/releases/tags/v{VERSION}",
        ):
            body = json.dumps(RELEASE, sort_keys=True).encode("utf-8")
            self._send(200, body, "application/json")
            return
        # No assets exist. Any asset-shaped request is a failure and is logged.
        self._send(404, b"not found", "text/plain")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--access-log", required=True)
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--port", type=int, default=443)
    args = parser.parse_args(argv)

    access = Path(args.access_log)
    access.parent.mkdir(parents=True, exist_ok=True)
    access.write_text("", encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.access_path = access
    server.access_lock = threading.Lock()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=args.cert, keyfile=args.key)
    server.socket = context.wrap_socket(server.socket, server_side=True)

    ready = Path(args.ready_file)
    ready.parent.mkdir(parents=True, exist_ok=True)
    ready.write_text(json.dumps({"pid": __import__("os").getpid(), "port": args.port}, sort_keys=True), encoding="utf-8")
    print(f"preflight loopback ready on 127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
