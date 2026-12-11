"""Runner-only loopback HTTPS fixture for the 0.9.12 bridge / 0.9.13 compact lane.

It serves exactly one synthetic GitHub release for one stage over 127.0.0.1:443.
The disposable runner maps api.github.com and github.com to 127.0.0.1 in its own
hosts file and trusts a runner-generated certificate (CurrentUser Root, or a
per-process SSL_CERT_FILE). The product still performs its normal certificate
verification; nothing here disables TLS or replaces the Ed25519 signature check.

Strictness:
  * only the two expected host names;
  * only the latest/tag/download paths for this repo and stage tag;
  * no query strings, no redirects, no public routing;
  * every request is logged with the actual body bytes, so the lane can assert
    one installer GET, zero payload GETs (bridge), one payload GET (compact).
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


def stage_assets(pins: dict, stage: str) -> tuple[str, str, list[str]]:
    node = pins["stage_a"] if stage == "a" else pins["stage_b"]
    version = str(node["version"])
    tag = f"v{version}"
    names = [
        str(node["installer"]["name"]),
        str(node["manifest"]["name"]),
        str(node["checksums"]["name"]),
        str(node["signature"]["name"]),
    ]
    if stage == "b":
        names = [
            str(node["installer"]["name"]),
            str(node["manifest"]["name"]),
            str(node["base_manifest"]["name"]),
            str(node["payload"]["name"]),
            str(node["envelope"]["name"]),
            str(node["checksums"]["name"]),
            str(node["signature"]["name"]),
        ]
    return version, tag, names


def build_release(pins: dict, stage: str, assets_dir: Path) -> dict:
    version, tag, names = stage_assets(pins, stage)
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
        "body": "Runner-only loopback fixture built from the exact verified bytes.",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-12-11T00:00:00Z",
        "html_url": f"https://{ASSET_HOST}/{REPO}/releases/tag/{tag}",
        "assets": assets,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ClipperLoopback/2"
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
            f"/repos/{REPO}/releases/tags/{self.server.tag}",
        ):
            body = json.dumps(self.server.release, sort_keys=True).encode("utf-8")
            self._send_bytes(200, body, "application/json")
            return

        prefix = f"/{REPO}/releases/download/{self.server.tag}/"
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
    parser.add_argument("--stage", required=True, choices=("a", "b"))
    parser.add_argument("--assets-dir", required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--access-log", required=True)
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--port", type=int, default=443)
    args = parser.parse_args(argv)

    pins = json.loads(Path(args.pins).read_text(encoding="utf-8"))
    assets_dir = Path(args.assets_dir)
    release = build_release(pins, args.stage, assets_dir)
    version, tag, _names = stage_assets(pins, args.stage)

    access_path = Path(args.access_log)
    access_path.parent.mkdir(parents=True, exist_ok=True)
    access_path.write_text("", encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.release = release
    server.assets_dir = assets_dir
    server.asset_names = {str(a["name"]) for a in release["assets"]}
    server.version = version
    server.tag = tag
    server.access_path = access_path
    server.access_lock = threading.Lock()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=args.cert, keyfile=args.key)
    server.socket = context.wrap_socket(server.socket, server_side=True)

    ready = Path(args.ready_file)
    ready.parent.mkdir(parents=True, exist_ok=True)
    ready.write_text(
        json.dumps({"pid": __import__("os").getpid(), "port": args.port, "tag": tag}, sort_keys=True),
        encoding="utf-8",
    )
    print(f"loopback ready on 127.0.0.1:{args.port} tag={tag}", flush=True)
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
