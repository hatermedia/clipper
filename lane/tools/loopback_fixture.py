"""Runner-only loopback HTTPS fixture for the 0.9.11 prepublication lane.

It serves a synthetic GitHub API and the exact pinned private assets over
127.0.0.1:443. The disposable runner maps api.github.com and github.com to
127.0.0.1 in its own hosts file and trusts a runner-generated certificate.

Strictness:
  * only the two expected host names;
  * only the latest/tag/release-download paths for this repo and tag;
  * no redirects, no query strings, no public routing;
  * every request is logged with actual body bytes.

This is a transport fixture only. It never verifies or replaces the product's
Ed25519 signature check; the product verifies the exact signed checksums with
its production-pinned key.
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = "hatermedia/clipper"
API_HOST = "api.github.com"
ASSET_HOST = "github.com"


def load_pins(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def build_release(pins: dict, assets_dir: Path) -> dict:
    candidate = pins["candidate"]
    tag = str(candidate["tag"])
    version = str(candidate["version"])
    names = [
        str(candidate["payload"]["name"]),
        str(candidate["envelope"]["name"]),
        str(candidate["base_manifest"]["name"]),
        str(candidate["checksums"]["name"]),
        str(candidate["signature"]["name"]),
        str(candidate["installer"]["name"]),
        str(candidate["manifest"]["name"]),
    ]
    assets = []
    for name in names:
        path = assets_dir / name
        if not path.is_file():
            raise SystemExit(f"fixture asset missing: {name}")
        assets.append(
            {
                "name": name,
                "size": path.stat().st_size,
                "content_type": "application/octet-stream",
                "state": "uploaded",
                "browser_download_url": (
                    f"https://{ASSET_HOST}/{REPO}/releases/download/{tag}/{name}"
                ),
            }
        )
    return {
        "tag_name": tag,
        "name": f"Clipper v{version}",
        "body": "Private prepublication loopback fixture built from pinned assets only.",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-12-10T00:00:00Z",
        "html_url": f"https://{ASSET_HOST}/{REPO}/releases/tag/{tag}",
        "assets": assets,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ClipperLoopback/1"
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

    def _send_bytes(self, status: int, body: bytes, content_type: str, asset: str = "") -> None:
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
            self._send_bytes(400, b"query strings are not allowed", "text/plain")
            return

        if host == API_HOST and path in (
            f"/repos/{REPO}/releases/latest",
            f"/repos/{REPO}/releases/tags/v{self.server.version}",
        ):
            body = json.dumps(self.server.release, sort_keys=True).encode("utf-8")
            self._send_bytes(200, body, "application/json")
            return

        prefix = f"/{REPO}/releases/download/v{self.server.version}/"
        if host == ASSET_HOST and path.startswith(prefix):
            name = path[len(prefix):]
            if name in self.server.asset_names:
                data = (self.server.assets_dir / name).read_bytes()
                self._send_bytes(200, data, "application/octet-stream", name)
                return

        self._send_bytes(404, b"not found", "text/plain")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True)
    parser.add_argument("--assets-dir", required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--access-log", required=True)
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--port", type=int, default=443)
    args = parser.parse_args(argv)

    pins = load_pins(Path(args.pins))
    assets_dir = Path(args.assets_dir)
    release = build_release(pins, assets_dir)
    version = str(pins["candidate"]["version"])

    access_path = Path(args.access_log)
    access_path.parent.mkdir(parents=True, exist_ok=True)
    access_path.write_text("", encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.release = release
    server.assets_dir = assets_dir
    server.asset_names = {str(a["name"]) for a in release["assets"]}
    server.version = version
    server.access_path = access_path
    server.access_lock = threading.Lock()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=args.cert, keyfile=args.key)
    server.socket = context.wrap_socket(server.socket, server_side=True)

    ready = Path(args.ready_file)
    ready.parent.mkdir(parents=True, exist_ok=True)
    ready.write_text(
        json.dumps({"pid": __import__("os").getpid(), "port": args.port}, sort_keys=True),
        encoding="utf-8",
    )
    print(f"loopback ready on 127.0.0.1:{args.port}", flush=True)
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
