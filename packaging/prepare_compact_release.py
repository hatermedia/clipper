"""Stage and verify compact-update release assets.

This is the official, opt-in bridge between a full release build and the compact
update mechanism in ``src/clipper/update.py``. It deliberately **never publishes,
never tags, and never downloads anything**. It works on a release directory that
already contains the installer and the same-build manifest emitted by
``build_installer.ps1 -EmitCompactManifest``, plus an *authenticated* previous
release payload supplied by the operator.

Asset names are the ones the shipped updater accepts (see
``update._PAYLOAD_NAME_RE`` and friends):

    ClipperPayload-<target>.zip
    ClipperPayload-<target>.json
    ClipperManifest-<base>.json

The base manifest is the only authority for the previous tree. This tool refuses
unless:

* the base payload tree matches that manifest exactly (no missing, changed or
  extra files);
* the manifest digest is listed in the previous release's checksums, and those
  checksums carry a valid Ed25519 signature from a supplied public key (or the
  operator explicitly accepts an unsigned base, in which case the result is
  marked non-releasable);
* the target manifest was generated from the exact payload tree NSIS packages
  (same build, no rebuild is assumed);
* the optional Setup interlock capability is derived only from the exact
  `ClipperSetup-<target>.exe`: its bytes must carry the NSIS compile-time
  marker and its SHA-256 must be the one listed in the versioned checksums;
* the compact archive contains exactly the plan's deliverables, at the sizes and
  hashes the target manifest records;
* the staged assets are listed in both checksum files, with no stale signature;
* the compact archive plus envelope are smaller than the full installer.

Offline signing is supported: pass ``--signing-key`` on the offline machine, or
stage unsigned and sign later with ``packaging/sign_release.py``. An unsigned or
unauthenticated result is reported as ``releasable: false``; nothing here
publishes an incomplete artifact.

Usage
-----
    python packaging/prepare_compact_release.py stage \
        --release-dir packaging/release \
        --version 0.9.9 --base-version 0.9.8 \
        --target-dist packaging/desktop-dist/Clipper \
        --target-manifest packaging/release/ClipperManifest-0.9.9.json \
        --base-payload C:/tmp/previous-payload \
        --base-manifest C:/tmp/previous-release/ClipperManifest-0.9.8.json \
        --base-checksums C:/tmp/previous-release/SHA256SUMS-0.9.8.txt \
        --base-signature C:/tmp/previous-release/SHA256SUMS-0.9.8.txt.sig \
        --base-public-key <hex>

    python packaging/prepare_compact_release.py verify ...same inputs...
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from clipper import signing, update  # noqa: E402
from clipper.update_manifest import (  # noqa: E402
    SETUP_INTERLOCK_MARKER,
    ManifestError,
    build_payload,
    canonical_manifest_bytes,
    diff_manifests,
    load_manifest,
    manifest_digest,
    payload_envelope,
    read_payload_entries,
    validate_setup_interlock_protocol,
    verify_base,
)
from check_payload_parity import (  # noqa: E402
    ParityError,
    build_release_manifest,
)

PAYLOAD_ZIP = "ClipperPayload-{version}.zip"
PAYLOAD_ENVELOPE = "ClipperPayload-{version}.json"
BASE_MANIFEST = "ClipperManifest-{version}.json"
INSTALLER = "ClipperSetup-{version}.exe"
VERSIONED_SUMS = "SHA256SUMS-{version}.txt"
GENERIC_SUMS = "SHA256SUMS.txt"

# Manifest assets are version-named. The target's own manifest (emitted by
# -EmitCompactManifest) is a base-release artifact, not part of a compact trio;
# only a *different, older* version is a compact base.
_MANIFEST_NAME_RE = re.compile(r"^ClipperManifest-(\d+(?:\.\d+)*)\.json$")


class CompactReleaseError(RuntimeError):
    """The compact release assets are incomplete, unauthenticated, or unsafe."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().lower()


def _installer_declares_setup_interlock(path: Path) -> bool:
    """True when the installer carries the compile-time interlock marker.

    ``packaging/clipper.nsi`` writes :data:`SETUP_INTERLOCK_MARKER` as a PE
    version-resource key only under ``/DCLIPPER_SETUP_INTERLOCK``. The marker
    lives in the exact installer bytes that the signed checksums will list, so
    it proves this artifact was compiled with the interlock instead of relying
    on a filename, a version number or an unsigned remote claim. The scan is
    streamed (a full installer is hundreds of megabytes) with a one-byte
    overlap so a marker split across chunks is still found.
    """

    needle = SETUP_INTERLOCK_MARKER.encode("utf-16-le")
    overlap = len(needle) - 1
    tail = b""
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                window = tail + block
                if needle in window:
                    return True
                tail = window[-overlap:] if overlap else b""
    except OSError as exc:
        raise CompactReleaseError(f"could not read installer {path}: {exc}") from exc
    return False


