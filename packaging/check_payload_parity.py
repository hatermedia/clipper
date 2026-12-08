"""Same-build payload manifest generation and install parity gate.

Purpose
-------
A compact update is only eligible against an *exact* base. Rather than trying to
make builds byte-reproducible, this gate ties the base manifest to the very tree
NSIS packages, in the same build, and then proves the installed result matches
it.

Two steps, both runnable in the release job:

``manifest``
    Build a deterministic manifest of ``desktop-dist\\Clipper``, the exact tree
    ``clipper.nsi`` consumes via ``File /r``, before ``makensis`` runs. Files the
    installer itself generates (``Uninstall.exe``) are excluded, because no
    payload ever ships them.

``verify``
    Compare that manifest with an installed tree and require exact parity:
    every manifest file present with a matching size and SHA-256, and no
    unexpected extras. Only the explicitly allowed installer-generated files may
    be present on top of the manifest.

This deliberately does **not** rely on reproducible builds. LZMA in NSIS is
lossless, so the installed bytes must equal the staged bytes; if they ever did
not, this gate fails the release rather than shipping an unusable base.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# When run from packaging/ the package is importable via the repo's src layout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from clipper.update_manifest import (  # noqa: E402
    ManifestError,
    build_manifest,
    canonical_manifest_bytes,
    manifest_digest,
    verify_base,
    write_manifest,
)

# Files NSIS writes at install time. ``WriteUninstaller`` is the only one that
# lands inside the install directory; shortcuts live outside it.
INSTALLER_GENERATED = frozenset({"Uninstall.exe"})


class ParityError(RuntimeError):
    """The staged payload and the installed tree are not in exact parity."""


def build_release_manifest(dist_dir: Path, version: str) -> dict:
    """Build the base manifest for the tree NSIS will package.

    Installer-generated files are excluded here rather than merely tolerated
    later, so the manifest describes payload only and a compact plan can never
    propose replacing or deleting ``Uninstall.exe``.
    """

    dist_dir = Path(dist_dir)
    if not dist_dir.is_dir():
        raise ParityError(f"Payload directory does not exist: {dist_dir}")

    manifest = build_manifest(dist_dir, version)
    kept = [entry for entry in manifest["files"] if entry["path"] not in INSTALLER_GENERATED]
    if len(kept) != len(manifest["files"]):
        manifest["files"] = kept
        manifest["file_count"] = len(kept)
        manifest["total_bytes"] = sum(entry["size"] for entry in kept)
    if not kept:
        raise ParityError("Refusing to write an empty payload manifest.")
    return manifest


def check_parity(manifest: dict, installed_dir: Path) -> dict:
    """Return a parity report; raise only for structural problems.

    A non-zero exit is signalled by ``report["ok"] is False`` so the caller can
    print diagnostics before failing.
    """

    installed_dir = Path(installed_dir)
    if not installed_dir.is_dir():
        raise ParityError(f"Installed directory does not exist: {installed_dir}")

    verification = verify_base(installed_dir, manifest, allow_extra=True)

    unexpected_extras = [
        relative
        for relative in verification.extra
        if relative not in INSTALLER_GENERATED
    ]

    report = {
        "ok": (
            not verification.missing
            and not verification.corrupted
            and not verification.unreadable
            and not verification.collisions
            and not verification.extra_conflicts
            and not unexpected_extras
        ),
        "manifest_files": manifest.get("file_count", 0),
        "manifest_total_bytes": manifest.get("total_bytes", 0),
        "manifest_digest": manifest_digest(manifest),
        "missing": verification.missing[:40],
        "missing_count": len(verification.missing),
        "corrupted": verification.corrupted[:40],
        "corrupted_count": len(verification.corrupted),
        "unreadable": verification.unreadable[:40],
        "unexpected_extras": unexpected_extras[:40],
        "unexpected_extra_count": len(unexpected_extras),
        "installer_generated_extras": sorted(
            set(verification.extra) & INSTALLER_GENERATED
        ),
    }
    return report


def _cmd_manifest(args: argparse.Namespace) -> int:
    manifest = build_release_manifest(Path(args.dist), args.version)
    out = Path(args.out)
    digest = write_manifest(out, manifest)
    print(json.dumps({
        "manifest": str(out),
        "files": manifest["file_count"],
        "total_bytes": manifest["total_bytes"],
        "digest": digest,
        "excluded_installer_generated": sorted(INSTALLER_GENERATED),
    }, indent=2))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    raw = Path(args.manifest).read_bytes()
    manifest = json.loads(raw.decode("utf-8"))
    # Re-serialise through the canonical form so a hand-edited file cannot pass
    # with a digest that never matched the bytes used by the release job.
    expected = canonical_manifest_bytes(manifest)
    if expected != raw:
        print(
            "error: manifest is not in canonical form; it was edited after generation.",
            file=sys.stderr,
        )
        return 2

    report = check_parity(manifest, Path(args.installed))
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Same-build payload manifest and install parity gate."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    manifest_cmd = sub.add_parser("manifest", help="write the release payload manifest")
    manifest_cmd.add_argument("--dist", required=True)
    manifest_cmd.add_argument("--version", required=True)
    manifest_cmd.add_argument("--out", required=True)
    manifest_cmd.set_defaults(func=_cmd_manifest)

    verify_cmd = sub.add_parser("verify", help="require exact install parity")
    verify_cmd.add_argument("--manifest", required=True)
    verify_cmd.add_argument("--installed", required=True)
    verify_cmd.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ParityError, ManifestError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
