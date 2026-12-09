"""Verified recovery for an interrupted compact activation.

Purpose
-------
A staged compact update replaces the install directory by renaming it aside. If
the process dies between the two renames, the install path is empty and only the
backup holds a runnable tree. Something outside the install directory has to put
it back.

This module is that recovery step, and it is deliberately strict:

* The backup is only used when it matches a **trusted, signed release manifest**:
  the manifest's SHA-256 must appear in the signed ``SHA256SUMS`` file, and the
  Ed25519 signature must verify with a configured public key. ``BUILD_INFO`` and
  file markers are never sufficient evidence on their own.
* Every relative path in the manifest is validated and must resolve inside the
  install root. Nothing outside the install or transaction root is read, moved,
  or written.
* Fail-closed: a missing, corrupt, unsigned, or unverifiable manifest means no
  move at all. The backup is left exactly where it is.
* No deletion, ever. Recovery only performs renames.
* Reuses the existing signing and checksum code in this package
  (``clipper.signing`` / ``clipper.update``). No cryptography is implemented here.

This module performs no network I/O: the signed inputs must already be on disk
from the download that produced the pending update.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .signing import parse_signature, verify as verify_ed25519
from .update import parse_checksums
from .update_manifest import (
    ManifestError,
    load_manifest_bytes,
    manifest_digest,
    validate_rel_path,
)

# Files that live in the install root but are not described by a payload
# manifest. They are tolerated when comparing a backup, never required.
INSTALLER_GENERATED = frozenset({"Uninstall.exe"})

MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_CHECKSUMS_BYTES = 1024 * 1024
MAX_SIGNATURE_BYTES = 4096


class RecoveryRefused(RuntimeError):
    """Recovery cannot proceed safely. Nothing was changed."""


class RecoveryTrustError(RecoveryRefused):
    """The backup could not be tied to a trusted signed manifest."""


@dataclass(frozen=True)
class TrustedInputs:
    """The exact signed files recovery is allowed to rely on."""

    manifest_path: Path
    checksums_path: Path
    signature_path: Path


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _read_bounded(path: Path, limit: int) -> bytes:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RecoveryTrustError(f"cannot read {path.name}") from exc
    if size > limit:
        raise RecoveryTrustError(f"{path.name} is unexpectedly large")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise RecoveryTrustError(f"cannot read {path.name}") from exc


def _path_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def verify_signed_manifest(
    inputs: TrustedInputs,
    public_keys: Iterable[str],
) -> dict:
    """Return the manifest only when it is listed in a validly signed checksums file.

    Raises :class:`RecoveryTrustError` for any failure. There is no fallback:
    an unsigned or mismatched manifest never authorises a recovery.
    """

    keys = tuple(k.strip() for k in public_keys if str(k).strip())
    if not keys:
        raise RecoveryTrustError("no trusted public key is configured")

    for path in (inputs.manifest_path, inputs.checksums_path, inputs.signature_path):
        if not path.is_file():
            raise RecoveryTrustError(f"missing trusted input: {path.name}")
        if _is_reparse(path):
            raise RecoveryTrustError(f"trusted input is a reparse point: {path.name}")

    manifest_bytes = _read_bounded(inputs.manifest_path, MAX_MANIFEST_BYTES)
    checksums_bytes = _read_bounded(inputs.checksums_path, MAX_CHECKSUMS_BYTES)
    signature_bytes = _read_bounded(inputs.signature_path, MAX_SIGNATURE_BYTES)

    try:
        if len(signature_bytes) == 64:
            # A raw binary Ed25519 signature, as the staging step stores it.
            signature = signature_bytes
        else:
            signature = parse_signature(signature_bytes.decode("ascii", errors="replace"))
    except ValueError as exc:
        raise RecoveryTrustError("release signature is not parseable") from exc

    signed_ok = False
    for key in keys:
        try:
            public = bytes.fromhex(key)
        except ValueError:
            continue
        if len(public) != 32:
            continue
        if verify_ed25519(public, checksums_bytes, signature):
            signed_ok = True
            break
    if not signed_ok:
        raise RecoveryTrustError("checksums are not signed by a trusted key")

    listing = parse_checksums(checksums_bytes.decode("utf-8", errors="replace"))
    expected = listing.get(inputs.manifest_path.name.lower())
    if not expected:
        raise RecoveryTrustError("manifest is not listed in the signed checksums")
    actual = hashlib.sha256(manifest_bytes).hexdigest()
    if actual != expected:
        raise RecoveryTrustError("manifest does not match its signed digest")

    try:
        return load_manifest_bytes(manifest_bytes)
    except ManifestError as exc:
        raise RecoveryTrustError("manifest is malformed") from exc


def verify_signed_envelope(
    inputs: "TrustedInputs",
    envelope_path: Path,
    public_keys: Iterable[str],
) -> dict:
    """Verify a compact envelope and return the target manifest it carries.

    The compact scheme signs the *envelope*, not a standalone target manifest.
    This confirms:

    * the envelope bytes are listed in the signed checksums;
    * the checksums are validly signed by a pinned key;
    * the embedded target manifest matches the digest the envelope records.

    Any failure raises :class:`RecoveryTrustError`; there is no fallback.
    """

    keys = tuple(k.strip() for k in public_keys if str(k).strip())
    if not keys:
        raise RecoveryTrustError("no trusted public key is configured")

    envelope_path = Path(envelope_path)
    if not envelope_path.is_file() or _is_reparse(envelope_path):
        raise RecoveryTrustError("envelope is missing or is a reparse point")

    for path in (inputs.checksums_path, inputs.signature_path):
        if not path.is_file():
            raise RecoveryTrustError(f"missing trusted input: {path.name}")
        if _is_reparse(path):
            raise RecoveryTrustError(f"trusted input is a reparse point: {path.name}")

    envelope_bytes = _read_bounded(envelope_path, MAX_MANIFEST_BYTES)
    checksums_bytes = _read_bounded(inputs.checksums_path, MAX_CHECKSUMS_BYTES)
    signature_bytes = _read_bounded(inputs.signature_path, MAX_SIGNATURE_BYTES)

    if len(signature_bytes) == 64:
        signature = signature_bytes
    else:
        try:
            signature = parse_signature(signature_bytes.decode("ascii", errors="replace"))
        except ValueError as exc:
            raise RecoveryTrustError("release signature is not parseable") from exc

    signed_ok = False
    for key in keys:
        try:
            public = bytes.fromhex(key)
        except ValueError:
            continue
        if len(public) != 32:
            continue
        if verify_ed25519(public, checksums_bytes, signature):
            signed_ok = True
            break
    if not signed_ok:
        raise RecoveryTrustError("checksums are not signed by a trusted key")

    listing = parse_checksums(checksums_bytes.decode("utf-8", errors="replace"))
    expected = listing.get(envelope_path.name.lower())
    if not expected:
        raise RecoveryTrustError("envelope is not listed in the signed checksums")
    if hashlib.sha256(envelope_bytes).hexdigest() != expected:
        raise RecoveryTrustError("envelope does not match its signed digest")

    try:
        envelope = json.loads(envelope_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RecoveryTrustError("envelope is malformed") from exc
    if not isinstance(envelope, dict):
        raise RecoveryTrustError("envelope is malformed")

    embedded = envelope.get("target_manifest")
    if not isinstance(embedded, dict):
        raise RecoveryTrustError("envelope has no target manifest")
    try:
        from .update_manifest import manifest_digest, load_manifest_bytes
        embedded_digest = manifest_digest(embedded)
        if embedded_digest != envelope.get("target_manifest_sha256"):
            raise RecoveryTrustError("envelope target manifest digest does not match")
        # Re-validate through the canonical loader so this is the same shape the
        # rest of the recovery path trusts.
        return load_manifest_bytes(
            json.dumps(embedded, sort_keys=True).encode("utf-8")
        )
    except ManifestError as exc:
        raise RecoveryTrustError("envelope target manifest is malformed") from exc


@dataclass(frozen=True)
class SignedAuthority:
    """The exact signed chain a compact transaction is allowed to rely on.

    ``envelope`` is authenticated by the signed checksums, and ``base_manifest``
    is selected by the digest the envelope records (never by filename order).
    """

    envelope_path: Path
    envelope: dict
    target_manifest: dict
    base_manifest: dict
    base_manifest_path: Path
    checksums_path: Path
    signature_path: Path
    version: str
    base_version: str

    def inputs(self) -> "TrustedInputs":
        return TrustedInputs(
            self.base_manifest_path, self.checksums_path, self.signature_path
        )


def _asset_name_version(name: str, prefix: str, suffix: str) -> str | None:
    if not (name.startswith(prefix) and name.endswith(suffix)):
        return None
    value = name[len(prefix) : len(name) - len(suffix)]
    if (
        not value
        or value in {".", ".."}
        or any(char in value for char in ("/", "\\", ":"))
        or any(char in value for char in ('"', "*", "?", "<", ">", "|"))
    ):
        return None
    return value


def select_signed_authority(
    transaction_root: Path,
    public_keys: Iterable[str],
) -> SignedAuthority:
    """Select the one signed envelope and the base manifest it records.

    The transaction root may contain artifacts from an earlier attempt. Rather
    than trusting filename order, every envelope is verified against the signed
    checksums and the embedded target digest. Exactly one verified release must
    remain; ambiguity or a missing base manifest is refused, never guessed.
    """

    root = Path(transaction_root)
    keys = tuple(k.strip() for k in public_keys if str(k).strip())
    if not keys:
        raise RecoveryTrustError("no trusted public key is configured")
    if not root.is_dir():
        raise RecoveryTrustError("transaction root does not exist")

    verified: list[tuple[Path, str, dict, TrustedInputs]] = []
    for envelope_path in sorted(root.glob("ClipperPayload-*.json")):
        if _is_reparse(envelope_path):
            continue
        version = _asset_name_version(
            envelope_path.name, "ClipperPayload-", ".json"
        )
        if version is None:
            continue
        inputs = default_inputs(root, version)
        if not inputs.checksums_path.is_file():
            continue
        try:
            target_manifest = verify_signed_envelope(inputs, envelope_path, keys)
        except (RecoveryRefused, OSError):
            continue
        verified.append((envelope_path, version, target_manifest, inputs))

    if not verified:
        raise RecoveryTrustError(
            "no signed compact envelope in the transaction root verifies"
        )
    identities = {
        (version, manifest_digest(manifest))
        for _path, version, manifest, _inputs in verified
    }
    if len(identities) > 1:
        raise RecoveryTrustError(
            "multiple unrelated signed compact envelopes are present"
        )
    envelope_path, version, target_manifest, inputs = verified[0]
    if str(target_manifest.get("version")) != version:
        raise RecoveryTrustError(
            "signed envelope version does not match its filename"
        )

    try:
        envelope = json.loads(
            _read_bounded(envelope_path, MAX_MANIFEST_BYTES).decode("utf-8")
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RecoveryTrustError("signed envelope is malformed") from exc
    if not isinstance(envelope, dict):
        raise RecoveryTrustError("signed envelope is malformed")

    expected_digest = str(envelope.get("base_manifest_sha256") or "")
    base_version = str(envelope.get("base_version") or "")
    if not expected_digest or not base_version:
        raise RecoveryTrustError(
            "the signed update does not name the base manifest it replaces"
        )

    matches: list[tuple[Path, dict]] = []
    for candidate in sorted(root.glob("ClipperManifest-*.json")):
        if _is_reparse(candidate):
            continue
        try:
            manifest = load_manifest_bytes(
                _read_bounded(candidate, MAX_MANIFEST_BYTES)
            )
        except (RecoveryRefused, ManifestError):
            continue
        if str(manifest.get("version")) != base_version:
            continue
        if manifest_digest(manifest) != expected_digest:
            continue
        matches.append((candidate, manifest))
    if len(matches) != 1:
        raise RecoveryTrustError(
            "the signed base manifest is missing or ambiguous"
        )
    base_path, base_manifest = matches[0]
    expected_base_name = f"ClipperManifest-{base_version}.json"
    if base_path.name.lower() != expected_base_name.lower():
        raise RecoveryTrustError(
            "the signed base manifest does not keep its signed filename"
        )
    # The base manifest's own digest must also be listed in the same signed
    # checksums file, so a stale copy cannot stand in for it.
    verify_signed_manifest(
        TrustedInputs(base_path, inputs.checksums_path, inputs.signature_path),
        keys,
    )

    return SignedAuthority(
        envelope_path=envelope_path,
        envelope=envelope,
        target_manifest=target_manifest,
        base_manifest=base_manifest,
        base_manifest_path=base_path,
        checksums_path=inputs.checksums_path,
        signature_path=inputs.signature_path,
        version=version,
        base_version=base_version,
    )


def verify_backup_matches_manifest(
    backup_dir: Path,
    manifest: dict,
    *,
    allow_extra: bool = True,
) -> int:
    """Prove *backup_dir* contains exactly the manifest's files.

    Returns the number of verified files. Raises :class:`RecoveryRefused` on any
    missing, resized, or re-hashed file, and on any unexpected file when
    *allow_extra* is false.
    """

    backup_dir = Path(backup_dir)
    if not backup_dir.is_dir():
        raise RecoveryRefused("backup directory does not exist")
    if _is_reparse(backup_dir):
        raise RecoveryRefused("backup root is a reparse point")

    expected = {entry["path"]: entry for entry in manifest["files"]}
    seen: set[str] = set()

    for relative, path in _iter_files(backup_dir):
        if relative in INSTALLER_GENERATED:
            continue
        entry = expected.get(relative)
        if entry is None:
            if not allow_extra:
                raise RecoveryRefused(f"backup has an unexpected file: {relative}")
            continue
        if path.stat().st_size != entry["size"]:
            raise RecoveryRefused(f"backup file has the wrong size: {relative}")
        if _sha256_file(path) != entry["sha256"]:
            raise RecoveryRefused(f"backup file has the wrong hash: {relative}")
        seen.add(relative)

    missing = sorted(set(expected) - seen)
    if missing:
        raise RecoveryRefused(f"backup is missing {len(missing)} file(s): {missing[:3]}")
    return len(seen)


def _iter_files(root: Path) -> Iterable[tuple[str, Path]]:
    root = Path(root)
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError as exc:
            raise RecoveryRefused(f"cannot read {directory}") from exc
        for entry in entries:
            candidate = Path(entry.path)
            relative = entry.name if not prefix else f"{prefix}/{entry.name}"
            if _is_reparse(candidate):
                raise RecoveryRefused(f"backup contains a reparse point: {relative}")
            if entry.is_dir(follow_symlinks=False):
                stack.append((candidate, relative))
                continue
            if entry.is_file(follow_symlinks=False):
                validate_rel_path(relative)
                yield relative, candidate


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _require_exact_root(value: Path, expected: Path, label: str) -> Path:
    value = Path(value).resolve()
    if value != Path(expected).resolve():
        raise RecoveryRefused(f"{label} is not the expected location")
    return value


def recover(
    *,
    install_dir: Path,
    transaction_root: Path,
    inputs: TrustedInputs,
    public_keys: Iterable[str],
    apply: bool = False,
) -> dict:
    """Restore a verified backup into *install_dir*.

    Everything is verified before the single rename. With ``apply=False`` the
    function performs no mutation and returns what it *would* do, which is the
    safe default for a dry run and for tests.

    Refuses when:
      * the two roots are not the exact expected, non-nested locations;
      * the journal names anything outside them;
      * the signed manifest or its signature does not verify;
      * the backup does not match that manifest file-for-file.
    """

    install_dir = Path(install_dir)
    transaction_root = Path(transaction_root)

    # The transaction root and the install directory's parent must exist. The
    # install directory itself may be absent or empty: that is precisely the
    # interrupted state this recovery exists for.
    if not transaction_root.is_dir():
        raise RecoveryRefused("transaction root does not exist")
    if _is_reparse(transaction_root):
        raise RecoveryRefused("transaction root is a reparse point")
    install_parent = install_dir.parent
    if not install_parent.is_dir():
        raise RecoveryRefused("install parent directory does not exist")
    if _is_reparse(install_parent):
        raise RecoveryRefused("install parent is a reparse point")
    if install_dir.exists() and _is_reparse(install_dir):
        raise RecoveryRefused("install root is a reparse point")
    try:
        install_dir.resolve().relative_to(transaction_root.resolve())
        raise RecoveryRefused("install root is inside the transaction root")
    except ValueError:
        pass
    try:
        transaction_root.resolve().relative_to(install_dir.resolve())
        raise RecoveryRefused("transaction root is inside the install root")
    except ValueError:
        pass

    journal = _load_journal(transaction_root)
    state = str(journal.get("state", "")).lower()
    if state not in {"prepared", "swapped", "verified"}:
        return {"action": "none", "reason": f"state is {state or 'unknown'}"}

    recorded_install = str(journal.get("install_dir", ""))
    if not recorded_install:
        raise RecoveryRefused("journal has no install path")
    if Path(recorded_install).resolve() != install_dir.resolve():
        raise RecoveryRefused("journal install path does not match the trusted root")

    backup_name = str(journal.get("backup_dir", ""))
    if not backup_name:
        raise RecoveryRefused("journal has no backup path")
    backup_dir = Path(backup_name).resolve()
    if not _path_within(backup_dir, transaction_root):
        raise RecoveryRefused("backup is outside the transaction root")
    if backup_dir.parent != transaction_root.resolve():
        raise RecoveryRefused("backup is not directly inside the transaction root")

    manifest = verify_signed_manifest(inputs, public_keys)
    verified = verify_backup_matches_manifest(backup_dir, manifest)

    plan = {
        "action": "restore",
        "backup": str(backup_dir),
        "install": str(install_dir),
        "verified_files": verified,
        "manifest_version": manifest.get("version"),
        "manifest_digest": hashlib.sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "applied": False,
    }

    if not apply:
        return plan

    # The install path must be empty. If anything is there, refuse rather than
    # overwrite: recovery never deletes.
    if install_dir.exists() and any(install_dir.iterdir()):
        raise RecoveryRefused("install path is not empty; refusing to overwrite")

    os.replace(backup_dir, install_dir)
    result = dict(plan)
    result["applied"] = True
    return result


def _load_journal(transaction_root: Path) -> dict:
    path = Path(transaction_root) / "activation.json"
    if not path.is_file():
        raise RecoveryRefused("no activation journal")
    if _is_reparse(path):
        raise RecoveryRefused("activation journal is a reparse point")
    try:
        raw = _read_bounded(path, MAX_MANIFEST_BYTES)
    except RecoveryRefused:
        raise
    # PowerShell's Set-Content -Encoding UTF8 emits a BOM. Accept it rather than
    # treating a correctly formed journal as corrupt.
    text = raw.decode("utf-8-sig", errors="strict")
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RecoveryRefused("activation journal is malformed") from exc
    if not isinstance(value, dict) or value.get("schema") != 1:
        raise RecoveryRefused("activation journal has an unsupported schema")
    return value


def default_inputs(root: Path, version: str) -> TrustedInputs:
    """The conventional layout the updater writes into the transaction root."""

    root = Path(root)
    manifest = root / f"ClipperManifest-{version}.json"
    checksums = root / f"SHA256SUMS-{version}.txt"
    return TrustedInputs(manifest, checksums, checksums.with_name(checksums.name + ".sig"))
