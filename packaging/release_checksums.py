"""Assemble canonical release checksum metadata for a Clipper build.

The GitHub release publishes assets by bare basename. A local build used to
preserve whatever checksum lines a manual staging step had written, which could
leave ``ffmpeg-source/<name>`` paths, stale tarball names, or unverified hashes in
the signed file. This tool is the single authority for the final checksum pair:

* the pinned FFmpeg/GPL tarballs are discovered from
  ``packaging/FFMPEG_SOURCE_MANIFEST.txt``, must exist in the release's
  ``ffmpeg-source`` folder byte-for-byte with the manifest's hashes, and are
  emitted as bare basenames;
* the canonical source manifest is copied to the release root and listed;
* build artifacts supplied by the caller are re-hashed from the files just
  produced;
* any pre-existing checksum line is validated: legacy ``ffmpeg-source/`` paths
  for the exact pinned names are normalized, duplicate basenames and unknown or
  unsafe paths are rejected instead of being carried forward;
* stale ``.sig`` files are removed, and both checksum files are rewritten
  atomically with identical bytes.

It never signs, builds, uploads, or reads a private key.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

SOURCE_MANIFEST = "FFMPEG_SOURCE_MANIFEST.txt"
SOURCE_DIR = "ffmpeg-source"
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
TARBALL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.gz$")
CHECKSUM_LINE = re.compile(r"^([0-9a-fA-F]{64})  (.+)$")
LEGACY_PREFIXES = ("ffmpeg-source/", "ffmpeg-source\\")
ARTIFACT_NAME_PATTERNS = (
    re.compile(r"^ClipperSetup-[0-9]+(?:\.[0-9]+)*\.exe$"),
    re.compile(r"^clipper-[0-9]+(?:\.[0-9]+)*-(?:windows|linux|macos)-[A-Za-z0-9]+-native\.zip$"),
    re.compile(r"^clipper_gg-[0-9]+(?:\.[0-9]+)*(?:-[A-Za-z0-9.]+)?-py3-none-any\.whl$"),
    re.compile(r"^clipper_gg-[0-9]+(?:\.[0-9]+)*\.tar\.gz$"),
)


class ChecksumError(RuntimeError):
    """The release metadata is incomplete, stale, ambiguous, or unsafe."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ChecksumError(message)


def _regular_file(path: Path, label: str) -> Path:
    _require(path.is_file(), f"{label} is missing: {path}")
    _require(not path.is_symlink(), f"{label} must not be a link: {path}")
    return path


def _pinned_sources(manifest_path: Path) -> list[tuple[str, str]]:
    """Return [(bare tarball name, pinned sha256)] from the source manifest."""

    _regular_file(manifest_path, "source manifest")
    try:
        lines = manifest_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise ChecksumError(f"source manifest is not readable UTF-8: {manifest_path}") from exc

    pinned: list[tuple[str, str]] = []
    seen: set[str] = set()
    index = 0
    while index < len(lines):
        if lines[index].strip() != "Staged file:":
            index += 1
            continue
        # The path is the next non-empty line, and the SHA-256 value follows the
        # next "SHA-256:" label. No other block uses "Staged file:".
        cursor = index + 1
        while cursor < len(lines) and not lines[cursor].strip():
            cursor += 1
        _require(cursor < len(lines), "source manifest has a Staged file with no path")
        staged = lines[cursor].strip()
        normalized = staged.replace("/", "\\")
        lower = normalized.lower()
        _require(
            lower.startswith("release\\ffmpeg-source\\"),
            f"source manifest stages an unsafe/non-canonical path: {staged!r}",
        )
        name = normalized.rsplit("\\", 1)[-1]
        _require(bool(TARBALL_NAME.fullmatch(name)), f"unsafe staged tarball name: {name!r}")
        _require(
            name.casefold() not in seen,
            f"source manifest lists the same tarball twice: {name}",
        )
        cursor += 1
        while cursor < len(lines) and lines[cursor].strip() != "SHA-256:":
            cursor += 1
        _require(cursor < len(lines), f"source manifest has no SHA-256 for {name}")
        cursor += 1
        while cursor < len(lines) and not lines[cursor].strip():
            cursor += 1
        _require(cursor < len(lines), f"source manifest has an empty SHA-256 for {name}")
        digest = lines[cursor].strip().lower()
        _require(
            bool(re.fullmatch(r"[0-9a-f]{64}", digest)),
            f"source manifest has an invalid SHA-256 for {name}",
        )
        seen.add(name.casefold())
        pinned.append((name, digest))
        index = cursor + 1

    _require(bool(pinned), f"source manifest lists no staged tarballs: {manifest_path}")
    return pinned