def _setup_interlock_protocol(
    release_dir: Path,
    version: str,
    checksums: dict[str, str],
) -> int | None:
    """Return 1 only for a checksum-bound installer built with the interlock.

    The target full installer is the artifact that may later run as Setup. A
    capability may be advertised only when *all* of these hold for this exact
    version's release directory:

    * ``ClipperSetup-<version>.exe`` exists;
    * its bytes carry the compile-time NSIS marker;
    * the versioned checksums (the file the release signature covers) list that
      exact basename with its exact SHA-256.

    Anything else yields ``None`` (legacy/manual only). A marker without a
    matching checksum entry, or a listed digest that does not match the file, is
    refused instead of silently downgraded, because the release directory is
    then internally inconsistent and cannot be published safely.
    """

    installer = release_dir / INSTALLER.format(version=version)
    if not installer.is_file() or installer.is_symlink():
        return None
    declared = _installer_declares_setup_interlock(installer)
    listed = checksums.get(installer.name.lower())
    actual = _sha256(installer)
    if listed is None:
        if declared:
            raise CompactReleaseError(
                f"{installer.name} was built with the Setup interlock but is not "
                "listed in the versioned checksums; rebuild with "
                "build_installer.ps1 so the signed checksums bind the installer"
            )
        return None
    if listed != actual:
        raise CompactReleaseError(
            f"{installer.name} does not match the versioned checksums "
            f"({listed} != {actual}); rebuild before staging compact assets"
        )
    return 1 if declared else None


def _read_key(path: Path) -> bytes:
    secret = bytes.fromhex(path.read_text(encoding="ascii").strip())
    if len(secret) != 32:
        raise CompactReleaseError(f"{path} is not a 32-byte hex Ed25519 seed")
    return secret


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CompactReleaseError(message)


def _parse_checksum_lines(raw: bytes, source: Path) -> list[tuple[str, str]]:
    """Parse the published ``<hash>  <name>`` format, preserving order.

    Deliberately as permissive about the name as the updater's own
    ``parse_checksums``: a release can carry unrelated lines (GPL corresponding
    sources), and this tool must preserve them byte-for-byte in spirit rather
    than reject the file.
    """

    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise CompactReleaseError(f"{source} is not an ASCII checksum file") from exc
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(.+)", line)
        if not match:
            raise CompactReleaseError(f"unparseable checksum line in {source}: {line!r}")
        digest = match.group(1).lower()
        name = match.group(2).strip()
        if name.lower() in seen:
            raise CompactReleaseError(f"duplicate checksum entry for {name} in {source}")
        seen.add(name.lower())
        entries.append((digest, name))
    return entries


def _checksum_map(entries: list[tuple[str, str]]) -> dict[str, str]:
    return {name.lower(): digest for digest, name in entries}


def _release_checksums(release_dir: Path, version: str) -> dict[str, str]:
    versioned = release_dir / VERSIONED_SUMS.format(version=version)
    _require(
        versioned.is_file(),
        f"{versioned.name} is missing; build the installer before staging assets",
    )
    return _checksum_map(_parse_checksum_lines(versioned.read_bytes(), versioned))


def _write_checksums(path: Path, entries: list[tuple[str, str]]) -> None:
    # Match the release scripts' ASCII line format; line endings are irrelevant
    # to both the updater and the workflow's parser, so keep them host-native.
    newline = "\r\n" if os.name == "nt" else "\n"
    payload = newline.join(f"{digest}  {name}" for digest, name in entries) + newline
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(payload.encode("ascii"))
    os.replace(temp, path)


def _replace_entries(
    entries: list[tuple[str, str]], replacements: dict[str, tuple[str, str]]
) -> list[tuple[str, str]]:
    """Replace/add entries by case-insensitive name, preserving other lines.

    ``replacements`` maps a lowercased name to ``(canonical_name, digest)`` so a
    newly added line keeps the conventional asset spelling.
    """

    replaced: set[str] = set()
    result: list[tuple[str, str]] = []
    for digest, name in entries:
        key = name.lower()
        if key in replacements:
            if key in replaced:
                continue
            canonical, replacement_digest = replacements[key]
            result.append((replacement_digest, canonical))
            replaced.add(key)
        else:
            result.append((digest, name))
    for key, (canonical, digest) in replacements.items():
        if key not in replaced:
            result.append((digest, canonical))
    return result


def _verify_checksums_signature(
    checksums: Path, signature: Path, public_keys: list[str], label: str
) -> bool:
    if not public_keys:
        raise CompactReleaseError(
            f"{label}: at least one --public-key is required to authenticate checksums"
        )
    text = checksums.read_bytes()
    signature_text = signature.read_bytes()
    if not update.verify_checksums_signature(text, signature_text, tuple(public_keys)):
        raise CompactReleaseError(
            f"{label}: {signature.name} is not a valid signature by the supplied key(s)"
        )
    return True


def authenticate_base(
    base_manifest_path: Path,
    base_payload: Path,
    base_checksums: Path,
    base_signature: Path | None,
    base_public_keys: list[str],
    allow_unsigned_base: bool,
) -> tuple[dict, bool]:
    """Load the previous manifest and prove it describes the supplied tree."""

    manifest = load_manifest(base_manifest_path)
    version = str(manifest.get("version") or "")
    _require(bool(version), "base manifest has no version")

    if not base_payload.is_dir():
        raise CompactReleaseError(f"base payload directory does not exist: {base_payload}")
    verification = verify_base(base_payload, manifest, allow_extra=False)
    if not verification.ok or verification.extra:
        detail = verification.report()
        raise CompactReleaseError(
            "the supplied previous payload is not the exact tree of its manifest: "
            + json.dumps({key: value for key, value in detail.items() if key != "ok"})
        )

    entries = _parse_checksum_lines(base_checksums.read_bytes(), base_checksums)
    expected_name = BASE_MANIFEST.format(version=version)
    listed = _checksum_map(entries).get(expected_name.lower())
    _require(
        listed is not None,
        f"{base_checksums.name} does not list the base manifest {expected_name}",
    )
    actual = hashlib.sha256(base_manifest_path.read_bytes()).hexdigest()
    _require(
        listed == actual,
        f"the base manifest digest does not match {base_checksums.name}: "
        f"{listed} != {actual}",
    )

    authenticated = False
    if base_signature is not None:
        authenticated = _verify_checksums_signature(
            base_checksums, base_signature, base_public_keys, "base release"
        )
    elif base_public_keys and not allow_unsigned_base:
        raise CompactReleaseError(
            "the base release checksums are unsigned; pass its .sig or "
            "--allow-unsigned-base for a non-releasable staging"
        )
    if not authenticated and not allow_unsigned_base:
        raise CompactReleaseError(
            "the base release is not authenticated; refusing to derive compact "
            "assets from it (use --allow-unsigned-base only for a non-releasable "
            "staging)"
        )
    return manifest, authenticated


