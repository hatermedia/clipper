"""Launch the real detached update helper for the 0.9.11 acceptance harness.

Runs on the hosted Windows runner. It records the candidate's real SHA-256 as the
in-process verification for these exact bytes (the same trust record
verify_pending_update/download_installer produce), then calls launch_installer
with the release bound, progress requested and relaunch disabled. The helper
waits for this process to exit, then runs Setup; the harness observes Setup's
windows separately.

Usage:
    python helper_launch.py --source <checkout> --installer <setup.exe> \
        [--expected-sha256 <hex>] [--log <json>]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--installer", required=True)
    parser.add_argument("--expected-sha256", default="")
    parser.add_argument("--log", default="")
    args = parser.parse_args(argv)

    if os.name != "nt":
        print("This helper launch targets Windows.", file=sys.stderr)
        return 2

    source = Path(args.source).resolve()
    sys.path.insert(0, str(source / "src"))
    from clipper import update  # noqa: PLC0415 - after sys.path setup

    installer = Path(args.installer).resolve()
    digest = update.sha256_file(installer)
    if args.expected_sha256 and digest != args.expected_sha256.lower():
        print(
            f"Installer SHA-256 mismatch: expected {args.expected_sha256}, got {digest}",
            file=sys.stderr,
        )
        return 2

    version = update._installer_name_version(installer.name)
    if version is None:
        print(f"Installer filename is not a ClipperSetup release: {installer.name}", file=sys.stderr)
        return 2
    if not update.installer_progress_supported(installer):
        print(
            f"Installer {installer.name} predates the attended handshake; refusing to fake it.",
            file=sys.stderr,
        )
        return 2

    installed = Path(update.installed_exe())
    if not installed.is_file():
        print(f"No installed Clipper.exe to hand off from: {installed}", file=sys.stderr)
        return 2

    release = update.ReleaseInfo(
        version=version,
        tag=f"v{version}",
        name=f"Clipper {version}",
        notes="",
        page_url=f"https://github.com/{update.GITHUB_REPO}/releases/tag/v{version}",
        published_at="",
        installer_name=installer.name,
        installer_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/v{version}/"
            f"{installer.name}"
        ),
        installer_size=installer.stat().st_size,
    )
    # The real published bytes, not a caller-supplied claim: this is exactly what
    # verify_pending_update/download_installer register before a launch.
    update._remember_verified(installer, digest)
    try:
        helper = update.launch_installer(
            installer,
            relaunch=False,
            release=release,
            progress=True,
            wait_pid=os.getpid(),
        )
    except update.UpdateError as exc:
        print(f"launch_installer refused: {exc}", file=sys.stderr)
        return 3

    payload = {
        "installer": str(installer),
        "sha256": digest,
        "version": version,
        "helper": str(helper),
        "status_path": str(update._update_status_path()),
        "relaunch": False,
        "progress_requested": True,
    }
    text = json.dumps(payload, indent=2)
    if args.log:
        Path(args.log).write_text(text, encoding="utf-8")
    print(text)
    print("HELPER_LAUNCHED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
