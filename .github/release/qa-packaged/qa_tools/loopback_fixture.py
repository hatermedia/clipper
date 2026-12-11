"""Runner-only loopback HTTPS release fixture for packaged compact QA.

It serves exactly one synthetic published release for one exact signed target
over 127.0.0.1:443. The disposable runner maps api.github.com and github.com to
127.0.0.1 in its own hosts file and trusts a runner-generated certificate only
per process (SSL_CERT_FILE / REQUESTS_CA_BUNDLE). The product keeps its normal
certificate verification and its unchanged Ed25519 signature check.

Strictness:
  * only the two expected host names;
  * only latest/tag metadata for one repository and one tag;
  * only the exact signed asset names for this target;
  * no query strings, no redirects, no public routing;
  * every request is logged with the asset name and body bytes, so the harness
    can assert one payload GET, zero installer GETs during compact apply, and
    exactly one installer GET during the automatic full fallback.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

API_HOST = "api.github.com"
ASSET_HOST = "github.com"


def asset_names(version: str, base_version: str) -> list[str]:
    return [
        f"ClipperSetup-{version}.exe",
        f"ClipperManifest-{version}.json",
        f"ClipperManifest-{base_version}.json",
        f"ClipperPayload-{version}.zip",
        f"ClipperPayload-{version}.json",
        f"SHA256SUMS-{version}.txt",
        f"SHA256SUMS-{version}.txt.sig",
    ]


def build_release(
    repository: str,
    tag: str,
    version: str,
    names: list[str],
    assets_dir: Path,
) -> dict:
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
                    f"https://{ASSET_HOST}/{repository}/releases/download/"
                    f"{tag}/{name}"
                ),
            }
        )
    return {
        "tag_name": tag,
        "name": f"Clipper {tag}",
        "body": "Runner-only loopback fixture built from the exact verified bytes.",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-01-01T00:00:00Z",
        "html_url": f"https://{ASSET_HOST}/{repository}/releases/tag/{tag}",
        "assets": assets,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ClipperLoopback/3"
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

    def _send_bytes(
        self, status: int, body: bytes, content_type: str, asset: str = ""
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            self._record(status, 0, asset)
            return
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
            f"/repos/{self.server.repository}/releases/latest",
            f"/repos/{self.server.repository}/releases/tags/{self.server.tag}",
        ):
            body = json.dumps(self.server.release, sort_keys=True).encode("utf-8")
            self._send_bytes(200, body, "application/json")
            return

        prefix = (
            f"/{self.server.repository}/releases/download/"
            f"{self.server.tag}/"
        )
        if host == ASSET_HOST and path.startswith(prefix):
            name = path[len(prefix):]
            if name in self.server.names:
                data = (self.server.assets_dir / name).read_bytes()
                self._send_bytes(200, data, "application/octet-stream", name)
                return

        self._send_bytes(404, b"not found", "text/plain")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--base-version", required=True)
    parser.add_argument("--assets-dir", required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--access-log", required=True)
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--port", type=int, default=443)
    args = parser.parse_args(argv)

    assets_dir = Path(args.assets_dir)
    names = asset_names(args.version, args.base_version)
    release = build_release(args.repository, args.tag, args.version, names, assets_dir)

    access_path = Path(args.access_log)
    access_path.parent.mkdir(parents=True, exist_ok=True)
    access_path.write_text("", encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.repository = args.repository
    server.tag = args.tag
    server.names = set(names)
    server.assets_dir = assets_dir
    server.release = release
    server.access_path = access_path
    server.access_lock = threading.Lock()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=args.cert, keyfile=args.key)
    server.socket = context.wrap_socket(server.socket, server_side=True)

    ready = Path(args.ready_file)
    ready.parent.mkdir(parents=True, exist_ok=True)
    ready.write_text(
        json.dumps(
            {"pid": os.getpid(), "port": args.port, "tag": args.tag},
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    print(f"loopback ready on 127.0.0.1:{args.port} tag={args.tag}", flush=True)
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
