"""Fail-closed gate for a signed Clipper Windows release.

This is the bootstrap release gate. It never builds, signs, uploads, tags, or
downloads anything: it only inspects a release directory that has already been
built. It refuses to report success unless every condition a published release
needs is true:

* ``UPDATE_PUBLIC_KEYS`` in the checkout is non-empty, so the shipped app can
  actually verify the next release;
* ``SHA256SUMS-<version>.txt`` and its detached ``.sig`` exist, and the
  signature verifies against a key pinned in that checkout;
* the generic and versioned checksum files describe exactly the same artifacts;
* the installer (and, optionally, the portable zip and payload manifest) are
  present and match their published digests.

The gate deliberately trusts the *source pin*, not a key passed on the command
line. A supplied ``--public-key`` must already be pinned; it can only narrow the
accepted set, never introduce a key the shipped build does not know.

Usage::

    python packaging/verify_release.py --release-dir packaging/release \
        --version 0.9.9 --require-portable --require-manifest

Exit code 0 means the directory is publishable. Any other exit means it is not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import clipper  # noqa: E402
from clipper import update  # noqa: E402

CHECKSUM_LINE = re.compile(r"^([0-9a-f]{64})  ([^\\/]+)$")


class GateError(RuntimeError):
    """A release directory is not safe to publish."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise GateError(message)


def _checksum_map(path: Path) -> dict[str, str]:
    _require(path.is_file(), f"checksum file is missing: {path.name}")
    mapping: dict[str, str] = {}
    for raw in path.read_text(encoding="ascii").splitlines():
        if not raw:
            continue
        match = CHECKSUM_LINE.fullmatch(raw)
        _require(match is not None, f"unparseable checksum line in {path.name}: {raw!r}")
        digest, name = match.group(1), match.group(2)
        _require(name not in mapping, f"duplicate checksum entry for {name} in {path.name}")
        mapping[name] = digest
    _require(bool(mapping), f"checksum file is empty: {path.name}")
    return mapping


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_file(release_dir: Path, name: str, digest: str) -> None:
    path = release_dir / name
    _require(path.is_file(), f"release artifact is missing: {name}")
    actual = _sha256(path)
    _require(
        actual == digest,
        f"checksum mismatch for {name}: signed file says {digest}, artifact is {actual}",
    )


def verify_release(
    release_dir: Path,
    version: str,
    *,
    public_keys: list[str] | None = None,
    require_portable: bool = False,
    require_manifest: bool = False,
) -> dict:
    release_dir = Path(release_dir)
    _require(release_dir.is_dir(), f"release directory does not exist: {release_dir}")
    _require(
        version == clipper.__version__,
        f"--version {version!r} does not match the checkout version "
        f"{clipper.__version__!r}; build and gate the same source",
    )

    pinned = tuple(key.strip().lower() for key in update.UPDATE_PUBLIC_KEYS)
    _require(
        bool(pinned),
        "UPDATE_PUBLIC_KEYS is empty in this checkout; the shipped build cannot "
        "verify any release, so nothing may be published from it",
    )
    for key in pinned:
        try:
            bytes.fromhex(key)
        except ValueError as exc:
            raise GateError(f"UPDATE_PUBLIC_KEYS contains a non-hex key: {key!r}") from exc

    selected = pinned
    if public_keys:
        supplied = tuple(key.strip().lower() for key in public_keys)
        _require(bool(supplied), "at least one --public-key is required when supplied")
        for key in supplied:
            _require(
                key in pinned,
                f"supplied public key {key!r} is not pinned in UPDATE_PUBLIC_KEYS; "
                "it would not be trusted by any shipped build",
            )
        selected = supplied

    versioned = release_dir / f"SHA256SUMS-{version}.txt"
    _require(versioned.is_file(), f"versioned checksums are missing: {versioned.name}")
    signature = versioned.with_name(versioned.name + ".sig")
    _require(
        signature.is_file(),
        f"{signature.name} is missing; sign {versioned.name} offline before publishing",
    )
    signature_text = signature.read_text(encoding="ascii")
    _require(
        update.verify_checksums_signature(versioned.read_bytes(), signature_text, selected),
        f"{signature.name} does not verify against the pinned release key",
    )

    versioned_map = _checksum_map(versioned)
    generic_map = _checksum_map(release_dir / "SHA256SUMS.txt")
    _require(
        versioned_map == generic_map,
        "SHA256SUMS.txt and the versioned checksum file describe different artifacts",
    )

    installer = f"ClipperSetup-{version}.exe"
    portable = f"clipper-{version}-windows-x64-native.zip"
    manifest = f"ClipperManifest-{version}.json"
    verified = {installer}

    _require(installer in versioned_map, f"the signed checksums do not list {installer}")
    _verify_file(release_dir, installer, versioned_map[installer])

    if require_portable:
        _require(portable in versioned_map, f"the signed checksums do not list {portable}")
        _verify_file(release_dir, portable, versioned_map[portable])
        verified.add(portable)

    manifest_present = (release_dir / manifest).is_file()
    if require_manifest:
        _require(manifest_present, f"payload manifest is missing: {manifest}")
    if manifest_present:
        _require(
            manifest in versioned_map,
            f"payload manifest {manifest} is present but not listed in the signed checksums",
        )
        _verify_file(release_dir, manifest, versioned_map[manifest])
        verified.add(manifest)

    # Every other signed entry must still be present. The workflow pre-seeds the
    # GPL source tarballs by bare name even though they are uploaded from
    # ffmpeg-source\, so accept either the release root or that subdirectory.
    for name in versioned_map:
        if name in verified:
            continue
        path = release_dir / name
        if not path.is_file():
            path = release_dir / "ffmpeg-source" / name
        if not path.is_file():
            raise GateError(f"signed artifact is missing: {name}")
        _require(
            _sha256(path) == versioned_map[name],
            f"checksum mismatch for {name}: signed file and artifact disagree",
        )

    return {
        "ok": True,
        "version": version,
        "pinned_keys": len(pinned),
        "signature_verified": True,
        "checksum_entries": len(versioned_map),
        "installer": installer,
        "portable": portable if require_portable else None,
        "manifest": manifest if manifest_present else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--version", default=clipper.__version__)
    parser.add_argument("--public-key", action="append", default=[])
    parser.add_argument("--require-portable", action="store_true")
    parser.add_argument("--require-manifest", action="store_true")
    args = parser.parse_args(argv)

    try:
        report = verify_release(
            args.release_dir,
            args.version,
            public_keys=args.public_key or None,
            require_portable=args.require_portable,
            require_manifest=args.require_manifest,
        )
    except (GateError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