def _normalize_existing_name(
    raw: str, *, version: str, pinned: dict[str, str]
) -> tuple[str, bool]:
    """Return (canonical name, was_legacy_path) or raise for unsafe/unknown."""

    name = raw.strip()
    _require(bool(name), "empty checksum name")
    legacy = False
    for prefix in LEGACY_PREFIXES:
        if name.startswith(prefix):
            name = name[len(prefix):]
            legacy = True
            break

    _require(
        bool(SAFE_NAME.fullmatch(name)),
        f"unsafe checksum entry (path separators or characters): {raw!r}",
    )
    if name in pinned:
        return name, legacy
    if name == SOURCE_MANIFEST:
        return name, legacy
    if name == f"ClipperManifest-{version}.json":
        return name, legacy
    if any(pattern.fullmatch(name) for pattern in ARTIFACT_NAME_PATTERNS):
        return name, legacy
    raise ChecksumError(f"unknown or stale checksum entry: {raw!r}")


def _read_existing(
    path: Path, *, version: str, pinned: dict[str, str]
) -> dict[str, str] | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise ChecksumError(f"checksum file is not readable ASCII: {path}") from exc
    mapping: dict[str, str] = {}
    legacy: list[str] = []
    for raw_line in text.splitlines():
        if not raw_line.strip():
            continue
        match = CHECKSUM_LINE.fullmatch(raw_line)
        _require(match is not None, f"unparseable checksum line in {path.name}: {raw_line!r}")
        digest, raw_name = match.group(1).lower(), match.group(2)
        name, was_legacy = _normalize_existing_name(
            raw_name, version=version, pinned=pinned
        )
        _require(
            name.casefold() not in mapping,
            f"duplicate checksum basename in {path.name}: {name}",
        )
        mapping[name.casefold()] = digest
        if was_legacy:
            legacy.append(raw_name)
    if legacy:
        print(
            f"normalized {len(legacy)} legacy ffmpeg-source path(s) in {path.name}",
            file=sys.stderr,
        )
    return mapping


def _validate_source_dir(source_dir: Path, pinned: list[tuple[str, str]]) -> None:
    _require(source_dir.is_dir(), f"GPL source folder is missing: {source_dir}")
    expected = {name for name, _digest in pinned}
    for entry in sorted(source_dir.iterdir()):
        _require(
            entry.is_file() and not entry.is_symlink(),
            f"unsafe entry in {source_dir.name}: {entry.name}",
        )
        _require(
            entry.name in expected,
            f"unpinned/stale file in {source_dir.name}: {entry.name}",
        )
    for name, digest in pinned:
        path = source_dir / name
        _regular_file(path, f"pinned GPL source {name}")
        actual = _sha256(path)
        _require(
            actual == digest,
            f"pinned GPL source {name} does not match the source manifest "
            f"({actual} != {digest})",
        )


def _artifact_entries(paths: list[Path], reserved: set[str]) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for path in paths:
        name = path.name
        _require(bool(SAFE_NAME.fullmatch(name)), f"unsafe artifact basename: {name!r}")
        folded = name.casefold()
        _require(folded not in reserved, f"artifact basename collides with a source entry: {name}")
        _require(folded not in seen, f"duplicate artifact basename: {name}")
        _regular_file(path, f"release artifact {name}")
        seen.add(folded)
        entries.append((name, _sha256(path)))
    return entries