def load_target_manifest(
    target_manifest_path: Path, target_dist: Path, version: str
) -> dict:
    """Require the manifest emitted by this build for the tree NSIS packages."""

    if not target_dist.is_dir():
        raise CompactReleaseError(f"target payload directory does not exist: {target_dist}")
    raw = target_manifest_path.read_bytes()
    manifest = load_manifest(target_manifest_path)
    expected = build_release_manifest(target_dist, version)
    if raw != canonical_manifest_bytes(manifest):
        raise CompactReleaseError(
            f"{target_manifest_path.name} is not in canonical form; it was edited "
            "after generation"
        )
    if str(manifest.get("version") or "") != version:
        raise CompactReleaseError(
            f"{target_manifest_path.name} is for version "
            f"{manifest.get('version')!r}, not {version!r}"
        )
    if canonical_manifest_bytes(manifest) != canonical_manifest_bytes(expected):
        raise CompactReleaseError(
            "the target manifest does not describe the exact payload tree NSIS "
            "packages; rebuild with build_installer.ps1 -EmitCompactManifest"
        )
    return manifest


def _validate_plan(plan) -> None:
    _require(bool(plan.deliverables), "the base and target trees are identical; nothing to ship")
    for relative in plan.deliverables:
        _require(
            relative not in update.INSTALLER_GENERATED_FILES,
            f"the compact plan would overwrite an installer-generated file: {relative}",
        )
    for relative in plan.removed:
        _require(
            relative.startswith("_internal/")
            or relative in update.INSTALLER_GENERATED_FILES,
            f"the compact plan would remove a path outside the app bundle: {relative}",
        )


def _build_assets(
    target_dist: Path,
    target_manifest: dict,
    base_manifest: dict,
    version: str,
    base_version: str,
    work: Path,
    setup_interlock_protocol: int | None = None,
) -> tuple[Path, Path, dict, dict]:
    plan = diff_manifests(base_manifest, target_manifest)
    _validate_plan(plan)
    archive = work / PAYLOAD_ZIP.format(version=version)
    packed = build_payload(target_dist, plan, archive)
    envelope = payload_envelope(
        base_manifest,
        target_manifest,
        plan,
        base_version=base_version,
        target_version=version,
        archive_bytes=packed["archive_bytes"],
        setup_interlock_protocol=setup_interlock_protocol,
    )
    envelope_path = work / PAYLOAD_ENVELOPE.format(version=version)
    envelope_path.write_bytes(canonical_manifest_bytes(envelope))
    return archive, envelope_path, envelope, packed


def _validate_archive(
    archive: Path,
    target_manifest: dict,
    plan,
    envelope: dict,
    version: str,
    base_version: str,
) -> None:
    """Prove the archive, envelope, and plan agree with the updater's contract."""

    expected_entries = {entry["path"]: entry for entry in target_manifest["files"]}
    deliverable_set = set(plan.deliverables)
    seen: set[str] = set()
    for relative, _data in read_payload_entries(archive, expected_entries):
        seen.add(relative)
    _require(
        seen == deliverable_set,
        "the compact archive entries do not equal the plan's deliverables: "
        f"missing {sorted(deliverable_set - seen)[:5]}, "
        f"extra {sorted(seen - deliverable_set)[:5]}",
    )

    _require(
        str(envelope.get("target_version", "")) == version,
        "the envelope does not name this target version",
    )
    _require(
        str(envelope.get("base_version", "")) == base_version,
        "the envelope does not name this base version",
    )
    _require(
        envelope.get("target_manifest_sha256") == manifest_digest(target_manifest),
        "the envelope's target manifest digest does not match",
    )
    embedded = envelope.get("target_manifest")
    _require(isinstance(embedded, dict), "the envelope has no embedded target manifest")
    _require(
        manifest_digest(embedded) == envelope.get("target_manifest_sha256"),
        "the envelope's embedded target manifest does not match its digest",
    )
    _require(
        canonical_manifest_bytes(embedded) == canonical_manifest_bytes(target_manifest),
        "the envelope's embedded manifest is not the same-build target manifest",
    )

    size = archive.stat().st_size
    _require(size > 0, "the compact archive is empty")
    _require(
        size <= update.MAX_PAYLOAD_BYTES,
        f"the compact archive exceeds MAX_PAYLOAD_BYTES ({size} bytes)",
    )
    envelope_size = len(canonical_manifest_bytes(envelope))
    _require(
        envelope_size <= update.MAX_ENVELOPE_BYTES,
        f"the envelope exceeds MAX_ENVELOPE_BYTES ({envelope_size} bytes)",
    )
    _require(
        len(canonical_manifest_bytes(target_manifest)) <= update.MAX_MANIFEST_BYTES,
        "the target manifest exceeds MAX_MANIFEST_BYTES",
    )


