"""Manifest-driven compact update payloads: build, verify, and staged apply.

This module is the *mechanism*. It knows how to describe a payload tree, diff two
manifests, pack only the changed files, verify a base install, and materialise the
target tree in a private staging directory. It deliberately performs **no network
I/O and no installation**: trust decisions live in ``clipper.update`` and
activation belongs to a later, separately verified stage.

Scope
-----
* Build a deterministic manifest of a payload tree (path, size, SHA-256).
* Diff two manifests into added / changed / removed / unchanged.
* Pack *only* the changed and added files into a compact payload archive.
* Verify a candidate base install against its manifest before any work.
* Stage the result in a temporary directory and prove the staged tree matches
  the target manifest, leaving the base install byte-for-byte untouched.

Why a manifest instead of a binary delta
----------------------------------------
Measured on 0.9.7 -> 0.9.8: 93.89% of the target bytes already exist locally and
only 141 files change. Delivering exactly those files costs ~27 MB instead of
the 380 MB full installer. A per-file binary delta only trims that to ~9 MB and
adds a signed patch format plus a hard base-identity dependency, so the manifest
path is the safe first stage.

Safety rules encoded here
-------------------------
* Manifest paths are relative, forward-slash, and validated against Windows
  path hazards (reserved device names, ``:`` alternative data streams, trailing
  dots/spaces, ``..`` traversal, absolute paths, control characters).
* Case-insensitive and Unicode-normalized collisions are rejected, because NTFS
  would silently merge them.
* Reparse points (symlinks/junctions) in an input tree are refused rather than
  followed, so a staged write can never escape its root.
* Payload archives are read entry by entry with validation; ``extractall`` is
  never used and no generic ZIP extraction helper is exposed.
* The base install is verified (presence, size, SHA-256) before staging, and a
  local file that is unknown to the base manifest is never overwritten.
* Staging is all-or-nothing: a completion marker is written last, outside the
  staged tree, and any failure removes the staging directory. The base tree is
  never written to.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable, Iterator, Sequence

SCHEMA = 1
PRODUCT = "Clipper"
# The only Setup interlock capability this schema defines. A compact envelope
# may carry it as an optional integer; absence means "legacy/manual Setup only".
# The value is a protocol version, not a feature guess: a build that has not
# compiled the matching Setup code must never advertise it.
SETUP_INTERLOCK_PROTOCOL = 1
# Compile-time marker emitted by packaging/clipper.nsi *only* under
# /DCLIPPER_SETUP_INTERLOCK. It is stored as a UTF-16LE PE version-resource key,
# so release tooling can prove an installer really was built with the interlock
# before the signed envelope advertises it. Keep this in sync with the script.
SETUP_INTERLOCK_MARKER = "ClipperSetupInterlockProtocol1"
INCOMPLETE_NOTICE = (
    "This compact update payload is an internal, incomplete mechanism. It cannot "
    "install anything on its own and must not be presented to users as a release."
)

# Hard limits keep a hostile or corrupt archive from exhausting disk or memory.
MAX_ENTRIES = 20_000
MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
MAX_PATH_LENGTH = 240
SETTLE_HASH_BLOCK = 1024 * 1024

FILE_ATTRIBUTE_REPARSE_POINT = 0x400

RESERVED_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
INVALID_PATH_CHARS = frozenset('<>:"|?*') | frozenset(chr(i) for i in range(32))


class ManifestError(ValueError):
    """A manifest, path, or payload entry is malformed or unsafe."""


class BaseMismatch(ManifestError):
    """The candidate base install does not match its own manifest."""


class PayloadMismatch(ManifestError):
    """A payload entry does not match the target manifest."""


# --------------------------------------------------------------------------- #
# Path validation
# --------------------------------------------------------------------------- #
def validate_rel_path(value: str) -> str:
    """Return *value* unchanged when it is a safe relative payload path.

    Rejects everything that could escape a staging root or collide on NTFS:
    absolute and drive-qualified paths, ``..`` traversal, backslashes, empty
    components, reserved device names, trailing dots or spaces, and control
    characters.
    """

    if not isinstance(value, str) or not value:
        raise ManifestError("payload path must be a non-empty string")
    if len(value) > MAX_PATH_LENGTH:
        raise ManifestError(f"payload path is too long ({len(value)} chars): {value[:80]!r}")
    if "\x00" in value:
        raise ManifestError("payload path contains a NUL byte")
    if "\\" in value:
        raise ManifestError(f"payload path must use forward slashes: {value!r}")
    if value.startswith("/"):
        raise ManifestError(f"payload path must be relative: {value!r}")
    if value.startswith("//"):
        raise ManifestError(f"payload path must not be a UNC path: {value!r}")
    if len(value) >= 2 and value[1] == ":":
        raise ManifestError(f"payload path must not be drive-qualified: {value!r}")

    pure = PurePosixPath(value)
    if pure.is_absolute():
        raise ManifestError(f"payload path must be relative: {value!r}")

    for part in value.split("/"):
        if part in {"", ".", ".."}:
            raise ManifestError(f"payload path has an empty or traversal component: {value!r}")
        if part != part.strip():
            raise ManifestError(f"payload path component has edge whitespace: {value!r}")
        if part.endswith("."):
            raise ManifestError(f"payload path component ends with a dot: {value!r}")
        if any(char in INVALID_PATH_CHARS for char in part):
            raise ManifestError(f"payload path component has an invalid character: {value!r}")
        # Only the stem before the first dot matters for device-name checks:
        # "CON.txt" is still the CON device on Windows.
        if part.split(".", 1)[0].upper() in RESERVED_DEVICE_NAMES:
            raise ManifestError(f"payload path uses a reserved device name: {value!r}")

    return value


def path_collision_key(value: str) -> str:
    """Comparison key that mirrors NTFS case-insensitive, normalization-insensitive names."""

    return unicodedata.normalize("NFC", value).casefold()


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


# --------------------------------------------------------------------------- #
# Hashing and manifest construction
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(SETTLE_HASH_BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def iter_payload_tree(root: Path) -> Iterator[tuple[str, Path, int]]:
    """Yield ``(relative_posix_path, path, size)`` for every regular file.

    Refuses reparse points instead of following them, so a manifest can never
    describe bytes that live outside *root*.
    """

    root = Path(root)
    if not root.is_dir():
        raise ManifestError(f"payload root is not a directory: {root}")
    if _is_reparse(root):
        raise ManifestError(f"payload root must not be a reparse point: {root}")

    stack: list[tuple[Path, str]] = [(root, "")]
    found = 0
    while stack:
        directory, prefix = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise ManifestError(f"cannot read directory {directory}: {exc}") from exc
        for entry in entries:
            relative = entry.name if not prefix else f"{prefix}/{entry.name}"
            candidate = Path(entry.path)
            if _is_reparse(candidate):
                raise ManifestError(f"payload tree contains a reparse point: {relative}")
            if entry.is_dir(follow_symlinks=False):
                stack.append((candidate, relative))
                continue
            if not entry.is_file(follow_symlinks=False):
                raise ManifestError(f"payload tree contains a non-regular entry: {relative}")
            validate_rel_path(relative)
            size = entry.stat(follow_symlinks=False).st_size
            if size > MAX_FILE_BYTES:
                raise ManifestError(f"payload file is too large ({size} bytes): {relative}")
            found += 1
            if found > MAX_ENTRIES:
                raise ManifestError(f"payload tree has more than {MAX_ENTRIES} files")
            yield relative, candidate, size


def build_manifest(root: Path, version: str, *, note: str | None = None) -> dict:
    """Build a deterministic manifest for the payload tree *root*.

    The manifest contains no timestamps, host paths, or iteration-order effects,
    so the same bytes always produce the same manifest and manifest hash.

    *note* is reserved for a short build-side annotation. It is not a trust
    signal: nothing in this module authenticates a manifest, and callers must
    take the digest from signed release metadata instead.
    """

    if not isinstance(version, str) or not version.strip():
        raise ManifestError("manifest version must be a non-empty string")

    files: list[dict] = []
    collisions: dict[str, str] = {}
    total = 0
    for relative, path, size in iter_payload_tree(root):
        key = path_collision_key(relative)
        if key in collisions:
            raise ManifestError(
                f"payload paths collide on Windows: {collisions[key]!r} and {relative!r}"
            )
        collisions[key] = relative
        total += size
        if total > MAX_TOTAL_BYTES:
            raise ManifestError("payload tree exceeds the total byte limit")
        files.append({"path": relative, "size": size, "sha256": sha256_file(path)})

    files.sort(key=lambda entry: entry["path"])
    manifest = {
        "schema": SCHEMA,
        "product": PRODUCT,
        "version": version,
        "file_count": len(files),
        "total_bytes": total,
        "files": files,
    }
    if note:
        manifest["note"] = str(note)
    return manifest


def canonical_manifest_bytes(manifest: dict) -> bytes:
    """Stable JSON encoding used for hashing and signing comparisons."""

    text = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return (text + "\n").encode("utf-8")


def manifest_digest(manifest: dict) -> str:
    return hashlib.sha256(canonical_manifest_bytes(manifest)).hexdigest()


def write_manifest(path: Path, manifest: dict) -> str:
    data = canonical_manifest_bytes(manifest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def load_manifest(path: Path) -> dict:
    """Load and structurally validate a manifest file."""

    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ManifestError(f"cannot read manifest {path}: {exc}") from exc
    return load_manifest_bytes(raw)


def load_manifest_bytes(raw: bytes) -> dict:
    """Parse and structurally validate manifest bytes already in memory.

    Used by the updater, which receives the manifest over the network and must
    validate it without writing it anywhere first.
    """

    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot parse manifest: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise ManifestError("unsupported manifest schema")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise ManifestError("manifest has no file list")
    seen: dict[str, str] = {}
    previous = ""
    for entry in files:
        if not isinstance(entry, dict):
            raise ManifestError("manifest file entry is not an object")
        relative = validate_rel_path(str(entry.get("path", "")))
        if relative <= previous:
            raise ManifestError(f"manifest file list is not sorted/unique at {relative!r}")
        previous = relative
        key = path_collision_key(relative)
        if key in seen:
            raise ManifestError(f"manifest has colliding paths: {seen[key]!r} / {relative!r}")
        seen[key] = relative
        size = entry.get("size")
        digest = entry.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ManifestError(f"manifest size is invalid for {relative!r}")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ManifestError(f"manifest hash is invalid for {relative!r}")
        try:
            int(digest, 16)
        except ValueError as exc:
            raise ManifestError(f"manifest hash is not hexadecimal for {relative!r}") from exc
    return manifest


# --------------------------------------------------------------------------- #
# Diffing
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Plan:
    """The work an incremental update has to do."""

    added: tuple[str, ...]
    changed: tuple[str, ...]
    removed: tuple[str, ...]
    unchanged: tuple[str, ...]

    @property
    def deliverables(self) -> tuple[str, ...]:
        return tuple(sorted(self.added + self.changed))

    def summary(self) -> dict:
        return {
            "added": len(self.added),
            "changed": len(self.changed),
            "removed": len(self.removed),
            "unchanged": len(self.unchanged),
            "deliverables": len(self.deliverables),
        }


def diff_manifests(base: dict, target: dict) -> Plan:
    """Compute added/changed/removed/unchanged between two manifests."""

    base_files = {entry["path"]: entry for entry in base["files"]}
    target_files = {entry["path"]: entry for entry in target["files"]}

    added, changed, unchanged = [], [], []
    for path, entry in target_files.items():
        previous = base_files.get(path)
        if previous is None:
            added.append(path)
        elif previous["sha256"] != entry["sha256"] or previous["size"] != entry["size"]:
            changed.append(path)
        else:
            unchanged.append(path)
    removed = [path for path in base_files if path not in target_files]

    return Plan(
        added=tuple(sorted(added)),
        changed=tuple(sorted(changed)),
        removed=tuple(sorted(removed)),
        unchanged=tuple(sorted(unchanged)),
    )


# --------------------------------------------------------------------------- #
# Base verification
# --------------------------------------------------------------------------- #
@dataclass
class BaseVerification:
    missing: list[str] = field(default_factory=list)
    corrupted: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    collisions: list[str] = field(default_factory=list)
    extra_conflicts: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (
            self.missing
            or self.corrupted
            or self.unreadable
            or self.collisions
            or self.extra_conflicts
        )

    def report(self) -> dict:
        return {
            "ok": self.ok,
            "missing": self.missing[:20],
            "corrupted": self.corrupted[:20],
            "unreadable": self.unreadable[:20],
            "extra": self.extra[:40],
            "collisions": self.collisions[:20],
            "extra_conflicts": self.extra_conflicts[:20],
        }


def verify_base(
    root: Path,
    base_manifest: dict,
    *,
    allow_extra: bool = True,
    target_paths: Iterable[str] = (),
) -> BaseVerification:
    """Check that *root* really is the install described by *base_manifest*.

    Nothing is written. Callers must treat ``ok`` as a hard gate: a missing,
    resized, or re-hashed file means the local tree is not the expected base and
    an incremental payload must not be applied to it.

    *allow_extra* keeps unknown local files (for example ``Uninstall.exe``,
    which the installer generates and no manifest lists) while still refusing an
    unknown file that a payload write would overwrite.
    """

    root = Path(root)
    expected = {entry["path"]: entry for entry in base_manifest["files"]}
    verification = BaseVerification()
    seen: dict[str, str] = {}
    observed: set[str] = set()

    for relative, path, size in iter_payload_tree(root):
        observed.add(relative)
        key = path_collision_key(relative)
        if key in seen and seen[key] != relative:
            verification.collisions.append(f"{seen[key]} ~ {relative}")
        seen[key] = relative

        entry = expected.get(relative)
        if entry is None:
            verification.extra.append(relative)
            continue
        if size != entry["size"]:
            verification.corrupted.append(relative)
            continue
        try:
            if sha256_file(path) != entry["sha256"]:
                verification.corrupted.append(relative)
        except OSError:
            verification.unreadable.append(relative)

    for relative in expected:
        if relative not in observed:
            verification.missing.append(relative)

    write_targets = {path_collision_key(path) for path in target_paths}
    for relative in verification.extra:
        if path_collision_key(relative) in write_targets:
            verification.extra_conflicts.append(relative)
    if not allow_extra and verification.extra:
        verification.extra_conflicts.extend(verification.extra)

    verification.missing.sort()
    verification.corrupted.sort()
    verification.unreadable.sort()
    verification.extra.sort()
    verification.extra_conflicts.sort()
    return verification


# --------------------------------------------------------------------------- #
# Compact payload archive
# --------------------------------------------------------------------------- #
def build_payload(
    source_root: Path,
    plan: Plan,
    out_path: Path,
    *,
    compression: int = zipfile.ZIP_LZMA,
    compresslevel: int | None = None,
) -> dict:
    """Pack only the plan's deliverable files into a compact archive.

    Entry names are exactly the manifest paths, so the archive stays a plain map
    from relative path to bytes. No directory entries, no metadata side channels.
    """

    source_root = Path(source_root)
    deliverables = plan.deliverables
    if not deliverables:
        raise ManifestError("the plan has nothing to deliver")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    raw = 0
    with zipfile.ZipFile(
        out_path, "w", compression=compression, compresslevel=compresslevel, strict_timestamps=False
    ) as archive:
        for relative in deliverables:
            validate_rel_path(relative)
            path = source_root / relative
            if _is_reparse(path):
                raise ManifestError(f"refusing to pack a reparse point: {relative}")
            if not path.is_file():
                raise ManifestError(f"planned file is missing from the source tree: {relative}")
            raw += path.stat().st_size
            written += 1
            # A fixed timestamp keeps the archive byte-identical across runs.
            info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = compression
            if compresslevel is not None and compression == zipfile.ZIP_DEFLATED:
                info._compresslevel = compresslevel
            info.external_attr = 0o600 << 16
            with path.open("rb") as handle:
                archive.writestr(info, handle.read())
    return {
        "entries": written,
        "raw_bytes": raw,
        "archive_bytes": out_path.stat().st_size,
    }


def _check_zip_member(info: zipfile.ZipInfo) -> str:
    """Validate one archive member without touching the filesystem."""

    if info.is_dir():
        raise ManifestError(f"payload archive must not contain directory entries: {info.filename!r}")
    relative = validate_rel_path(info.filename)
    if info.flag_bits & 0x1:
        raise ManifestError(f"payload archive is encrypted: {relative!r}")
    mode = (info.external_attr >> 16) & 0xFFFF
    if mode and stat.S_IFMT(mode) == stat.S_IFLNK:
        raise ManifestError(f"payload archive contains a symlink entry: {relative!r}")
    if info.file_size > MAX_FILE_BYTES:
        raise ManifestError(f"payload archive entry is too large: {relative!r}")
    if info.file_size > 0 and info.compress_size == 0:
        raise ManifestError(f"payload archive entry has an impossible size: {relative!r}")
    return relative


def read_payload_entries(
    archive_path: Path, expected: dict[str, dict]
) -> Iterator[tuple[str, bytes]]:
    """Yield ``(path, bytes)`` for each validated member that the plan expects.

    Deliberately does not use ``ZipFile.extractall`` and does not expose a
    generic extractor: every member name is validated, must be listed in the
    plan, and its bytes are returned to the caller instead of being written.
    """

    expected_keys = {path_collision_key(path): path for path in expected}
    seen: set[str] = set()
    with zipfile.ZipFile(archive_path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ManifestError("payload archive has too many entries")
        for info in infos:
            relative = _check_zip_member(info)
            key = path_collision_key(relative)
            if key in seen:
                raise ManifestError(f"payload archive has a duplicate entry: {relative!r}")
            seen.add(key)
            if key not in expected_keys:
                raise ManifestError(f"payload archive has an entry that is not in the plan: {relative!r}")
            data = archive.read(info)
            if len(data) != expected[relative]["size"]:
                raise PayloadMismatch(f"payload size does not match the manifest: {relative!r}")
            if hashlib.sha256(data).hexdigest() != expected[relative]["sha256"]:
                raise PayloadMismatch(f"payload hash does not match the manifest: {relative!r}")
            yield relative, data


# --------------------------------------------------------------------------- #
# Staged apply
# --------------------------------------------------------------------------- #
@dataclass
class StageResult:
    staging_root: Path
    delivered: int
    linked: int
    removed: int
    verified_files: int
    complete: bool
    # Sibling of the staging directory, never inside it, so the staged tree can
    # be compared byte-for-byte with the target manifest.
    complete_marker: Path | None = None


def stage_payload(
    base_root: Path,
    base_manifest: dict,
    target_manifest: dict,
    plan: Plan,
    payload_archive: Path,
    work_root: Path,
    *,
    staging_name: str = "staged",
    link_mode: str = "hardlink",
    allow_extra: bool = True,
) -> StageResult:
    """Materialise the target tree in *work_root* without touching *base_root*.

    Sequence:
      1. verify the base install against its manifest (hard gate, read-only);
      2. create a private staging directory under *work_root*;
      3. carry over every unchanged target file from the base tree;
      4. write only the payload's changed and added files;
      5. verify every staged file against the target manifest;
      6. write ``.complete`` last.

    Any failure removes the staging directory and re-raises, so a caller can
    never mistake a partial tree for a finished one. ``base_root`` is only read.
    """

    base_root = Path(base_root)
    work_root = Path(work_root)
    target_entries = {entry["path"]: entry for entry in target_manifest["files"]}
    deliverables = set(plan.deliverables)

    verification = verify_base(
        base_root, base_manifest, allow_extra=allow_extra, target_paths=deliverables
    )
    if not verification.ok:
        raise BaseMismatch(
            "the local install does not match the expected base manifest: "
            + json.dumps({k: v[:5] for k, v in verification.report().items() if k != "ok"})
        )

    work_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f"{staging_name}-", dir=work_root))
    try:
        linked = 0
        for relative in sorted(target_entries):
            if relative in deliverables:
                continue
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            _carry_over(base_root / relative, destination, link_mode)
            linked += 1

        # Read the archive exactly once; the entry set must equal the plan.
        delivered_paths: set[str] = set()
        for relative, data in read_payload_entries(payload_archive, target_entries):
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                destination.unlink()
            destination.write_bytes(data)
            delivered_paths.add(relative)

        missing = deliverables - delivered_paths
        if missing:
            raise PayloadMismatch(f"payload is missing planned files: {sorted(missing)[:5]}")

        verified = _verify_staged(staging, target_manifest)
        # Extra files the base had that the target no longer lists are simply
        # absent from the staged tree; staging never deletes from the base, so
        # the removal only takes effect when a real installer adopts the stage.
        marker = work_root / f"{staging.name}.complete"
        marker.write_bytes(
            canonical_manifest_bytes(
                {
                    "schema": SCHEMA,
                    "target_manifest_sha256": manifest_digest(target_manifest),
                    "delivered": len(delivered_paths),
                    "removed": len(plan.removed),
                }
            )
        )
        return StageResult(
            staging_root=staging,
            delivered=len(delivered_paths),
            linked=linked,
            removed=len(plan.removed),
            verified_files=verified,
            complete=True,
            complete_marker=marker,
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _carry_over(source: Path, destination: Path, link_mode: str) -> None:
    if _is_reparse(source):
        raise BaseMismatch(f"base file is a reparse point: {source}")
    if link_mode == "hardlink":
        try:
            os.link(source, destination)
            return
        except OSError:
            pass
    shutil.copy2(source, destination)


def _verify_staged(staging: Path, target_manifest: dict) -> int:
    verified = 0
    for entry in target_manifest["files"]:
        path = staging / entry["path"]
        if not path.is_file():
            raise PayloadMismatch(f"staged tree is missing {entry['path']!r}")
        if path.stat().st_size != entry["size"]:
            raise PayloadMismatch(f"staged size mismatch for {entry['path']!r}")
        if sha256_file(path) != entry["sha256"]:
            raise PayloadMismatch(f"staged hash mismatch for {entry['path']!r}")
        verified += 1
    return verified


def base_tree_fingerprint(root: Path) -> str:
    """Digest of every path/size/hash in a tree, used to prove it was not modified."""

    digest = hashlib.sha256()
    for relative, path, size in sorted(iter_payload_tree(root)):
        digest.update(f"{relative}\0{size}\0{sha256_file(path)}\n".encode("utf-8"))
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# Prototype envelope
# --------------------------------------------------------------------------- #
def validate_setup_interlock_protocol(value: object) -> int | None:
    """Return the Setup interlock protocol, or ``None`` when absent.

    The field is optional so every envelope written before it existed keeps
    working. When present it must be exactly :data:`SETUP_INTERLOCK_PROTOCOL`:
    a string ``"1"``, a boolean, a float or any other integer is a malformed
    capability and is refused rather than silently coerced. A future protocol
    gets a new constant; this client must not guess.
    """

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ManifestError(
            "setup_interlock_protocol must be the integer "
            f"{SETUP_INTERLOCK_PROTOCOL}, not {value!r}"
        )
    if value != SETUP_INTERLOCK_PROTOCOL:
        raise ManifestError(
            "setup_interlock_protocol names an unsupported protocol: "
            f"{value!r} (this build understands {SETUP_INTERLOCK_PROTOCOL})"
        )
    return value


def payload_envelope(
    base_manifest: dict,
    target_manifest: dict,
    plan: Plan,
    *,
    base_version: str,
    target_version: str,
    archive_bytes: int,
    setup_interlock_protocol: int | None = None,
) -> dict:
    """Self-describing sidecar describing one compact payload.

    This envelope is unsigned by itself. It is only meaningful when its digest is
    taken from signed release metadata (see ``clipper.update``), which is what
    binds it to a release.

    *setup_interlock_protocol* is emitted only when the caller proved that the
    exact target installer was compiled with the Setup interlock. Build tooling
    must derive it from the installer bytes, never from a version or filename.
    """

    protocol = validate_setup_interlock_protocol(setup_interlock_protocol)
    envelope = {
        "schema": SCHEMA,
        "kind": "clipper-update-payload",
        "product": PRODUCT,
        "base_version": base_version,
        "target_version": target_version,
        "base_manifest_sha256": manifest_digest(base_manifest),
        "target_manifest_sha256": manifest_digest(target_manifest),
        "plan": plan.summary(),
        "removed": list(plan.removed),
        "archive_bytes": archive_bytes,
        "target_manifest": target_manifest,
    }
    if protocol is not None:
        envelope["setup_interlock_protocol"] = protocol
    return envelope


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _cmd_build(args: argparse.Namespace) -> int:
    base_manifest = load_manifest(Path(args.base_manifest))
    target_manifest = build_manifest(Path(args.target_root), args.target_version,
                                     note="internal compact payload; not installable")
    plan = diff_manifests(base_manifest, target_manifest)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"clipper-payload-{plan.summary()['deliverables']}-files.zip"
    packed = build_payload(Path(args.target_root), plan, archive)
    envelope = payload_envelope(
        base_manifest,
        target_manifest,
        plan,
        base_version=base_manifest.get("version", "unknown"),
        target_version=args.target_version,
        archive_bytes=packed["archive_bytes"],
    )
    envelope_path = out / "payload.json"
    envelope_path.write_bytes(canonical_manifest_bytes(envelope))

    print(json.dumps({
        "plan": plan.summary(),
        "payload_zip_bytes": packed["archive_bytes"],
        "payload_zip_mb": round(packed["archive_bytes"] / 1048576, 2),
        "payload_raw_mb": round(packed["raw_bytes"] / 1048576, 2),
        "envelope_bytes": envelope_path.stat().st_size,
        "envelope_mb": round(envelope_path.stat().st_size / 1048576, 2),
        "total_mb": round(
            (packed["archive_bytes"] + envelope_path.stat().st_size) / 1048576, 2
        ),
        "full_installer_mb": 380.02,
        "saving_pct": round(
            100 * (1 - (packed["archive_bytes"] + envelope_path.stat().st_size) / (380.02 * 1048576)),
            2,
        ),
        "removed": plan.removed,
    }, indent=2))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    base_manifest = load_manifest(Path(args.base_manifest))
    result = verify_base(Path(args.base_root), base_manifest, allow_extra=not args.strict)
    print(json.dumps(result.report(), indent=2))
    return 0 if result.ok else 1


def _cmd_stage(args: argparse.Namespace) -> int:
    envelope = json.loads(Path(args.envelope).read_text(encoding="utf-8"))
    base_manifest = load_manifest(Path(args.base_manifest))
    target_manifest = envelope["target_manifest"]
    if manifest_digest(target_manifest) != envelope["target_manifest_sha256"]:
        raise ManifestError("embedded target manifest does not match its recorded digest")
    plan = diff_manifests(base_manifest, target_manifest)

    before = base_tree_fingerprint(Path(args.base_root))
    result = stage_payload(
        Path(args.base_root),
        base_manifest,
        target_manifest,
        plan,
        Path(args.payload),
        Path(args.work_root),
        staging_name=args.staging_name,
        link_mode=args.link_mode,
    )
    after = base_tree_fingerprint(Path(args.base_root))
    print(json.dumps({
        "staging_root": str(result.staging_root),
        "complete_marker": str(result.complete_marker),
        "delivered": result.delivered,
        "linked": result.linked,
        "removed": result.removed,
        "verified_files": result.verified_files,
        "complete": result.complete,
        "base_untouched": before == after,
    }, indent=2))
    return 0 if before == after else 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compact-update manifest tooling (internal; never installs anything)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="build a manifest diff and compact payload")
    build.add_argument("--base-manifest", required=True)
    build.add_argument("--target-root", required=True)
    build.add_argument("--target-version", required=True)
    build.add_argument("--out", required=True)
    build.set_defaults(func=_cmd_build)

    verify = sub.add_parser("verify", help="verify a base install against its manifest")
    verify.add_argument("--base-root", required=True)
    verify.add_argument("--base-manifest", required=True)
    verify.add_argument("--strict", action="store_true")
    verify.set_defaults(func=_cmd_verify)

    stage = sub.add_parser("stage", help="stage the target tree in a temp directory")
    stage.add_argument("--base-root", required=True)
    stage.add_argument("--base-manifest", required=True)
    stage.add_argument("--envelope", required=True)
    stage.add_argument("--payload", required=True)
    stage.add_argument("--work-root", required=True)
    stage.add_argument("--staging-name", default="staged")
    stage.add_argument("--link-mode", choices=("hardlink", "copy"), default="hardlink")
    stage.set_defaults(func=_cmd_stage)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