def build(
    release_dir: Path,
    version: str,
    artifact_paths: list[Path],
    *,
    source_manifest: Path,
    source_dir: Path | None = None,
) -> dict:
    release_dir = release_dir.resolve()
    _require(release_dir.is_dir(), f"release directory is missing: {release_dir}")
    source_dir = (source_dir or release_dir / SOURCE_DIR).resolve()
    pinned_list = _pinned_sources(source_manifest)
    pinned = dict(pinned_list)

    # Both checksum files must describe the same recognized set if both exist;
    # a partial/stale pair is refused rather than silently overwritten.
    generic = release_dir / "SHA256SUMS.txt"
    versioned = release_dir / f"SHA256SUMS-{version}.txt"
    generic_map = _read_existing(generic, version=version, pinned=pinned)
    versioned_map = _read_existing(versioned, version=version, pinned=pinned)
    if generic_map is not None and versioned_map is not None:
        _require(
            set(generic_map) == set(versioned_map),
            "SHA256SUMS.txt and the versioned checksum file disagree about "
            "which artifacts are described; remove the stale/partial file",
        )

    _validate_source_dir(source_dir, pinned_list)

    copied_manifest = False
    destination_manifest = release_dir / SOURCE_MANIFEST
    _require(
        not destination_manifest.is_symlink(),
        f"release source manifest must not be a link: {destination_manifest}",
    )
    if not destination_manifest.is_file() or _sha256(destination_manifest) != _sha256(source_manifest):
        shutil.copyfile(source_manifest, destination_manifest)
        copied_manifest = True
    _regular_file(destination_manifest, "copied source manifest")

    source_entries = list(pinned_list)
    source_entries.append((SOURCE_MANIFEST, _sha256(destination_manifest)))
    reserved = {name.casefold() for name, _digest in source_entries}
    artifact_entries = _artifact_entries(artifact_paths, reserved)

    final: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name, digest in source_entries + artifact_entries:
        folded = name.casefold()
        _require(folded not in seen, f"duplicate final checksum basename: {name}")
        seen.add(folded)
        final.append((name, digest))

    # No signature may survive a rewrite of the bytes it covered.
    removed_signatures: list[str] = []
    for sig in (release_dir / "SHA256SUMS.txt.sig", release_dir / f"SHA256SUMS-{version}.txt.sig"):
        if sig.is_file() or sig.is_symlink():
            sig.unlink()
            removed_signatures.append(sig.name)

    payload = "".join(f"{digest}  {name}\r\n" for name, digest in final).encode("ascii")
    for target in (generic, versioned):
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_bytes(payload)
        os.replace(temporary, target)

    return {
        "version": version,
        "entries": [{"name": name, "sha256": digest} for name, digest in final],
        "source_manifest_copied": copied_manifest,
        "removed_signatures": removed_signatures,
        "checksum_bytes": len(payload),
        "checksum_sha256": hashlib.sha256(payload).hexdigest(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    build_parser = sub.add_parser("build", help="write the canonical checksum pair")
    build_parser.add_argument("--release-dir", type=Path, required=True)
    build_parser.add_argument("--version", required=True)
    build_parser.add_argument(
        "--artifact",
        type=Path,
        action="append",
        default=[],
        help="a file to hash and list by its basename (repeatable)",
    )
    build_parser.add_argument(
        "--source-manifest",
        type=Path,
        required=True,
        help="canonical packaging/FFMPEG_SOURCE_MANIFEST.txt",
    )
    build_parser.add_argument("--ffmpeg-source-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        version = str(args.version).strip().lstrip("vV")
        _require(bool(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version)), f"invalid version: {args.version!r}")
        report = build(
            args.release_dir,
            version,
            list(args.artifact),
            source_manifest=args.source_manifest,
            source_dir=args.ffmpeg_source_dir,
        )
    except ChecksumError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