def _asset_names(version: str, base_version: str) -> tuple[str, str, str]:
    names = (
        PAYLOAD_ZIP.format(version=version),
        PAYLOAD_ENVELOPE.format(version=version),
        BASE_MANIFEST.format(version=base_version),
    )
    # Validate against the updater's own patterns so a name change there cannot
    # silently diverge from what this tool stages.
    _require(
        bool(update._PAYLOAD_NAME_RE.fullmatch(names[0])),
        f"payload archive name is not accepted by the updater: {names[0]}",
    )
    _require(
        bool(update._PAYLOAD_ENVELOPE_NAME_RE.fullmatch(names[1])),
        f"payload envelope name is not accepted by the updater: {names[1]}",
    )
    _require(
        bool(update._BASE_MANIFEST_NAME_RE.fullmatch(names[2])),
        f"base manifest name is not accepted by the updater: {names[2]}",
    )
    return names


def _manifest_assets(release_dir: Path) -> dict[str, str]:
    """Return {manifest filename: version} for real files in *release_dir*.

    Symlinks are ignored: this tool reads and prunes regular build outputs only,
    never a link that could point at an unrelated tree.
    """

    found: dict[str, str] = {}
    for entry in sorted(release_dir.iterdir()):
        if not entry.is_file() or entry.is_symlink():
            continue
        match = _MANIFEST_NAME_RE.fullmatch(entry.name)
        if match:
            found[entry.name] = match.group(1)
    return found


def _prune_stale_manifests(release_dir: Path, keep: set[str]) -> list[str]:
    """Remove version-named manifests that are neither the target nor the base.

    Re-staging a successor after changing the base version used to leave the old
    base manifest and its checksum line behind, so a later publish could upload
    two "base" manifests. The cleanup is deliberately narrow: only regular files
    matching ``ClipperManifest-<version>.json``, only in the release directory,
    and never the target's own manifest or the current base.
    """

    removed: list[str] = []
    for name, _version in _manifest_assets(release_dir).items():
        if name in keep:
            continue
        entry = release_dir / name
        if entry.is_symlink():  # defensive; filtered above
            continue
        entry.unlink()
        removed.append(name)
    return removed


def _stage_outputs(
    release_dir: Path,
    version: str,
    base_version: str,
    archive: Path,
    envelope_path: Path,
    base_manifest_path: Path,
    signing_key: Path | None,
) -> dict:
    names = _asset_names(version, base_version)
    release_dir.mkdir(parents=True, exist_ok=True)
    targets = {
        names[0]: archive,
        names[1]: envelope_path,
        names[2]: base_manifest_path,
    }
    for name, source in targets.items():
        destination = release_dir / name
        if source.resolve() != destination.resolve():
            shutil.copyfile(source, destination)

    # Keep the target's own manifest (it is the base for the next release) and
    # the current base; drop any manifest left from an earlier staging run.
    stale_manifests = _prune_stale_manifests(
        release_dir, {names[2], BASE_MANIFEST.format(version=version)}
    )

    versioned = release_dir / VERSIONED_SUMS.format(version=version)
    _require(
        versioned.is_file(),
        f"{versioned.name} is missing; build the installer before staging assets",
    )
    generic = release_dir / GENERIC_SUMS
    _require(
        generic.is_file(),
        f"{generic.name} is missing; build the installer before staging assets",
    )

    # A .sig for an earlier checksum file must never look current next to the
    # rewritten file; the build scripts remove the same pair.
    versioned_sig = versioned.with_name(versioned.name + ".sig")
    generic_sig = generic.with_name(generic.name + ".sig")
    versioned_sig.unlink(missing_ok=True)
    generic_sig.unlink(missing_ok=True)

    replacements = {
        name.lower(): (name, _sha256(release_dir / name)) for name in names
    }
    stale_lower = {name.lower() for name in stale_manifests}
    for sums in (versioned, generic):
        entries = _parse_checksum_lines(sums.read_bytes(), sums)
        if stale_lower:
            entries = [
                (digest, name)
                for digest, name in entries
                if name.lower() not in stale_lower
            ]
        entries = _replace_entries(entries, replacements)
        _write_checksums(sums, entries)

    signed = False
    if signing_key is not None:
        secret = _read_key(signing_key)
        versioned_sig.write_text(
            signing.sign(secret, versioned.read_bytes()).hex() + "\n",
            encoding="ascii",
        )
        signed = True

    return {
        "assets": [
            {"name": name, "sha256": _sha256(release_dir / name)} for name in names
        ],
        "target_signed": signed,
        "removed_stale_manifests": stale_manifests,
    }


def verify_publish_ready(
    release_dir: Path,
    version: str,
    *,
    public_keys: list[str],
) -> dict:
    """Refuse unless this release may be published with authenticated checksums.

    This is the gate for the *bootstrap* full release as well as any later
    compact release. Two independent requirements:

    1. the build pins the release key: ``UPDATE_PUBLIC_KEYS`` must contain the
       supplied public key, because that is what ships inside the app. A release
       signed by a key no shipped build trusts is not publishable;
    2. the versioned checksums carry a valid Ed25519 signature from that key.

    It never signs, uploads, or builds. It only decides whether the artifacts in
    ``release_dir`` are ready to hand to a human publisher.
    """

    for key in public_keys:
        try:
            bytes.fromhex(key.strip())
        except ValueError as exc:
            raise CompactReleaseError(f"not a hex public key: {key!r}") from exc
    pinned = tuple(key.strip().lower() for key in update.UPDATE_PUBLIC_KEYS)
    _require(
        bool(pinned),
        "UPDATE_PUBLIC_KEYS is empty in this checkout; the shipped build cannot "
        "verify any release, so nothing may be published from it",
    )
    supplied = tuple(key.strip().lower() for key in public_keys)
    _require(bool(supplied), "at least one --public-key is required")
    for key in supplied:
        _require(
            key in pinned,
            "the supplied public key is not pinned in UPDATE_PUBLIC_KEYS; a "
            "release signed by it would be refused by every shipped build",
        )

    versioned = release_dir / VERSIONED_SUMS.format(version=version)
    _require(versioned.is_file(), f"versioned checksums are missing: {versioned.name}")
    signature = versioned.with_name(versioned.name + ".sig")
    _require(
        signature.is_file(),
        f"{signature.name} is missing; sign {versioned.name} offline before publishing",
    )
    _verify_checksums_signature(versioned, signature, list(supplied), "publish gate")

    # Both checksum files must describe the same artifacts, exactly as the
    # release workflow's validation step already requires.
    generic = release_dir / GENERIC_SUMS
    _require(generic.is_file(), f"generic checksums are missing: {generic.name}")
    versioned_map = _checksum_map(_parse_checksum_lines(versioned.read_bytes(), versioned))
    generic_map = _checksum_map(_parse_checksum_lines(generic.read_bytes(), generic))
    _require(
        versioned_map == generic_map,
        "SHA256SUMS.txt and the versioned checksum file describe different artifacts",
    )
    for name in (INSTALLER.format(version=version),):
        _require(
            name.lower() in versioned_map,
            f"the signed checksums do not list {name}",
        )
        _require(
            (release_dir / name).is_file(),
            f"release artifact is missing: {name}",
        )

    target_manifest = BASE_MANIFEST.format(version=version)
    manifests = _manifest_assets(release_dir)
    payload_names = (
        PAYLOAD_ZIP.format(version=version),
        PAYLOAD_ENVELOPE.format(version=version),
    )
    payload_present = [name for name in payload_names if (release_dir / name).is_file()]
    target_v = update.parse_version(version)
    older_bases = sorted(
        (name, v)
        for name, v in manifests.items()
        if v != version and update.parse_version(v) < target_v
    )
    other_bases = [
        name for name, v in manifests.items() if v != version and name not in {
            b[0] for b in older_bases
        }
    ]

    # The target's own same-build manifest is *not* a compact asset. It is the
    # normal base-release artifact (and the base for the next release), so a full
    # 0.9.10 directory with only that manifest must pass this gate. A compact
    # successor is recognized by its payload archive/envelope or by a distinct,
    # older base manifest, and then all three are required.
    compact_present = bool(payload_present) or bool(older_bases) or bool(other_bases)
    base_name: str | None = None
    if compact_present:
        _require(
            len(payload_present) == len(payload_names),
            "a partial compact asset set is staged: the payload archive and "
            "envelope must both exist (or neither)",
        )
        _require(
            bool(older_bases),
            "the compact asset set has no distinct older base manifest; "
            f"ClipperManifest-{version}.json is this build's own manifest, not a base",
        )
        _require(
            len(older_bases) == 1 and not other_bases,
            "the release directory contains multiple or non-monotonic base "
            "manifests; remove the stale manifests before publishing",
        )
        base_name = older_bases[0][0]
        for name in (*payload_names, base_name):
            _require(
                name.lower() in versioned_map,
                f"the signed checksums do not list {name}",
            )
            _require(
                (release_dir / name).is_file(),
                f"compact release artifact is missing: {name}",
            )

    own_present = target_manifest in manifests
    if own_present:
        _require(
            target_manifest.lower() in versioned_map,
            f"the signed checksums do not list this build's own manifest "
            f"{target_manifest}",
        )

    # A staged envelope that advertises the Setup interlock must be backed by
    # the exact installer whose digest the same signed checksums list, and that
    # installer must carry the compile-time marker. This is the last gate before
    # a human publishes; no version or filename is allowed to stand in for it.
    interlock_protocol: int | None = None
    envelope_path = release_dir / payload_names[1]
    if envelope_path.is_file():
        try:
            envelope = json.loads(envelope_path.read_bytes().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CompactReleaseError(
                f"{envelope_path.name} is not valid JSON: {exc}"
            ) from exc
        _require(isinstance(envelope, dict), "the payload envelope is not a JSON object")
        declared = validate_setup_interlock_protocol(
            envelope.get("setup_interlock_protocol")
        )
        bound = _setup_interlock_protocol(release_dir, version, versioned_map)
        _require(
            declared is None or declared == bound,
            "the signed envelope advertises a Setup interlock that the signed "
            "installer does not provide; do not publish this set",
        )
        interlock_protocol = declared

    return {
        "ok": True,
        "version": version,
        "pinned_keys": len(pinned),
        "signature_verified": True,
        "checksum_entries": len(versioned_map),
        "compact_assets_present": compact_present,
        "own_manifest_present": own_present,
        "base_manifest": base_name,
        "setup_interlock_protocol": interlock_protocol,
    }


def _cmd_publish_check(args: argparse.Namespace) -> int:
    version = str(args.version).strip().lstrip("vV")
    update.parse_version(version)
    report = verify_publish_ready(
        args.release_dir, version, public_keys=list(args.public_key)
    )
    print(json.dumps(report, indent=2))
    return 0


def _adopt_release_dir(release_dir: Path, scratch: Path, work: Path) -> Path:
    """Make *release_dir* mirror *scratch*, returning a backup of the old tree.

    The backup is kept under *work*, which the caller removes on success. A
    failure during the swap restores the backup and re-raises, so the operator's
    release directory is either the old set or the fully verified new set.
    """

    backup = work / "release-backup"
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    shutil.copytree(release_dir, backup)
    try:
        _mirror(scratch, release_dir)
        return backup
    except BaseException:
        _mirror(backup, release_dir)
        raise


def _restore_release_dir(release_dir: Path, backup: Path) -> None:
    try:
        _mirror(backup, release_dir)
    except OSError:
        print(
            f"error: could not restore {release_dir} from {backup}; the backup is intact",
            file=sys.stderr,
        )


def _mirror(source: Path, destination: Path) -> None:
    """Copy *source* tree over *destination*, removing stale files.

    Directories are never removed recursively: this tool may rewrite files in a
    release directory, but it must not delete a tree it did not create. A stale
    directory entry is left in place and reported instead.
    """

    present = {entry.name for entry in source.iterdir()}
    for entry in list(destination.iterdir()):
        if entry.name in present:
            continue
        if entry.is_dir():
            print(
                f"warning: leaving stale directory {entry} in the release directory",
                file=sys.stderr,
            )
            continue
        entry.unlink()
    for entry in source.iterdir():
        target = destination / entry.name
        if entry.is_dir():
            shutil.copytree(entry, target, dirs_exist_ok=True)
        else:
            shutil.copyfile(entry, target)


def _check_existing_outputs(
    release_dir: Path,
    version: str,
    base_version: str,
    target_manifest: dict,
    base_manifest: dict,
    target_dist: Path,
    work: Path,
    base_manifest_path: Path,
    setup_interlock_protocol: int | None = None,
) -> dict:
    """Recompute the assets from the trees and compare with what is staged."""

    names = _asset_names(version, base_version)
    for name in names:
        _require((release_dir / name).is_file(), f"staged asset is missing: {name}")

    expected_archive, expected_envelope, envelope, packed = _build_assets(
        target_dist,
        target_manifest,
        base_manifest,
        version,
        base_version,
        work,
        setup_interlock_protocol,
    )
    plan = diff_manifests(base_manifest, target_manifest)
    _validate_archive(
        expected_archive, target_manifest, plan, envelope, version, base_version
    )

    staged_archive = release_dir / names[0]
    staged_envelope = release_dir / names[1]
    _require(
        _sha256(expected_archive) == _sha256(staged_archive),
        "the staged payload archive is not the deterministic build of the "
        "supplied target tree",
    )
    _require(
        expected_envelope.read_bytes() == staged_envelope.read_bytes(),
        "the staged envelope is not the deterministic envelope for this plan",
    )
    # The staged base manifest must be the authenticated bytes themselves, not a
    # re-serialisation: the previous release's checksums describe those bytes.
    _require(
        (release_dir / names[2]).read_bytes() == Path(base_manifest_path).read_bytes(),
        "the staged base manifest is not byte-identical to the authenticated one",
    )

    versioned = release_dir / VERSIONED_SUMS.format(version=version)
    generic = release_dir / GENERIC_SUMS
    replacements = {
        name.lower(): (name, _sha256(release_dir / name)) for name in names
    }
    for sums in (versioned, generic):
        entries = _parse_checksum_lines(sums.read_bytes(), sums)
        listing = _checksum_map(entries)
        for name, digest in replacements.values():
            _require(
                listing.get(name.lower()) == digest,
                f"{sums.name} does not list {name} with its staged digest",
            )

    installer = release_dir / INSTALLER.format(version=version)
    installer_bytes = installer.stat().st_size if installer.is_file() else None
    compact_bytes = staged_archive.stat().st_size + staged_envelope.stat().st_size
    if installer_bytes is not None:
        _require(
            compact_bytes < installer_bytes,
            "the compact asset set is not smaller than the full installer "
            f"({compact_bytes} >= {installer_bytes} bytes)",
        )

    return {
        "plan": plan.summary(),
        "removed": list(plan.removed),
        "setup_interlock_protocol": setup_interlock_protocol,
        "payload_bytes": staged_archive.stat().st_size,
        "envelope_bytes": staged_envelope.stat().st_size,
        "compact_bytes": compact_bytes,
        "installer_bytes": installer_bytes,
        "saving_pct": (
            round(100 * (1 - compact_bytes / installer_bytes), 2)
            if installer_bytes
            else None
        ),
        "payload_entries": packed["entries"],
        "payload_raw_bytes": packed["raw_bytes"],
    }


def _target_authentication(
    release_dir: Path,
    version: str,
    public_keys: list[str],
    signature: Path | None,
    allow_unsigned: bool,
) -> bool:
    versioned = release_dir / VERSIONED_SUMS.format(version=version)
    versioned_sig = signature or versioned.with_name(versioned.name + ".sig")
    if versioned_sig.is_file():
        return _verify_checksums_signature(
            versioned, versioned_sig, public_keys, "target release"
        )
    if allow_unsigned:
        return False
    raise CompactReleaseError(
        "the staged target checksums are unsigned; sign them offline with "
        "packaging/sign_release.py or pass --allow-unsigned for a structural check"
    )


def verify_staged_assets(
    release_dir: Path,
    version: str,
    base_version: str,
    public_keys: list[str],
    allow_unsigned: bool,
) -> dict:
    """Structurally verify a staged compact asset set without a base tree.

    This is the CI-facing gate. It proves the three assets exist under the exact
    names the updater accepts, that the archive matches the target manifest
    embedded in the envelope, that both checksum files list all three, and that
    the versioned checksums carry a valid signature. It cannot prove the base
    *tree* (that requires the install itself); ``plan_compact_update`` does that
    again at runtime, so this gate only decides what may be published.
    """

    names = _asset_names(version, base_version)
    for name in names:
        _require((release_dir / name).is_file(), f"staged asset is missing: {name}")

    base_manifest = load_manifest(release_dir / names[2])
    _require(
        str(base_manifest.get("version") or "") == base_version,
        f"the staged base manifest is for {base_manifest.get('version')!r}, "
        f"not {base_version!r}",
    )

    try:
        envelope = json.loads((release_dir / names[1]).read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CompactReleaseError(f"{names[1]} is not valid JSON: {exc}") from exc
    _require(isinstance(envelope, dict), "the payload envelope is not a JSON object")
    declared_protocol = validate_setup_interlock_protocol(
        envelope.get("setup_interlock_protocol")
    )
    bound_protocol = _setup_interlock_protocol(
        release_dir, version, _release_checksums(release_dir, version)
    )
    _require(
        declared_protocol is None or declared_protocol == bound_protocol,
        "the envelope advertises a Setup interlock that this release's signed "
        "installer does not provide; rebuild the installer with "
        "build_installer.ps1 -SetupInterlock and re-stage the envelope",
    )
    target_manifest = envelope.get("target_manifest")
    _require(isinstance(target_manifest, dict), "the envelope has no embedded target manifest")
    _require(
        envelope.get("target_manifest_sha256") == manifest_digest(target_manifest),
        "the envelope's embedded target manifest does not match its digest",
    )
    _require(
        envelope.get("base_manifest_sha256")
        == hashlib.sha256(
            canonical_manifest_bytes(base_manifest)
        ).hexdigest(),
        "the envelope does not describe the staged base manifest",
    )

    plan = diff_manifests(base_manifest, target_manifest)
    _validate_plan(plan)
    _validate_archive(
        release_dir / names[0],
        target_manifest,
        plan,
        envelope,
        version,
        base_version,
    )

    replacements = {
        name.lower(): (name, _sha256(release_dir / name)) for name in names
    }
    versioned = release_dir / VERSIONED_SUMS.format(version=version)
    generic = release_dir / GENERIC_SUMS
    for sums in (versioned, generic):
        _require(sums.is_file(), f"checksum file is missing: {sums.name}")
        listing = _checksum_map(_parse_checksum_lines(sums.read_bytes(), sums))
        for name, digest in replacements.values():
            _require(
                listing.get(name.lower()) == digest,
                f"{sums.name} does not list {name} with its staged digest",
            )

    authenticated = False
    versioned_sig = versioned.with_name(versioned.name + ".sig")
    if versioned_sig.is_file():
        authenticated = _verify_checksums_signature(
            versioned, versioned_sig, public_keys, "target release"
        )
    elif not allow_unsigned:
        raise CompactReleaseError(
            "the staged target checksums are unsigned; sign them offline with "
            "packaging/sign_release.py or pass --allow-unsigned for a structural check"
        )

    installer = release_dir / INSTALLER.format(version=version)
    installer_bytes = installer.stat().st_size if installer.is_file() else None
    compact_bytes = (
        (release_dir / names[0]).stat().st_size
        + (release_dir / names[1]).stat().st_size
    )
    if installer_bytes is not None:
        _require(
            compact_bytes < installer_bytes,
            "the compact asset set is not smaller than the full installer "
            f"({compact_bytes} >= {installer_bytes} bytes)",
        )

    return {
        "ok": True,
        "version": version,
        "base_version": base_version,
        "target_authenticated": authenticated,
        "releasable": authenticated,
        "setup_interlock_protocol": declared_protocol,
        "assets": [
            {"name": canonical, "sha256": digest}
            for canonical, digest in replacements.values()
        ],
        "plan": plan.summary(),
        "removed": list(plan.removed),
        "compact_bytes": compact_bytes,
        "installer_bytes": installer_bytes,
        "saving_pct": (
            round(100 * (1 - compact_bytes / installer_bytes), 2)
            if installer_bytes
            else None
        ),
    }


def _cmd_verify_staged(args: argparse.Namespace) -> int:
    version = str(args.version).strip().lstrip("vV")
    base_version = str(args.base_version).strip().lstrip("vV")
    update.parse_version(version)
    update.parse_version(base_version)
    _require(
        update.parse_version(base_version) < update.parse_version(version),
        "--base-version must be older than --version",
    )
    report = verify_staged_assets(
        args.release_dir,
        version,
        base_version,
        list(args.public_key),
        bool(args.allow_unsigned),
    )
    print(json.dumps(report, indent=2))
    return 0


def _common_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--base-version", required=True)
    parser.add_argument("--target-dist", type=Path, required=True)
    parser.add_argument("--target-manifest", type=Path, required=True)
    parser.add_argument("--base-payload", type=Path, required=True)
    parser.add_argument("--base-manifest", type=Path, required=True)
    parser.add_argument("--base-checksums", type=Path, required=True)
    parser.add_argument("--base-signature", type=Path)
    parser.add_argument("--base-public-key", action="append", default=[])
    parser.add_argument(
        "--allow-unsigned-base",
        action="store_true",
        help="stage from a previous release without a signature (non-releasable)",
    )
    parser.add_argument("--public-key", action="append", default=[])
    parser.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="structural verification even without a signed target checksums file",
    )


def _prepare(args: argparse.Namespace) -> tuple[dict, bool]:
    version = str(args.version).strip().lstrip("vV")
    base_version = str(args.base_version).strip().lstrip("vV")
    update.parse_version(version)
    update.parse_version(base_version)
    _require(
        update.parse_version(base_version) < update.parse_version(version),
        "--base-version must be older than --version",
    )

    base_manifest, base_authenticated = authenticate_base(
        args.base_manifest,
        args.base_payload,
        args.base_checksums,
        args.base_signature,
        list(args.base_public_key),
        bool(args.allow_unsigned_base),
    )
    _require(
        str(base_manifest.get("version") or "") == base_version,
        f"the base manifest is for {base_manifest.get('version')!r}, not {base_version!r}",
    )
    target_manifest = load_target_manifest(
        args.target_manifest, args.target_dist, version
    )
    return {
        "version": version,
        "base_version": base_version,
        "base_manifest": base_manifest,
        "target_manifest": target_manifest,
        "base_authenticated": base_authenticated,
    }, base_authenticated


def _cmd_stage(args: argparse.Namespace) -> int:
    prepared, base_authenticated = _prepare(args)
    version = prepared["version"]
    base_version = prepared["base_version"]
    protocol = _setup_interlock_protocol(
        args.release_dir,
        version,
        _release_checksums(args.release_dir, version),
    )
    work = Path(tempfile.mkdtemp(prefix="clipper-compact-stage-"))
    backup: Path | None = None
    try:
        archive, envelope_path, envelope, packed = _build_assets(
            args.target_dist,
            prepared["target_manifest"],
            prepared["base_manifest"],
            version,
            base_version,
            work,
            protocol,
        )
        plan = diff_manifests(prepared["base_manifest"], prepared["target_manifest"])
        _validate_archive(
            archive,
            prepared["target_manifest"],
            plan,
            envelope,
            version,
            base_version,
        )
        # Stage into a scratch copy of the release directory first, prove the
        # whole set in that copy, and only then adopt it. A failure can never
        # leave the operator's release directory half rewritten.
        scratch = work / "release"
        shutil.copytree(args.release_dir, scratch)
        staged = _stage_outputs(
            scratch,
            version,
            base_version,
            archive,
            envelope_path,
            args.base_manifest,
            args.signing_key,
        )
        details = _check_existing_outputs(
            scratch,
            version,
            base_version,
            prepared["target_manifest"],
            prepared["base_manifest"],
            args.target_dist,
            work / "rebuild",
            args.base_manifest,
            protocol,
        )
        target_authenticated = _target_authentication(
            scratch,
            version,
            list(args.public_key),
            None,
            bool(args.allow_unsigned),
        )
        backup = _adopt_release_dir(args.release_dir, scratch, work)
        report = {
            "ok": True,
            "version": version,
            "base_version": base_version,
            "assets": staged["assets"],
            "base_authenticated": base_authenticated,
            "target_authenticated": target_authenticated,
            "releasable": bool(base_authenticated and target_authenticated),
            **details,
            "payload_zip_bytes": packed["archive_bytes"],
        }
        print(json.dumps(report, indent=2))
        return 0
    except BaseException:
        if backup is not None:
            _restore_release_dir(args.release_dir, backup)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _cmd_verify(args: argparse.Namespace) -> int:
    prepared, _base_authenticated = _prepare(args)
    protocol = _setup_interlock_protocol(
        args.release_dir,
        prepared["version"],
        _release_checksums(args.release_dir, prepared["version"]),
    )
    work = Path(tempfile.mkdtemp(prefix="clipper-compact-verify-"))
    try:
        details = _check_existing_outputs(
            args.release_dir,
            prepared["version"],
            prepared["base_version"],
            prepared["target_manifest"],
            prepared["base_manifest"],
            args.target_dist,
            work,
            args.base_manifest,
            protocol,
        )
        target_authenticated = _target_authentication(
            args.release_dir,
            prepared["version"],
            list(args.public_key),
            None,
            bool(args.allow_unsigned),
        )
        report = {
            "ok": True,
            "version": prepared["version"],
            "base_version": prepared["base_version"],
            "base_authenticated": prepared["base_authenticated"],
            "target_authenticated": target_authenticated,
            "releasable": bool(
                prepared["base_authenticated"] and target_authenticated
            ),
            **details,
        }
        print(json.dumps(report, indent=2))
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Stage or verify compact release assets from an authenticated "
            "previous payload. Never publishes."
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)
    stage = sub.add_parser("stage", help="build and stage the compact assets")
    _common_inputs(stage)
    stage.add_argument(
        "--signing-key",
        type=Path,
        help="offline Ed25519 seed file; omit to stage unsigned for later signing",
    )
    stage.set_defaults(func=_cmd_stage)
    verify = sub.add_parser("verify", help="verify staged assets against the input trees")
    _common_inputs(verify)
    verify.set_defaults(func=_cmd_verify)
    staged = sub.add_parser(
        "verify-staged",
        help="CI gate: verify staged assets without the previous payload tree",
    )
    staged.add_argument("--release-dir", type=Path, required=True)
    staged.add_argument("--version", required=True)
    staged.add_argument("--base-version", required=True)
    staged.add_argument("--public-key", action="append", default=[])
    staged.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="structural verification even without a signed target checksums file",
    )
    staged.set_defaults(func=_cmd_verify_staged)
    publish = sub.add_parser(
        "publish-check",
        help="refuse unless the release key is pinned and the checksums are signed",
    )
    publish.add_argument("--release-dir", type=Path, required=True)
    publish.add_argument("--version", required=True)
    publish.add_argument("--public-key", action="append", default=[], required=True)
    publish.set_defaults(func=_cmd_publish_check)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (CompactReleaseError, ManifestError, ParityError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
