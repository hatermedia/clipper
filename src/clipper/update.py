"""GitHub-release updater for the native Clipper app.

The desktop build is installed per-user by an NSIS installer. Auto-update is
deliberately small and auditable: ask GitHub for the latest release, download
the installer over HTTPS, verify its SHA-256 against the release checksums,
then hand the installer to a detached helper that waits for Clipper to exit,
installs silently, and relaunches the app. Downloading and verifying never
installs on its own: the user clicks **Restart and install**, on this launch or
a later one.

No third-party update framework, no background service, no admin rights.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import __version__
from . import update_activate
from .update_activate import ActivationBlocked, ActivationJournal
from .update_manifest import (
    ManifestError,
    StageResult,
    diff_manifests,
    load_manifest_bytes,
    manifest_digest,
    stage_payload,
    verify_base,
)

GITHUB_REPO = "hatermedia/clipper"
# Update metadata is only ever read from this fixed origin. Never build an API
# or download URL from a path stored in update-state.json.
API_ORIGIN = "https://api.github.com"
API_LATEST = f"{API_ORIGIN}/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
USER_AGENT = f"Clipper/{__version__} (+https://github.com/{GITHUB_REPO})"
MAX_INSTALLER_BYTES = 512 * 1024 * 1024
MAX_SIGNATURE_BYTES = 4096
# Hex-encoded Ed25519 public keys allowed to sign release SHA256SUMS files.
# When at least one key is listed, every update must ship a valid
# ``<checksums name>.sig`` asset or it is refused. Generate the key pair with
# ``python packaging/sign_release.py keygen`` and keep the private key offline.
# This is the 0.9.9 bootstrap trust anchor, carried forward unchanged. The private
# half is held offline by the release custodian and is never committed, passed to
# CI, or written by this checkout.
UPDATE_PUBLIC_KEYS: tuple[str, ...] = (
    "6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b",
)
# Optional Authenticode publisher (certificate subject substring). When set, the
# installer must carry a valid signature from that publisher.
UPDATE_PUBLISHER = ""
# Authenticode states that always mean tampering or an untrusted certificate.
_BAD_AUTHENTICODE = {"HashMismatch", "NotTrusted", "Incompatible"}
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

DownloadProgress = Callable[[int, int], None]


class UpdateError(RuntimeError):
    """An update could not be checked, downloaded, or verified."""


class UpdateNotVerified(UpdateError):
    """A cached update could not be re-verified against release metadata.

    Callers that auto-apply a pending update must treat this as "keep the
    download, ask the user to retry" rather than "the file is bad".
    """


MAX_AUTO_ATTEMPTS = 1
# Resolved installer path -> official SHA-256 registered in this process by
# verify_pending_update()/download_installer(). The only authorization source
# for a release-bound launch; size/mtime and state-file hashes are not.
_VERIFIED_IN_PROCESS: dict[str, str] = {}
# Paths that download_installer() wrote/verified in this process. The next
# save_pending_update() for one of them is a genuinely new explicit download,
# so it may reset the automatic-attempt budget; hiding the prompt ("Later")
# saves again later and must not reset it.
_FRESH_DOWNLOADS: set[str] = set()


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str
    name: str
    notes: str
    page_url: str
    published_at: str
    installer_name: str | None = None
    installer_url: str | None = None
    installer_size: int = 0
    checksums_name: str | None = None
    checksums_url: str | None = None
    signature_name: str | None = None
    signature_url: str | None = None
    # Compact update payload assets. Absent on every release published so far;
    # the manifest names the exact base version it applies to.
    payload_name: str | None = None
    payload_url: str | None = None
    payload_size: int = 0
    payload_envelope_name: str | None = None
    payload_envelope_url: str | None = None
    payload_base_version: str | None = None
    payload_base_manifest_name: str | None = None
    payload_base_manifest_url: str | None = None

    @property
    def has_installer(self) -> bool:
        return bool(self.installer_url and self.installer_name)

    @property
    def has_checksums(self) -> bool:
        return bool(self.checksums_url and self.checksums_name)

    @property
    def has_signature(self) -> bool:
        return bool(self.signature_url and self.signature_name)

    @property
    def has_compact_payload(self) -> bool:
        return bool(
            self.payload_url
            and self.payload_name
            and self.payload_envelope_url
            and self.payload_envelope_name
            and self.payload_base_manifest_url
            and self.payload_base_manifest_name
            and self.payload_base_version
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "tag": self.tag,
            "name": self.name,
            "notes": self.notes,
            "page_url": self.page_url,
            "published_at": self.published_at,
            "installer_name": self.installer_name,
            "installer_url": self.installer_url,
            "installer_size": self.installer_size,
            "checksums_name": self.checksums_name,
            "checksums_url": self.checksums_url,
            "signature_name": self.signature_name,
            "signature_url": self.signature_url,
            "payload_name": self.payload_name,
            "payload_url": self.payload_url,
            "payload_size": self.payload_size,
            "payload_envelope_name": self.payload_envelope_name,
            "payload_envelope_url": self.payload_envelope_url,
            "payload_base_version": self.payload_base_version,
            "payload_base_manifest_name": self.payload_base_manifest_name,
            "payload_base_manifest_url": self.payload_base_manifest_url,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ReleaseInfo":
        return cls(
            version=str(value.get("version", "0")),
            tag=str(value.get("tag", "")),
            name=str(value.get("name", "")),
            notes=str(value.get("notes", "")),
            page_url=str(value.get("page_url", RELEASES_PAGE)),
            published_at=str(value.get("published_at", "")),
            installer_name=(
                str(value["installer_name"]) if value.get("installer_name") else None
            ),
            installer_url=(
                str(value["installer_url"]) if value.get("installer_url") else None
            ),
            installer_size=max(0, _safe_int(value.get("installer_size", 0), 0)),
            checksums_name=(
                str(value["checksums_name"]) if value.get("checksums_name") else None
            ),
            checksums_url=(
                str(value["checksums_url"]) if value.get("checksums_url") else None
            ),
            signature_name=(
                str(value["signature_name"]) if value.get("signature_name") else None
            ),
            signature_url=(
                str(value["signature_url"]) if value.get("signature_url") else None
            ),
            payload_name=(
                str(value["payload_name"]) if value.get("payload_name") else None
            ),
            payload_url=(
                str(value["payload_url"]) if value.get("payload_url") else None
            ),
            payload_size=max(0, _safe_int(value.get("payload_size", 0), 0)),
            payload_envelope_name=(
                str(value["payload_envelope_name"])
                if value.get("payload_envelope_name")
                else None
            ),
            payload_envelope_url=(
                str(value["payload_envelope_url"])
                if value.get("payload_envelope_url")
                else None
            ),
            payload_base_version=(
                str(value["payload_base_version"])
                if value.get("payload_base_version")
                else None
            ),
            payload_base_manifest_name=(
                str(value["payload_base_manifest_name"])
                if value.get("payload_base_manifest_name")
                else None
            ),
            payload_base_manifest_url=(
                str(value["payload_base_manifest_url"])
                if value.get("payload_base_manifest_url")
                else None
            ),
        )


def parse_version(value: str) -> tuple[int, ...]:
    cleaned = value.strip().lstrip("vV")
    match = re.match(r"(\d+(?:\.\d+)*)", cleaned)
    if not match:
        raise UpdateError(f"Unrecognised version: {value!r}")
    return tuple(int(part) for part in match.group(1).split("."))


def version_is_newer(candidate: str, current: str = __version__) -> bool:
    left = parse_version(candidate)
    right = parse_version(current)
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)) > right + (0,) * (width - len(right))


def _validate_https_url(url: str) -> None:
    """Reject local paths, UNC paths, HTTP, and private-network update URLs."""

    try:
        parsed = urllib.parse.urlparse(str(url))
        host = (parsed.hostname or "").lower().strip(".")
        port = parsed.port
    except ValueError as exc:
        raise UpdateError(f"Invalid update URL: {url!r}") from exc
    if parsed.scheme.lower() != "https" or not host:
        raise UpdateError(f"Update URLs must use HTTPS: {url!r}")
    if parsed.username or parsed.password:
        raise UpdateError(f"Update URL must not contain credentials: {url!r}")
    if port not in (None, 443):
        raise UpdateError(f"Update URL must use port 443: {url!r}")
    if host == "localhost" or host.endswith(".local"):
        raise UpdateError(f"Update URL host is not allowed: {url!r}")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host:
            raise UpdateError(f"Update URL host is not valid: {url!r}") from None
    else:
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
        ):
            raise UpdateError(f"Update URL host is not public: {url!r}")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        absolute = urllib.parse.urljoin(req.full_url, newurl)
        _validate_https_url(absolute)
        return super().redirect_request(req, fp, code, msg, headers, absolute)


def _open_url(url: str, timeout: float):
    _validate_https_url(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    return opener.open(_request(url, timeout), timeout=timeout)


def _request(url: str, timeout: float = 10.0) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json, application/octet-stream",
        },
    )


_INSTALLER_NAME_RE = re.compile(
    r"ClipperSetup-([A-Za-z0-9][A-Za-z0-9._-]*)\.exe\Z", re.IGNORECASE
)


def _safe_installer_name(name: str | None, version: str) -> str:
    candidate = str(name or f"ClipperSetup-{version}.exe")
    if (
        not candidate
        or candidate in {".", ".."}
        or any(ord(char) < 32 for char in candidate)
        or any(char in candidate for char in ("/", "\\", ":"))
        or Path(candidate).name != candidate
        or not _INSTALLER_NAME_RE.fullmatch(candidate)
    ):
        raise UpdateError(f"Unsafe installer filename: {candidate!r}")
    stem = Path(candidate).stem.upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise UpdateError(f"Reserved installer filename: {candidate!r}")
    if candidate.endswith((" ", ".")):
        raise UpdateError(f"Invalid Windows installer filename: {candidate!r}")
    return candidate


def installer_asset_name(name: str | None, version: str) -> str:
    """Validate and return a release's full-installer asset name.

    Public wrapper for callers that must bind a resolved release to the signed
    asset name before using the normal download path.
    """

    return _safe_installer_name(name, version)


def _installer_name_version(name: str) -> str | None:
    """Return the version segment of a setup filename, if it is well formed."""

    match = _INSTALLER_NAME_RE.fullmatch(name)
    if not match:
        return None
    try:
        parse_version(match.group(1))
    except UpdateError:
        return None
    return match.group(1)


_VERSION_COMPONENT_RE = re.compile(r"[0-9][0-9A-Za-z._+-]*\Z")

# Compact payload asset names. Fixed, version-and-base stamped, and validated with
# the same path rules as any other release asset name.
_PAYLOAD_NAME_RE = re.compile(
    r"ClipperPayload-([A-Za-z0-9][A-Za-z0-9._-]*)\.zip\Z", re.IGNORECASE
)
_PAYLOAD_ENVELOPE_NAME_RE = re.compile(
    r"ClipperPayload-([A-Za-z0-9][A-Za-z0-9._-]*)\.json\Z", re.IGNORECASE
)
_BASE_MANIFEST_NAME_RE = re.compile(
    r"ClipperManifest-([A-Za-z0-9][A-Za-z0-9._-]*)\.json\Z", re.IGNORECASE
)


def _safe_asset_name(name: str | None, pattern: re.Pattern[str], kind: str) -> str:
    """Validate a release asset filename for the compact payload family."""

    candidate = str(name or "")
    if (
        not candidate
        or candidate in {".", ".."}
        or any(ord(char) < 32 for char in candidate)
        or any(char in candidate for char in ("/", "\\", ":"))
        or Path(candidate).name != candidate
        or not pattern.fullmatch(candidate)
    ):
        raise UpdateError(f"Unsafe {kind} asset name: {candidate!r}")
    if Path(candidate).stem.upper() in _WINDOWS_RESERVED_NAMES:
        raise UpdateError(f"Reserved {kind} asset name: {candidate!r}")
    if candidate.endswith((" ", ".")):
        raise UpdateError(f"Invalid {kind} asset name: {candidate!r}")
    return candidate


def _safe_version_dir(version: str) -> str:
    """Return *version* only when it is a plain, separator-free release version."""

    value = str(version or "").strip()
    if value[:1] in {"v", "V"}:
        value = value[1:]
    if (
        not value
        or value in {".", ".."}
        or value.endswith((" ", "."))
        or any(char in value for char in ("/", "\\", ":"))
        or any(ord(char) < 32 for char in value)
        or not _VERSION_COMPONENT_RE.fullmatch(value)
    ):
        raise UpdateError(f"Unsafe update version: {version!r}")
    return value


def _fetch_json(url: str, timeout: float = 10.0) -> dict[str, Any]:
    _validate_https_url(url)
    try:
        with _open_url(url, timeout) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise UpdateError("GitHub returned oversized update metadata.")
            payload = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("No published Clipper release was found.") from exc
        if exc.code == 403:
            raise UpdateError(
                "GitHub rate-limited the update check. Try again later."
            ) from exc
        raise UpdateError(f"GitHub returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Could not reach GitHub: {exc.reason}") from exc
    except TimeoutError as exc:
        raise UpdateError("The update check timed out.") from exc
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise UpdateError("GitHub returned malformed update metadata.") from exc
    if not isinstance(payload, dict):
        raise UpdateError("GitHub returned an unexpected response.")
    return payload


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


_CHECKSUMS_NAME_RE = re.compile(r"sha256sums[^/\\]*\.txt\Z", re.IGNORECASE)


def _checksum_asset_rank(name: str, version: str) -> int:
    """Rank checksum assets: exact versioned name, then the stable name."""

    lowered = name.lower()
    if lowered == f"sha256sums-{version}.txt".lower():
        return 0
    if lowered == "sha256sums.txt":
        return 1
    if _CHECKSUMS_NAME_RE.fullmatch(lowered):
        return 2
    if "sha256" in lowered or "checksum" in lowered:
        return 3
    return -1


def _release_from_payload(payload: dict[str, Any]) -> ReleaseInfo:
    tag = str(payload.get("tag_name") or payload.get("name") or "")
    if not tag:
        raise UpdateError("The latest release has no version tag.")
    version = tag.lstrip("vV")
    assets_value = payload.get("assets")
    assets = (
        [item for item in assets_value if isinstance(item, dict)]
        if isinstance(assets_value, list)
        else []
    )
    # Prefer the installer whose name matches this tag exactly; older releases
    # may use another ClipperSetup-*.exe spelling.
    installer = next(
        (
            item
            for item in assets
            if str(item.get("name", "")).lower() == f"clippersetup-{version}.exe".lower()
        ),
        None,
    )
    if installer is None:
        installer = next(
            (
                item
                for item in assets
                if str(item.get("name", "")).lower().startswith("clippersetup")
                and str(item.get("name", "")).lower().endswith(".exe")
            ),
            None,
        )
    # Pair each checksum file only with its own exact "<name>.sig"; an
    # unrelated signature is never attached. Preference order:
    #   1. the exact versioned manifest, if it has its sibling signature,
    #   2. any ranked manifest (e.g. the generic SHA256SUMS.txt) with its own
    #      signature -- covers a versioned manifest published without a .sig
    #      when the generic pair is signed,
    #   3. the best-ranked manifest even without a signature (the error then
    #      names the real cause; unsigned builds still accept it).
    ranked = sorted(
        (
            (_checksum_asset_rank(str(item.get("name", "")), version), index, item)
            for index, item in enumerate(assets)
        ),
        key=lambda entry: (entry[0], entry[1]),
    )
    candidates: list[tuple[int, dict[str, Any], dict[str, Any] | None]] = []
    for rank, _index, item in ranked:
        name = str(item.get("name", ""))
        if rank < 0 or name.lower().endswith(".sig"):
            continue
        wanted = name.lower() + ".sig"
        paired = next(
            (other for other in assets if str(other.get("name", "")).lower() == wanted),
            None,
        )
        candidates.append((rank, item, paired))
    checksums = None
    signature = None
    if candidates:
        # Best-ranked manifest with its own signature wins; otherwise fall back
        # to the best-ranked manifest so the real cause is reported.
        chosen = next((entry for entry in candidates if entry[2] is not None), None)
        if chosen is None:
            chosen = candidates[0]
        checksums = chosen[1]
        signature = chosen[2]
    installer_name = (
        _safe_installer_name(str(installer.get("name")), version)
        if installer
        else None
    )
    installer_url = str(installer.get("browser_download_url")) if installer else None
    checksums_url = str(checksums.get("browser_download_url")) if checksums else None
    if installer_url:
        _validate_https_url(installer_url)
    if checksums_url:
        _validate_https_url(checksums_url)
    signature_url = str(signature.get("browser_download_url")) if signature else None
    if signature_url:
        _validate_https_url(signature_url)

    # Compact payload trio: payload zip, its envelope, and the base manifest for
    # the exact prior version. All three are all-or-nothing: a partial set is
    # treated as absent, so the updater falls back to the full installer rather
    # than acting on an incomplete taxonomy.
    def _asset(entry: dict[str, Any] | None, pattern: re.Pattern[str], kind: str):
        if entry is None:
            return None, None, 0
        name = _safe_asset_name(str(entry.get("name", "")), pattern, kind)
        url = str(entry.get("browser_download_url") or "")
        _validate_https_url(url)
        return name, url, max(0, _safe_int(entry.get("size", 0), 0))

    payload_asset = next(
        (item for item in assets if _PAYLOAD_NAME_RE.fullmatch(str(item.get("name", "")))),
        None,
    )
    envelope_asset = next(
        (item for item in assets if _PAYLOAD_ENVELOPE_NAME_RE.fullmatch(str(item.get("name", "")))),
        None,
    )
    base_manifest_assets = [
        item
        for item in assets
        if _BASE_MANIFEST_NAME_RE.fullmatch(str(item.get("name", "")))
    ]

    payload_name = payload_url = envelope_name = envelope_url = None
    base_manifest_name = base_manifest_url = None
    payload_size = 0
    base_version = None

    def _compact_fields() -> dict[str, Any] | None:
        """Return a complete compact trio, or ``None`` to fall back.

        Malformed or ambiguous compact metadata must not hide the full
        installer, so every failure here is a fallback rather than an error.
        The base must be exactly one asset that is strictly older; a manifest
        for the target version itself (or any newer one) is not a base.
        """

        if payload_asset is None or envelope_asset is None:
            return None
        try:
            payload_name_value, payload_url_value, size = _asset(
                payload_asset, _PAYLOAD_NAME_RE, "payload"
            )
            envelope_name_value, envelope_url_value, _ = _asset(
                envelope_asset, _PAYLOAD_ENVELOPE_NAME_RE, "payload envelope"
            )
            payload_version = _PAYLOAD_NAME_RE.fullmatch(  # type: ignore[union-attr]
                payload_name_value or ""
            ).group(1)
            envelope_version = _PAYLOAD_ENVELOPE_NAME_RE.fullmatch(  # type: ignore[union-attr]
                envelope_name_value or ""
            ).group(1)
            if parse_version(payload_version) != parse_version(version):
                return None
            if parse_version(envelope_version) != parse_version(version):
                return None

            candidates: list[tuple[str, str, str]] = []
            for item in base_manifest_assets:
                name, url, _ = _asset(
                    item, _BASE_MANIFEST_NAME_RE, "base manifest"
                )
                candidate_version = _BASE_MANIFEST_NAME_RE.fullmatch(  # type: ignore[union-attr]
                    name or ""
                ).group(1)
                if parse_version(candidate_version) < parse_version(version):
                    candidates.append((candidate_version, name, url))
            # Exactly one strictly older base; extras, target-own manifests and
            # competing old versions are all ambiguous and fall back.
            if len(candidates) != 1:
                return None
            base_version_value, base_name_value, base_url_value = candidates[0]
            return {
                "payload_name": payload_name_value,
                "payload_url": payload_url_value,
                "payload_size": size,
                "envelope_name": envelope_name_value,
                "envelope_url": envelope_url_value,
                "base_name": base_name_value,
                "base_url": base_url_value,
                "base_version": base_version_value,
            }
        except (UpdateError, ValueError, AttributeError):
            return None

    compact = _compact_fields()
    if compact is not None:
        payload_name = compact["payload_name"]
        payload_url = compact["payload_url"]
        payload_size = compact["payload_size"]
        envelope_name = compact["envelope_name"]
        envelope_url = compact["envelope_url"]
        base_manifest_name = compact["base_name"]
        base_manifest_url = compact["base_url"]
        base_version = compact["base_version"]

    return ReleaseInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        name=str(payload.get("name") or tag),
        notes=str(payload.get("body") or "")[:8000],
        page_url=str(payload.get("html_url") or RELEASES_PAGE),
        published_at=str(payload.get("published_at") or ""),
        installer_name=installer_name,
        installer_url=installer_url,
        installer_size=max(0, _safe_int((installer or {}).get("size", 0), 0)),
        checksums_name=str(checksums.get("name")) if checksums else None,
        checksums_url=checksums_url,
        signature_name=str(signature.get("name")) if signature else None,
        signature_url=signature_url,
        payload_name=payload_name,
        payload_url=payload_url,
        payload_size=payload_size,
        payload_envelope_name=envelope_name,
        payload_envelope_url=envelope_url,
        payload_base_version=base_version,
        payload_base_manifest_name=base_manifest_name,
        payload_base_manifest_url=base_manifest_url,
    )


def signature_enforced() -> bool:
    """True when this build only accepts Ed25519-signed release checksums."""

    return bool(UPDATE_PUBLIC_KEYS)


def verify_checksums_signature(
    checksums: bytes,
    signature_text: str | bytes,
    keys: tuple[str, ...] | None = None,
) -> bool:
    from .signing import parse_signature, verify

    if isinstance(signature_text, bytes) and len(signature_text) == 64:
        # A raw binary Ed25519 signature, as some signing tools emit. Treating it
        # as text would fail to parse and wrongly report "not signed".
        signature = signature_text
    else:
        try:
            signature = parse_signature(signature_text)
        except ValueError:
            return False
    for key in UPDATE_PUBLIC_KEYS if keys is None else keys:
        try:
            public = bytes.fromhex(key.strip())
        except ValueError:
            continue
        if verify(public, checksums, signature):
            return True
    return False


def _require_signature(release: "ReleaseInfo", checksums: bytes, timeout: float) -> bytes:
    """Verify the checksum signature and return the exact signature bytes.

    Returning the bytes lets the caller hand the runner precisely what it
    validated, so the runner never re-fetches something that could differ.
    """

    if not signature_enforced():
        return b""
    if not release.has_signature:
        raise UpdateError(
            "This release has no checksum signature, so Clipper will not install "
            "it. Download it manually from " + release.page_url
        )
    signature_text = _fetch_bytes(
        release.signature_url or "", timeout=timeout, limit=MAX_SIGNATURE_BYTES
    )
    if not verify_checksums_signature(checksums, signature_text):
        raise UpdateError(
            "The release checksums are not signed by the Clipper release key; "
            "refusing to install."
        )
    return signature_text


def _trusted_checksums_text(release: "ReleaseInfo", timeout: float = 30.0) -> str:
    """Download release checksums and enforce the configured signature policy."""

    text, _signature = _trusted_checksums_capture(release, timeout)
    return text


def _trusted_checksums_capture(
    release: "ReleaseInfo", timeout: float = 30.0
) -> tuple[str, bytes]:
    """Return the checksums text and the signature bytes that validated it."""

    if not release.has_checksums:
        raise UpdateError(
            "The release publishes no SHA-256 checksums, so Clipper will not "
            "auto-install it. Download manually from " + release.page_url
        )
    text = _fetch_text(release.checksums_url or "", timeout=timeout)
    # Release checksum files are ASCII, so these are the exact signed bytes.
    signature = _require_signature(release, text.encode("utf-8"), timeout)
    return text, signature


def _trusted_installer_checksum(release: "ReleaseInfo", timeout: float = 30.0) -> str:
    """Return the signed/published SHA-256 for this release's installer."""

    name = _safe_installer_name(release.installer_name, release.version)
    expected = parse_checksums(_trusted_checksums_text(release, timeout)).get(
        name.lower()
    )
    if not expected:
        raise UpdateError(
            f"The release checksums do not list {name}; refusing to install it."
        )
    return expected


def authenticode_status(path: Path, timeout: float = 60.0) -> tuple[str, str]:
    """Return (status, signer subject) from Windows, or ("Unavailable", "")."""

    if os.name != "nt":
        return "Unavailable", ""
    powershell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    if not powershell.is_file():
        return "Unavailable", ""
    script = (
        f"$sig = Get-AuthenticodeSignature -LiteralPath {_ps_quote(str(path))}; "
        "[pscustomobject]@{"
        "Status = $sig.Status.ToString(); "
        "Subject = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' }"
        "} | ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=0x08000000,
        )
        if completed.returncode != 0:
            return "Unavailable", ""
        payload = json.loads(completed.stdout.strip() or "{}")
        return str(payload.get("Status") or "Unavailable"), str(payload.get("Subject") or "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return "Unavailable", ""


def _check_authenticode(path: Path) -> None:
    status, subject = authenticode_status(path)
    if status in _BAD_AUTHENTICODE:
        raise UpdateError(f"The installer's Windows signature is {status}; refusing to install.")
    if UPDATE_PUBLISHER:
        if status != "Valid":
            raise UpdateError("The installer is not signed by the Clipper publisher.")
        if UPDATE_PUBLISHER.lower() not in subject.lower():
            raise UpdateError("The installer is signed by an unexpected publisher.")


def fetch_latest(timeout: float = 10.0) -> ReleaseInfo:
    release = _release_from_payload(_fetch_json(API_LATEST, timeout=timeout))
    _require_bound_assets(release)
    return release


def check_for_update(
    current: str = __version__, timeout: float = 10.0
) -> ReleaseInfo | None:
    """Return the latest release only when it is newer than *current*."""

    latest = fetch_latest(timeout=timeout)
    return latest if version_is_newer(latest.version, current) else None


def _state_file() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "Clipper" / "update-state.json"


def update_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "Clipper" / "updates"


def cached_installer_path(release: ReleaseInfo) -> Path:
    """The exact, validated cache path for a downloaded installer."""

    return _expected_cache_path(release)


def load_state() -> dict[str, Any]:
    path = _state_file()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


_STATE_LOCK = threading.RLock()


@contextlib.contextmanager
def _state_transaction():
    """Serialize read-modify-write cycles on the small update-state file.

    Held only around the final merge/save, never around network or hashing.
    An unchanged state (early ``return`` in the body) is not rewritten.
    """

    with _STATE_LOCK:
        state = load_state()
        before = json.dumps(state, sort_keys=True)
        yield state
        if json.dumps(state, sort_keys=True) != before:
            save_state(state)


def save_state(state: dict[str, Any]) -> None:
    path = _state_file()
    # A per-writer temp file avoids two processes colliding on ".tmp" before
    # the atomic replace lands.
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def clear_pending_update() -> None:
    with _state_transaction() as state:
        state.pop("pending", None)
        state.pop("retry", None)


def _path_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_reparse_point(path: Path) -> bool:
    """True for symlinks, junctions and other Windows reparse points."""

    try:
        stat = path.lstat()
    except OSError:
        return False
    if getattr(stat, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    return path.is_symlink()


def _reject_reparse_between(path: Path, root: Path) -> None:
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise UpdateError("The update cache path is outside its root.") from exc
    current = root
    for part in relative.parts:
        current = current / part
        if _is_reparse_point(current):
            raise UpdateError(
                "The update cache path contains a symbolic link or junction."
            )


def _reject_owned_reparse(root: Path) -> None:
    """Refuse a linked/junctioned Clipper or updates directory itself.

    ``LOCALAPPDATA`` itself may legitimately be redirected (roaming profiles,
    moved user data), so only the two app-owned components below it are
    checked; a reparse point there could redirect the cache to another user's
    writable folder.
    """

    normalized = Path(os.path.abspath(str(root)))
    owned = [normalized]
    if normalized.name.lower() == "updates":
        owned.insert(0, normalized.parent)
    for candidate in owned:
        if candidate.exists() and _is_reparse_point(candidate):
            raise UpdateError(
                "The Clipper update cache directory is a link or junction; "
                "refusing to use it."
            )


def _cache_root() -> Path:
    return update_cache_dir()


def _expected_cache_path(release: ReleaseInfo) -> Path:
    """The only location Clipper ever reads or launches a cached installer from.

    Both the version directory and the filename are re-derived from the release
    record and re-validated, so a tampered state entry cannot point anywhere
    else even before the file's hash is checked.
    """

    version = _safe_version_dir(release.version)
    name = _safe_installer_name(release.installer_name, version)
    name_version = _installer_name_version(name)
    if name_version is None or parse_version(name_version) != parse_version(version):
        raise UpdateError(
            f"Installer name {name!r} does not belong to Clipper {version}."
        )
    root = _cache_root()
    _reject_owned_reparse(root)
    expected = root / version / name
    _reject_reparse_between(expected, root)
    try:
        if expected.resolve() != root.resolve() / version / name:
            raise UpdateError("The update cache path resolves outside its root.")
    except OSError as exc:
        raise UpdateError("The update cache path could not be resolved.") from exc
    return expected


def _stored_installer_path(state_path: str, release: ReleaseInfo) -> Path:
    """Map a stored pending path onto the expected cache path.

    Older state files may store a ``clipper-update-*`` temp path (the download
    was never moved to the cache). Those are accepted only while they still
    live inside a unique Clipper download directory; everything else must be
    the exact expected cache path.
    """

    expected = _expected_cache_path(release)
    stored = Path(state_path)
    if _is_reparse_point(stored):
        raise UpdateError("The pending installer path is a link or junction.")
    try:
        stored_resolved = stored.resolve()
        expected_resolved = expected.resolve()
    except OSError as exc:
        raise UpdateError("The cached installer path could not be resolved.") from exc
    if stored_resolved == expected_resolved:
        return expected
    if (
        stored_resolved.name.lower() == expected.name.lower()
        and stored_resolved.parent.name.startswith("clipper-update-")
        and _path_within(stored_resolved, Path(tempfile.gettempdir()))
    ):
        return stored_resolved
    raise UpdateError("The pending installer is outside the Clipper update cache.")


def _file_sha256(path: Path) -> str:
    try:
        if _is_reparse_point(path) or not path.is_file():
            raise UpdateError("The pending installer is not a regular file.")
        return sha256_file(path).lower()
    except OSError as exc:
        raise UpdateError(f"The pending installer could not be read: {exc}") from exc


def save_pending_update(
    release: ReleaseInfo,
    installer: Path | str,
    *,
    verified: bool = False,
    new_download: bool = False,
) -> None:
    """Remember a downloaded installer for the next session.

    ``verified`` states that *installer* was just downloaded and verified by
    :func:`download_installer`. Even then only the expected cache path (or a
    Clipper ``clipper-update-*`` temp directory) is accepted. This records state
    only; it never makes the file trusted, which only
    :func:`verify_pending_update` / :func:`download_installer` do in-process.

    ``new_download`` resets the automatic-attempt budget. Callers must only
    pass it for a genuinely new explicit download; saving the same already
    verified cache file again (e.g. the user hides the "Later" prompt) must not
    re-arm automatic installation after a failure.
    """

    try:
        expected = _expected_cache_path(release)
        path = _stored_installer_path(str(installer), release)
        if not path.is_file() or _is_reparse_point(path):
            return
        if not verified and path != expected.resolve():
            raise UpdateError(
                "Only a download already placed in the Clipper update cache can "
                "be recorded as pending."
            )
        digest = _file_sha256(path)
    except UpdateError:
        _update_log(f"pending update not saved: unsafe installer path {installer!r}")
        return
    with _state_transaction() as state:
        previous = state.get("pending")
        unchanged = (
            isinstance(previous, dict)
            and str(previous.get("installer") or "") == str(path)
            and str(previous.get("sha256") or "").lower() == digest
        )
        fresh_key = os.path.normcase(str(Path(path).resolve()))
        fresh_download = new_download or fresh_key in _FRESH_DOWNLOADS
        _FRESH_DOWNLOADS.discard(fresh_key)
        state["pending"] = {
            "release": release.to_dict(),
            "installer": str(path),
            "sha256": digest,
            "verified_scope": "same-user cache",
        }
        if fresh_download or not unchanged:
            # A genuinely new download starts a fresh automatic-attempt budget.
            state.pop("retry", None)
    if fresh_download:
        _clear_helper_outcome()


def _load_pending_record() -> tuple[ReleaseInfo, Path, str] | None:
    """Offline structural read: path, version and current-file digest."""

    state = load_state()
    pending = state.get("pending")
    if not isinstance(pending, dict):
        return None
    try:
        release = _validate_cached_release(pending.get("release") or {})
        stored_path = str(pending.get("installer") or "")
        expected = str(pending.get("sha256") or "").lower()
        path = _stored_installer_path(stored_path, release)
    except (TypeError, ValueError, OSError, UpdateError):
        _clear_pending_download()
        return None
    try:
        newer = version_is_newer(release.version, __version__)
    except UpdateError:
        _clear_pending_download()
        return None
    if not newer:
        _remove_cached_installer(path, release)
        clear_pending_update()
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", expected or ""):
        _clear_pending_download()
        return None
    try:
        digest = _file_sha256(path)
    except UpdateError:
        _clear_pending_download()
        return None
    if digest != expected:
        _remove_cached_installer(path, release)
        _clear_pending_download()
        return None
    return release, path, digest


def _remember_verified(path: Path, digest: str) -> None:
    """Register a file verified against official release metadata."""

    resolved = Path(path).resolve()
    _VERIFIED_IN_PROCESS[os.path.normcase(str(resolved))] = digest.lower()


def _verified_digest(path: Path) -> str | None:
    """The trusted SHA-256 registered for *path* in this process, if any."""

    resolved = Path(path).resolve()
    return _VERIFIED_IN_PROCESS.get(os.path.normcase(str(resolved)))


def _verified_in_process(path: Path, current_digest: str | None = None) -> bool:
    """True only when the current bytes still match a trusted digest.

    Retained size/mtime are not proof, and neither is a digest read from the
    mutable state file: only a digest registered in this process by
    :func:`verify_pending_update` / :func:`download_installer` counts. When the
    caller already hashed the file, *current_digest* avoids a second read.
    """

    trusted = _verified_digest(path)
    if not trusted:
        return False
    if current_digest is not None:
        return current_digest.lower() == trusted
    try:
        actual = _file_sha256(Path(path))
    except UpdateError:
        return False
    return actual == trusted


def load_pending_update(
    *, require_verification: bool = True
) -> tuple[ReleaseInfo, Path] | None:
    """Return a cached pending update, or ``None``.

    This is a local, offline read: it validates the stored path, the file hash
    and the version, but a state-file hash is not independent proof. By default
    it therefore returns ``None`` until :func:`verify_pending_update` (or
    :func:`download_installer`) has established a trusted digest for the
    current bytes in *this process*; pass ``require_verification=False`` to
    only inspect the cached record (the GUI should then call
    :func:`verify_pending_update` on a worker thread before offering the
    install prompt).
    """

    loaded = _load_pending_record()
    if loaded is None:
        return None
    release, path, digest = loaded
    if require_verification and not _verified_in_process(path, digest):
        return None
    return release, path


def _remove_cached_installer(path: Path, release: ReleaseInfo) -> None:
    """Delete a stale installer, but only from the exact expected cache path."""

    try:
        expected = _expected_cache_path(release)
    except UpdateError:
        return
    try:
        if path.resolve() != expected.resolve():
            return
        Path(path).resolve().unlink(missing_ok=True)
        parent = expected.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass


def _clear_pending_download() -> None:
    """Drop pending/retry state after keeping the cached file for a retry."""

    with _state_transaction() as state:
        state.pop("pending", None)
        state.pop("retry", None)


def _validate_github_asset_url(url: str, tag: str, name: str) -> None:
    """Require an asset to be this repository's exact download URL for *tag*.

    GitHub serves every published release asset from one fixed path on
    ``github.com``. Only that exact URL is accepted: API hosts and raw content
    hosts are refused, and there is no prefix match, so a cached record cannot
    point the updater at bytes the repository owner did not publish under this
    tag.
    """

    _validate_https_url(url)
    parsed = urllib.parse.urlparse(str(url))
    host = (parsed.hostname or "").lower()
    if host != "github.com" or parsed.params or parsed.query or parsed.fragment:
        raise UpdateError(
            "Release assets must be served by GitHub for this repository."
        )
    expected = f"/{GITHUB_REPO}/releases/download/{tag}/{name}"
    if urllib.parse.unquote(parsed.path) != expected:
        raise UpdateError(
            "GitHub metadata pointed at an unexpected release asset path."
        )


def _require_bound_assets(release: ReleaseInfo) -> None:
    tag = release.tag or f"v{release.version}"
    if release.has_installer:
        _validate_github_asset_url(
            release.installer_url or "", tag, release.installer_name or ""
        )
    if release.has_checksums:
        _validate_github_asset_url(
            release.checksums_url or "", tag, release.checksums_name or ""
        )
    if release.has_signature:
        _validate_github_asset_url(
            release.signature_url or "", tag, release.signature_name or ""
        )
    if release.payload_url:
        _validate_github_asset_url(
            release.payload_url, tag, release.payload_name or ""
        )
    if release.payload_envelope_url:
        _validate_github_asset_url(
            release.payload_envelope_url, tag, release.payload_envelope_name or ""
        )
    if release.payload_base_manifest_url:
        _validate_github_asset_url(
            release.payload_base_manifest_url, tag, release.payload_base_manifest_name or ""
        )


# Releases in this process are only ever read from the fixed GitHub API origin.
# Nothing from a cached record is used to build an API or asset URL.


def fetch_release_by_tag(tag: str, timeout: float = 10.0) -> ReleaseInfo:
    """Fetch one release from the fixed GitHub API origin by its exact tag.

    Only a plain ``v1.2.3``-style tag is accepted. The URL is always built from
    :data:`API_ORIGIN`, never from a URL or path stored on disk, so a tampered
    state file cannot redirect the metadata request.
    """

    cleaned = str(tag or "").strip()
    if (
        not cleaned
        or not re.fullmatch(r"v?[0-9][0-9A-Za-z._+-]*", cleaned)
        or cleaned.endswith((" ", "."))
    ):
        raise UpdateError(f"Unrecognised release tag: {tag!r}")
    url = (
        f"{API_ORIGIN}/repos/{GITHUB_REPO}/releases/tags/"
        f"{urllib.parse.quote(cleaned, safe='')}"
    )
    payload = _fetch_json(url, timeout=timeout)
    if str(payload.get("tag_name") or "").strip() != cleaned:
        raise UpdateError("GitHub returned a different release than requested.")
    if payload.get("draft") or payload.get("prerelease"):
        raise UpdateError("The pending release is no longer published.")
    release = _release_from_payload(payload)
    _require_bound_assets(release)
    return release


def trusted_release(release: ReleaseInfo, timeout: float = 10.0) -> ReleaseInfo:
    """Return the authoritative record for *release* before any download.

    A :class:`ReleaseInfo` can come from a cached check result or from a caller,
    so its asset URLs, names, and sizes are not independent proof. This resolves
    the same tag from the pinned Clipper repository API and refuses unless that
    published record names the same version. Every download then takes its
    installer, checksums, and signature from the returned record, never from the
    one supplied, so stale or tampered metadata cannot choose the bytes.
    """

    trusted = fetch_release_by_tag(release.tag or f"v{release.version}", timeout)
    if parse_version(trusted.version) != parse_version(release.version):
        raise UpdateError(
            f"The update is for {release.version}, but GitHub only publishes "
            f"Clipper {trusted.version} under {trusted.tag}."
        )
    return trusted


def _adopt_verified_installer(
    release: ReleaseInfo, source: Path, digest: str
) -> Path:
    """Copy a verified legacy temp download to the exact cache path."""

    target = _expected_cache_path(release)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".part")
        partial.unlink(missing_ok=True)
        shutil.copy2(source, partial)
        if sha256_file(partial).lower() != digest:
            partial.unlink(missing_ok=True)
            raise UpdateError("The copied installer failed SHA-256 verification.")
        partial.replace(target)
    except OSError as exc:
        raise UpdateNotVerified(
            "Could not move the cached installer into the update cache."
        ) from exc
    return target.resolve()


def _rewrite_pending_installer(
    release: ReleaseInfo, installer: Path, digest: str
) -> None:
    with _state_transaction() as state:
        pending = state.get("pending")
        if not isinstance(pending, dict):
            return
        pending["release"] = release.to_dict()
        pending["installer"] = str(installer)
        pending["sha256"] = digest
        state["pending"] = pending


def verify_pending_update(
    pending: tuple[ReleaseInfo, Path] | tuple[ReleaseInfo, Path, str] | None = None,
    *,
    timeout: float = 30.0,
) -> tuple[ReleaseInfo, Path]:
    """Re-verify a cached pending installer against trusted release metadata.

    This is the only entry point allowed to authorize an install. It performs
    network I/O and must therefore run on a worker thread, never the GUI
    thread. It looks the release up by tag on the fixed GitHub API origin
    (never a URL from mutable state), takes the installer name from the trusted
    metadata, re-downloads the published/signed checksums, and compares their
    SHA-256 with the cached file. Unsigned releases are accepted only when this
    build does not enforce a release key, matching :func:`download_installer`.

    *pending* is either the two-item tuple returned by
    :func:`load_pending_update` or the three-item record from the offline
    loader; both name the same release and path, so either arity is accepted.

    The return value stays ``(release, canonical path)``. On success the
    verified digest is registered in-process for exactly those bytes, so a
    caller that wants it calls :func:`verified_installer_digest` on the
    returned path instead of trusting a digest passed alongside the record.
    :func:`launch_installer` still re-hashes the file itself.

    On success the installer is registered in-process (the on-disk hash alone
    is not treated as proof). Transient failures raise
    :class:`UpdateNotVerified` and leave the download in place for a retry.
    """

    record = pending if pending is not None else _load_pending_record()
    if record is None:
        raise UpdateError("No pending update download was found.")
    if len(record) == 2:
        release, path = record  # type: ignore[misc]
    else:
        release, path, _current_digest = record  # type: ignore[misc]
    try:
        trusted = fetch_release_by_tag(release.tag or f"v{release.version}", timeout)
    except UpdateError as exc:
        raise UpdateNotVerified(str(exc)) from exc
    except Exception as exc:  # pragma: no cover - defensive
        raise UpdateNotVerified("Could not re-check the pending update.") from exc
    if not version_is_newer(trusted.version, __version__):
        raise UpdateError(
            f"Clipper {__version__} is already at least {trusted.version}."
        )
    if parse_version(trusted.version) != parse_version(release.version):
        raise UpdateError(
            f"The pending update is for {release.version}, but GitHub returned "
            f"{trusted.version}."
        )
    if not trusted.has_installer or not trusted.has_checksums:
        raise UpdateError(
            "The published release no longer offers a verifiable installer."
        )
    expected_path = _expected_cache_path(trusted)
    try:
        actual = _file_sha256(Path(path))
        listed = _trusted_installer_checksum(trusted, timeout)
    except UpdateError as exc:
        if isinstance(exc, UpdateNotVerified):
            raise
        raise UpdateNotVerified(str(exc)) from exc
    if actual != listed:
        raise UpdateError(
            "The cached installer no longer matches the published SHA-256; "
            "download it again."
        )
    _check_authenticode(Path(path))
    final = Path(path).resolve()
    if final != expected_path.resolve():
        final = _adopt_verified_installer(trusted, final, listed)
    _rewrite_pending_installer(trusted, final, listed)
    _remember_verified(final, listed)
    return trusted, final


def verified_installer_digest(installer: Path | str) -> str | None:
    """Trusted SHA-256 this process registered for *installer*, else ``None``.

    Use after :func:`verify_pending_update` (startup) or a successful
    :func:`download_installer` (fresh download) on the worker thread, e.g. to
    show a "verified" label. It is *not* an authorization token: the launch
    path re-hashes the file itself and never accepts a caller-supplied digest.
    """

    if not installer:
        return None
    try:
        return _verified_digest(Path(installer))
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Compact payload: eligibility, download, and verified staging
# --------------------------------------------------------------------------- #
# Compact payloads ship in 0.9.10. ``COMPACT_UPDATES`` is the single switch an
# operator controls; ``compact_updates_available()`` still ANDs it with a pinned
# signing key, so an unsigned build is dark no matter what this constant says. A
# release is only eligible when it also carries the complete signed payload trio
# and the install runs the provisioned stable launcher. Every other case falls
# back to the full installer.
COMPACT_UPDATES = True

# Download ceiling for the compact archive. It is far below the installer cap,
# and the exact size is pinned by the signed checksum file anyway.
MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_ENVELOPE_BYTES = 8 * 1024 * 1024

# Files the NSIS installer writes at install time. They are not part of any
# release payload, so a base manifest never lists them and a compact plan never
# removes them.
INSTALLER_GENERATED_FILES = frozenset({"Uninstall.exe"})


class CompactUpdateUnavailable(UpdateError):
    """The compact path cannot be used right now; the full installer should be."""


@dataclass(frozen=True)
class CompactPlan:
    """Everything needed to stage a compact update, or the reason there is none.

    ``eligible`` is the only field a caller must branch on. ``reason`` is a short,
    stable token suitable for logs and for explaining a fallback, never a raw
    download failure string (those can carry URLs).
    """

    eligible: bool
    reason: str
    release: ReleaseInfo | None = None
    base_manifest: dict[str, Any] | None = None
    envelope: dict[str, Any] | None = None
    plan_summary: dict[str, Any] | None = None
    payload_bytes: int = 0
    # The install root this plan was proved against. Stage and apply must use
    # exactly this root, never a re-resolved registry value.
    install_root: Path | None = None
    base_manifest_name: str = ""
    envelope_name: str = ""
    # The exact signed bytes this plan was validated against. The runner must
    # re-verify against these, not against anything re-fetched or re-derived, so
    # a later network response cannot change what gets installed.
    signed_manifest_bytes: bytes = b""
    signed_checksums_bytes: bytes = b""
    signed_signature_bytes: bytes = b""
    signed_envelope_bytes: bytes = b""

    def report(self) -> dict[str, Any]:
        return {
            "eligible": self.eligible,
            "reason": self.reason,
            "version": self.release.version if self.release else None,
            "base_version": self.release.payload_base_version if self.release else None,
            "install_root": str(self.install_root) if self.install_root else None,
            "base_manifest_name": self.base_manifest_name or None,
            "envelope_name": self.envelope_name or None,
            "plan": self.plan_summary,
            "payload_bytes": self.payload_bytes,
        }


def compact_updates_available() -> bool:
    """True only when this build both enables and can authenticate compact updates.

    Two independent conditions, deliberately not one: the operator switch and a
    trusted signing key. Without a key there is no way to bind a payload envelope
    to a release, so the path must stay closed even if the switch is flipped.
    """

    return bool(COMPACT_UPDATES) and signature_enforced()


def _local_install_root() -> Path | None:
    """The install folder whose payload a compact update could diff against."""

    exe = _registered_install_exe()
    if exe is None:
        return None
    return exe.parent


def _local_version_file_ok(root: Path) -> str | None:
    """Read BUILD_INFO.txt and return non-empty file hashes for a known version.

    A compact update is only meaningful when the local tree really is the exact
    release the payload was built from. ``BUILD_INFO.txt`` is payload content, so
    the base manifest verifies it like any other file; this helper only needs to
    prove the file is readable and names a version, and the manifest digest does
    the rest.
    """

    info = root / "BUILD_INFO.txt"
    try:
        text = info.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("clipper "):
            return stripped.split(None, 1)[1].strip()
    return None


def plan_compact_update(
    release: ReleaseInfo,
    *,
    install_root: Path | str | None = None,
    timeout: float = 30.0,
) -> CompactPlan:
    """Decide whether *release* can use the compact path for this install.

    This never mutates anything and never downloads the payload archive. It:

    1. refuses unless the build enables compact updates *and* has a trusted key;
    2. resolves the release through the pinned API (``trusted_release``);
    3. requires a complete compact payload trio on that trusted record;
    4. requires the local install to be the exact base version it names;
    5. downloads the base manifest and envelope over bounded HTTPS;
    6. proves the envelope matches the signed manifest digest from
       ``SHA256SUMS``, and that the base manifest matches the local install.

    Every failure returns ``eligible=False`` with a short reason; none of them
    raise, because the caller's correct response to all of them is the same: use
    the full installer.
    """

    if not compact_updates_available():
        return CompactPlan(False, "compact_disabled_or_untrusted")

    try:
        trusted = trusted_release(release, timeout)
    except UpdateError:
        return CompactPlan(False, "untrusted_release")
    if not trusted.has_compact_payload:
        return CompactPlan(False, "release_has_no_compact_payload")

    root = Path(install_root) if install_root is not None else _local_install_root()
    if root is None:
        return CompactPlan(False, "not_an_installed_build")
    if not root.is_dir():
        return CompactPlan(False, "install_root_missing")
    if _is_reparse_point(root):
        return CompactPlan(False, "install_root_unsupported")

    local_version = _local_version_file_ok(root)
    if local_version is None:
        return CompactPlan(False, "local_version_unknown")
    try:
        if parse_version(local_version) != parse_version(trusted.payload_base_version or ""):
            return CompactPlan(False, "base_version_mismatch")
        if parse_version(trusted.version) <= parse_version(local_version):
            return CompactPlan(False, "release_not_newer")
    except UpdateError:
        return CompactPlan(False, "base_version_invalid")

    # Asset filenames are part of the signed chain: the envelope's filename must
    # name the target version, and the base manifest's filename must name the
    # exact base version. A mismatch would make the runner's on-disk chain
    # impossible to lay out without rewriting a signed name.
    try:
        envelope_name = _safe_asset_name(
            trusted.payload_envelope_name, _PAYLOAD_ENVELOPE_NAME_RE, "payload envelope"
        )
        base_name = _safe_asset_name(
            trusted.payload_base_manifest_name, _BASE_MANIFEST_NAME_RE, "base manifest"
        )
    except UpdateError:
        return CompactPlan(False, "compact_asset_name_invalid")
    envelope_version = _PAYLOAD_ENVELOPE_NAME_RE.fullmatch(envelope_name).group(1)  # type: ignore[union-attr]
    base_name_version = _BASE_MANIFEST_NAME_RE.fullmatch(base_name).group(1)  # type: ignore[union-attr]
    try:
        if parse_version(envelope_version) != parse_version(trusted.version):
            return CompactPlan(False, "envelope_name_version_mismatch")
        if parse_version(base_name_version) != parse_version(
            trusted.payload_base_version or ""
        ):
            return CompactPlan(False, "base_manifest_name_version_mismatch")
    except UpdateError:
        return CompactPlan(False, "compact_asset_name_invalid")

    # Signed size of the payload archive, straight from the trusted release.
    payload_size = int(trusted.payload_size or 0)
    if payload_size <= 0 or payload_size > MAX_PAYLOAD_BYTES:
        return CompactPlan(False, "payload_size_unusable")

    try:
        envelope_bytes = _fetch_bytes(
            trusted.payload_envelope_url or "", timeout, MAX_ENVELOPE_BYTES
        )
        base_manifest_bytes = _fetch_bytes(
            trusted.payload_base_manifest_url or "", timeout, MAX_MANIFEST_BYTES
        )
        checksums_text, signature_bytes = _trusted_checksums_capture(trusted, timeout)
    except UpdateError:
        return CompactPlan(False, "compact_metadata_unavailable")

    listing = parse_checksums(checksums_text)
    envelope_digest = hashlib.sha256(envelope_bytes).hexdigest()
    base_manifest_digest = hashlib.sha256(base_manifest_bytes).hexdigest()
    payload_digest = listing.get((trusted.payload_name or "").lower())
    if listing.get((trusted.payload_envelope_name or "").lower()) != envelope_digest:
        return CompactPlan(False, "envelope_not_in_signed_checksums")
    if listing.get((trusted.payload_base_manifest_name or "").lower()) != base_manifest_digest:
        return CompactPlan(False, "base_manifest_not_in_signed_checksums")
    if not payload_digest:
        return CompactPlan(False, "payload_not_in_signed_checksums")

    try:
        envelope = json.loads(envelope_bytes.decode("utf-8"))
        base_manifest = load_manifest_bytes(base_manifest_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError, ManifestError):
        return CompactPlan(False, "compact_metadata_malformed")
    if not isinstance(envelope, dict):
        return CompactPlan(False, "compact_metadata_malformed")

    # The envelope must describe this exact release and this exact base manifest.
    if str(envelope.get("target_version", "")) != trusted.version:
        return CompactPlan(False, "envelope_target_mismatch")
    if str(envelope.get("base_version", "")) != str(trusted.payload_base_version):
        return CompactPlan(False, "envelope_base_mismatch")
    if envelope.get("base_manifest_sha256") != base_manifest_digest:
        return CompactPlan(False, "envelope_base_digest_mismatch")
    embedded = envelope.get("target_manifest")
    if not isinstance(embedded, dict):
        return CompactPlan(False, "envelope_target_manifest_missing")
    try:
        embedded_digest = manifest_digest(embedded)
    except ManifestError:
        return CompactPlan(False, "envelope_target_manifest_malformed")
    if embedded_digest != envelope.get("target_manifest_sha256"):
        return CompactPlan(False, "envelope_target_digest_mismatch")

    try:
        plan = diff_manifests(base_manifest, embedded)
        verification = verify_base(
            root, base_manifest, allow_extra=True, target_paths=plan.deliverables
        )
    except (ManifestError, OSError):
        # A linked, unreadable or otherwise unmanageable local tree can never be
        # a compact base; the caller falls back to the full installer.
        return CompactPlan(False, "base_unreadable")
    if not verification.ok:
        reason = (
            "base_missing" if verification.missing
            else "base_corrupted" if verification.corrupted
            else "base_extra_conflict" if verification.extra_conflicts
            else "base_unreadable"
        )
        return CompactPlan(False, reason)

    return CompactPlan(
        True,
        "eligible",
        release=trusted,
        base_manifest=base_manifest,
        envelope=envelope,
        plan_summary=plan.summary(),
        payload_bytes=payload_size,
        install_root=root,
        base_manifest_name=base_name,
        envelope_name=envelope_name,
        signed_manifest_bytes=base_manifest_bytes,
        signed_checksums_bytes=checksums_text.encode("utf-8"),
        signed_signature_bytes=signature_bytes,
        signed_envelope_bytes=envelope_bytes,
    )


def download_compact_payload(
    candidate: CompactPlan,
    destination: Path | str | None = None,
    progress: DownloadProgress | None = None,
    timeout: float = 60.0,
) -> Path:
    """Download the compact archive and prove it matches the signed digest.

    The archive is written to a ``.part`` file, hashed, and only then renamed.
    On any mismatch the partial file is removed, so a later run can never pick up
    half a payload.
    """

    if not candidate.eligible or candidate.release is None or candidate.envelope is None:
        raise CompactUpdateUnavailable("No eligible compact update to download.")

    trusted = candidate.release
    name = _safe_asset_name(trusted.payload_name, _PAYLOAD_NAME_RE, "payload")
    listing = parse_checksums(_trusted_checksums_text(trusted, timeout))
    expected = listing.get(name.lower())
    if not expected:
        raise CompactUpdateUnavailable("The compact payload is not in the signed checksums.")

    created_dir: Path | None = None
    if destination is None:
        created_dir = Path(tempfile.mkdtemp(prefix="clipper-payload-"))
        target = created_dir / name
    else:
        target = Path(destination)
        if target.name != name:
            raise UpdateError("Payload destination name does not match the release asset.")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")

    def _cleanup() -> None:
        partial.unlink(missing_ok=True)
        if created_dir is not None and created_dir.is_dir():
            shutil.rmtree(created_dir, ignore_errors=True)

    if target.is_file() and sha256_file(target).lower() == expected:
        return target

    target.unlink(missing_ok=True)
    digest = hashlib.sha256()
    downloaded = 0
    try:
        with _open_url(trusted.payload_url or "", timeout) as response:
            content_type = str(response.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type or "text/plain" in content_type:
                raise UpdateError("The payload URL returned a web page.")
            with partial.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > MAX_PAYLOAD_BYTES:
                        raise UpdateError("The compact payload exceeded the size limit.")
                    handle.write(chunk)
                    digest.update(chunk)
                    if progress:
                        progress(downloaded, candidate.payload_bytes or downloaded)
        if downloaded == 0:
            raise UpdateError("The compact payload download was empty.")
        if candidate.payload_bytes and downloaded != candidate.payload_bytes:
            raise UpdateError("The compact payload download was truncated.")
        if digest.hexdigest() != expected:
            raise UpdateError("The compact payload failed SHA-256 verification.")
        partial.replace(target)
    except (OSError, urllib.error.URLError) as exc:
        _cleanup()
        raise UpdateError(f"Could not download the compact payload: {exc}") from exc
    except UpdateError:
        _cleanup()
        raise
    return target


def stage_compact_update(
    candidate: CompactPlan,
    payload_archive: Path | str,
    work_root: Path | str,
) -> StageResult:
    """Materialise the target tree in *work_root* without touching the install.

    Refuses unless the plan is still eligible and bound to the exact install root
    it was proved against, re-verifies the base immediately before staging, and
    verifies every staged file against the target manifest. The install tree is
    only ever read. Staging must share a volume with the install (the later swap
    is a rename) and have room for the complete target tree.
    """

    if not candidate.eligible or candidate.base_manifest is None or candidate.envelope is None:
        raise CompactUpdateUnavailable("No eligible compact update to stage.")
    if candidate.release is None:
        raise CompactUpdateUnavailable("No eligible compact update to stage.")

    root = Path(candidate.install_root) if candidate.install_root is not None else None
    if root is None:
        raise CompactUpdateUnavailable(
            "The plan is not bound to an install root; re-run eligibility."
        )
    if not root.is_dir():
        raise CompactUpdateUnavailable("The bound install root no longer exists.")
    if _is_reparse_point(root):
        raise CompactUpdateUnavailable("The bound install root is a reparse point.")

    archive = Path(payload_archive)
    if not archive.is_file() or _is_reparse_point(archive):
        raise CompactUpdateUnavailable("The payload archive is missing or linked.")

    work = Path(work_root)
    if _is_reparse_point(work):
        raise CompactUpdateUnavailable("The staging root is a reparse point.")
    if not update_activate._same_volume(work, root):
        raise CompactUpdateUnavailable(
            "The staging root is on a different volume from the install."
        )

    target_manifest = candidate.envelope.get("target_manifest")
    if not isinstance(target_manifest, dict):
        raise CompactUpdateUnavailable("The envelope has no target manifest.")
    plan = diff_manifests(candidate.base_manifest, target_manifest)

    # A compact stage must never write outside the staged tree: the payload's own
    # entry names are validated by read_payload_entries, and the plan's removals
    # are restricted to the Clipper-owned bundle here.
    for relative in plan.removed:
        if not relative.startswith("_internal/") and relative not in INSTALLER_GENERATED_FILES:
            raise CompactUpdateUnavailable(
                "The compact plan would remove a path outside the app bundle."
            )
    for relative in plan.deliverables:
        if relative in INSTALLER_GENERATED_FILES:
            raise CompactUpdateUnavailable(
                "The compact plan would overwrite an installer-generated file."
            )

    target_bytes = int(target_manifest.get("total_bytes") or 0)
    available = update_activate._nearest_existing(work)
    try:
        free = shutil.disk_usage(available).free
    except OSError as exc:
        raise CompactUpdateUnavailable("Could not check free space for staging.") from exc
    if free < target_bytes + 16 * 1024 * 1024:
        raise CompactUpdateUnavailable(
            "There is not enough free space on the install volume to stage the update."
        )

    return stage_payload(
        root,
        candidate.base_manifest,
        target_manifest,
        plan,
        archive,
        work,
        link_mode="copy",
    )


def run_compact_update(
    candidate: CompactPlan,
    *,
    payload_archive: Path | str | None = None,
    timeout: float = 60.0,
    activate_now: bool = False,
    state_root: Path | str | None = None,
) -> ActivationJournal | StageResult:
    """Download, stage, and (optionally) activate a compact update.

    This is the one function that can replace install files, and it does so only
    when *activate_now* is explicitly true. The default returns the verified
    staging result and installs nothing.

    Even with *activate_now*, activation is refused unless this build passes the
    same gate as selection (``compact_updates_available``), the plan is still
    eligible, and the platform is Windows. Any failure leaves the previous
    install in place.
    """

    from . import update_activate

    if not candidate.eligible or candidate.release is None:
        raise CompactUpdateUnavailable("No eligible compact update to run.")
    if not compact_updates_available():
        raise CompactUpdateUnavailable(
            "Compact updates are not enabled with a trusted key in this build."
        )

    archive = Path(payload_archive) if payload_archive is not None else download_compact_payload(
        candidate, timeout=timeout
    )
    root = Path(candidate.install_root) if candidate.install_root is not None else None
    if root is None:
        raise CompactUpdateUnavailable(
            "The plan is not bound to an install root; re-run eligibility."
        )
    if not root.is_dir():
        raise CompactUpdateUnavailable("The bound install root no longer exists.")

    if not activate_now:
        mapping_root = (
            Path(state_root) if state_root is not None else _default_state_root()
        )
        try:
            with update_activate.transaction_lock(mapping_root):
                work_root = update_activate.prepare_activation_root(
                    root,
                    candidate.release.version,
                    state_root=mapping_root,
                )
                return stage_compact_update(candidate, archive, work_root)
        except update_activate.SetupInterlockBlocked as exc:
            raise CompactUpdateUnavailable(str(exc)) from exc
        except update_activate.TransactionBusy as exc:
            raise CompactUpdateUnavailable(
                "another update transaction is active; refusing to stage"
            ) from exc

    if not update_activate.activation_supported():
        raise ActivationBlocked("Compact activation is only supported on Windows.")

    resolved_state_root = (
        Path(state_root) if state_root is not None else _default_state_root()
    )
    try:
        with update_activate.transaction_lock(resolved_state_root):
            # A previous interrupted attempt must be resolved before another.
            update_activate.recover_interrupted_activation(
                resolved_state_root,
                install_dir=root,
                public_keys=UPDATE_PUBLIC_KEYS,
            )

            work_root = update_activate.prepare_activation_root(
                root, candidate.release.version, state_root=resolved_state_root
            )
            staged = stage_compact_update(candidate, archive, work_root)
            target_manifest = candidate.envelope.get("target_manifest") if candidate.envelope else None
            if not isinstance(target_manifest, dict):
                raise CompactUpdateUnavailable("The envelope has no target manifest.")

            return update_activate.activate(
                root,
                staged.staging_root,
                target_manifest,
                version=candidate.release.version,
                base_version=candidate.release.payload_base_version or "",
                state_root=resolved_state_root,
                base_manifest=candidate.base_manifest,
            )
    except update_activate.SetupInterlockBlocked as exc:
        raise CompactUpdateUnavailable(str(exc)) from exc
    except update_activate.TransactionBusy as exc:
        raise CompactUpdateUnavailable(
            "another update transaction is active; refusing to run"
        ) from exc


def _default_state_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "Clipper"


def recover_pending_activation() -> str:
    """Resolve an interrupted compact activation. Safe and cheap.

    NOT wired into the desktop app or any launcher on purpose. Recovery is only
    sound when something runs while the install directory may be empty; the app
    itself lives in that directory, so during the dangerous window there is no
    Clipper executable to call this. Wiring it into ``Clipper.desktop.main``
    would cover only the benign cases and would create a false sense that
    interruption is handled.

    It remains as the single documented entry point for a future always-available
    caller (a stable supervisor or an installer/OS hook). Until that exists, a
    compact activation must not be enabled in a shipped build; see
    ``ACTIVATION-DESIGN.md``.

    Returns the recovery outcome so a caller can log it. Never raises: a broken
    journal must not stop Clipper from starting.
    """

    from . import update_activate

    if not update_activate.activation_supported():
        return "none"
    state_root = Path(_default_state_root())
    if update_activate.setup_interlock_present(state_root):
        return "unresolved"
    try:
        return update_activate.recover_interrupted_activation(state_root)
    except Exception:  # pragma: no cover - defensive: startup must never fail
        return "unresolved"


@dataclass(frozen=True)
class PendingUpdateStatus:
    """What the GUI may do with a cached update without a network request."""

    release: ReleaseInfo
    installer: Path
    auto_attempts: int
    automatic_allowed: bool
    manual_allowed: bool
    reason: str = ""


def _retry_release_key(release: ReleaseInfo) -> str:
    return f"{release.version}:{release.tag}"


def pending_retry_count(release: ReleaseInfo) -> int:
    """How many times this exact release already failed to auto-install."""

    retry = load_state().get("retry")
    if not isinstance(retry, dict):
        return 0
    if str(retry.get("key") or "") != _retry_release_key(release):
        return 0
    return max(0, _safe_int(retry.get("attempts", 0), 0))


def _record_auto_attempt(release: ReleaseInfo) -> int:
    key = _retry_release_key(release)
    attempts = 1
    with _state_transaction() as state:
        retry = state.get("retry")
        if isinstance(retry, dict) and str(retry.get("key") or "") == key:
            attempts = max(0, _safe_int(retry.get("attempts", 0), 0)) + 1
        state["retry"] = {
            "key": key,
            "attempts": attempts,
            "last_attempt": time.time(),
            "app_pid": os.getpid(),
            "outcome": "attempting",
            "detail": "",
        }
    return attempts


def _record_auto_outcome(release: ReleaseInfo, outcome: str, detail: str = "") -> None:
    key = _retry_release_key(release)
    with _state_transaction() as state:
        retry = state.get("retry")
        previous = retry if isinstance(retry, dict) else {}
        attempts = 0
        if str(previous.get("key") or "") == key:
            attempts = max(0, _safe_int(previous.get("attempts", 0), 0))
        state["retry"] = {
            "key": key,
            "attempts": max(attempts, 1),
            "last_attempt": _safe_float(previous.get("last_attempt"), time.time()),
            "app_pid": previous.get("app_pid"),
            "outcome": str(outcome)[:80],
            "detail": str(detail)[:400],
        }


def pending_update_status(release: ReleaseInfo, installer: Path | str) -> PendingUpdateStatus:
    """Local-only decision helper for the GUI (no network, no hashing twice).

    Folds in the detached helper's durable result, so a failed install is
    remembered across restarts and the app never closes itself in a retry loop.
    """

    state = load_state()
    retry = state.get("retry")
    key = _retry_release_key(release)
    attempts = 0
    outcome = ""
    detail = ""
    launched_by = None
    if isinstance(retry, dict) and str(retry.get("key") or "") == key:
        attempts = max(0, _safe_int(retry.get("attempts", 0), 0))
        outcome = str(retry.get("outcome") or "")
        detail = str(retry.get("detail") or "")
        launched_by = retry.get("app_pid")
    result = read_helper_outcome()
    if result is not None and result.key == key:
        outcome = result.outcome or outcome
        detail = result.detail or detail
        attempts = max(attempts, result.attempt)
        _record_auto_outcome(release, outcome, detail)
        _clear_helper_outcome()
    elif (
        outcome == "attempting"
        and launched_by is not None
        and _safe_int(launched_by, -1) != os.getpid()
    ):
        # A previous process handed off to the helper but the helper never
        # wrote a result (crash, kill, or a start failure): treat it as failed
        # so the next start offers a manual retry instead of closing again.
        outcome = "no-result"
        detail = "The installer helper did not report an outcome."
        _record_auto_outcome(release, outcome, detail)
    automatic = attempts < MAX_AUTO_ATTEMPTS and outcome not in {
        "failed",
        "installer-failed",
        "launch-failed",
        "aborted",
        "timeout",
        "no-result",
        "installed",
    }
    reason = ""
    if not automatic:
        reason = install_failure_message(outcome, detail)
    return PendingUpdateStatus(
        release=release,
        installer=Path(installer),
        auto_attempts=attempts,
        automatic_allowed=automatic,
        manual_allowed=Path(installer).is_file(),
        reason=reason,
    )


def record_update_outcome(
    release: ReleaseInfo, outcome: str, detail: str = ""
) -> None:
    """Record how a helper handoff ended: ``installed``, ``installer-failed``…

    A failed outcome keeps the download and disarms further automatic attempts.
    :func:`launch_installer` calls this automatically; the GUI may also use it
    after its own handoff step.
    """

    _record_auto_outcome(release, outcome, detail)


def clear_update_retry(release: ReleaseInfo | None = None) -> None:
    """Forget automatic-attempt history (after a manual retry or new download)."""

    with _state_transaction() as state:
        retry = state.get("retry")
        if not isinstance(retry, dict):
            return
        if release is not None and str(retry.get("key") or "") != _retry_release_key(
            release
        ):
            return
        state.pop("retry", None)


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if result != result or result in (float("inf"), float("-inf")):
        return default
    return result


def _validate_cached_release(value: Any) -> ReleaseInfo:
    """Parse a cached release record and require GitHub-owned asset URLs.

    The state file is same-user mutable, so a cached record whose asset URLs
    point anywhere but this repo's release for its own tag is treated as
    invalid; callers then re-check against the pinned API origin.
    """

    if not isinstance(value, dict):
        raise UpdateError("Cached update metadata is not a release record.")
    release = ReleaseInfo.from_dict(value)
    _require_bound_assets(release)
    return release


def check_with_cache(
    current: str = __version__,
    max_age: float = CHECK_INTERVAL_SECONDS,
    force: bool = False,
    timeout: float = 10.0,
) -> tuple[ReleaseInfo | None, bool]:
    """Check GitHub, using a cached result for *max_age* seconds.

    Returns ``(release_or_none, from_cache)``. A cached release is re-filtered
    against *current* so a local upgrade still turns the banner off.

    Cached metadata is only trusted when its asset URLs are bound to this
    repo's release for its own tag; anything else falls back to a fresh check
    against the pinned API origin. The network call happens outside the state
    lock; only the final merge is locked and it touches nothing but the check
    result, so a pending download, retry budget, or a newer release chosen
    meanwhile is never erased.
    """

    state = load_state()
    now = time.time()
    checked_at = _safe_float(state.get("checked_at", 0))
    cached = state.get("release")
    if not force and cached and now - checked_at < max_age:
        try:
            release = _validate_cached_release(cached)
        except (TypeError, ValueError, OverflowError, UpdateError):
            return check_with_cache(current, max_age, force=True, timeout=timeout)
        return (release if version_is_newer(release.version, current) else None), True

    latest = fetch_latest(timeout=timeout)
    latest_dict = latest.to_dict()
    with _state_transaction() as fresh:
        # Another writer (a newer check, the user selecting a release, or a
        # poisoned cached record) may have landed while we were on the network.
        # Never clobber it, and never touch "pending"/"retry" here.
        newer_check = _safe_float(fresh.get("checked_at", 0)) >= now
        selected = fresh.get("release")
        selected_is_newer = False
        if isinstance(selected, dict):
            try:
                _validate_cached_release(selected)
            except UpdateError:
                selected_is_newer = False
            else:
                try:
                    selected_is_newer = version_is_newer(
                        str(selected.get("version") or "0"), latest.version
                    )
                except UpdateError:
                    selected_is_newer = False
        if not newer_check and not selected_is_newer:
            fresh["checked_at"] = now
            fresh["current"] = current
            fresh["release"] = latest_dict
    return (latest if version_is_newer(latest.version, current) else None), False


def parse_checksums(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if match:
            result[match.group(2).strip().lower()] = match.group(1).lower()
    return result


def _fetch_text(url: str, timeout: float = 30.0) -> str:
    return _fetch_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def _fetch_bytes(url: str, timeout: float = 30.0, limit: int = 4 * 1024 * 1024) -> bytes:
    _validate_https_url(url)
    try:
        with _open_url(url, timeout) as response:
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise UpdateError("Update metadata is unreasonably large.")
            return raw
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"Update metadata returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Could not download update metadata: {exc.reason}") from exc
    except TimeoutError as exc:
        raise UpdateError("The update metadata request timed out.") from exc


def download_installer(
    release: ReleaseInfo,
    destination: Path | str | None = None,
    progress: DownloadProgress | None = None,
    timeout: float = 60.0,
) -> Path:
    """Download and SHA-256 verify the release installer.

    The installer, checksums, and signature are all taken from the authoritative
    record for this tag (see :func:`trusted_release`), so a cached or
    caller-supplied :class:`ReleaseInfo` cannot redirect the download or supply
    its own checksum file.
    """

    release = trusted_release(release, timeout)
    if not release.has_installer:
        raise UpdateError(
            "This release has no Windows installer. Download it from "
            f"{release.page_url}"
        )
    name = _safe_installer_name(release.installer_name, release.version)
    if release.installer_size > MAX_INSTALLER_BYTES:
        raise UpdateError("The release installer exceeds the download size limit.")

    created_dir: Path | None = None
    if destination is None:
        created_dir = Path(tempfile.mkdtemp(prefix="clipper-update-"))
        target = created_dir / name
    else:
        target = Path(destination)
        if target.name != name:
            raise UpdateError("Installer destination name does not match release asset.")
    target.parent.mkdir(parents=True, exist_ok=True)
    if created_dir is not None:
        try:
            target.resolve().relative_to(created_dir.resolve())
        except ValueError as exc:
            raise UpdateError("Installer destination escaped the temp directory.") from exc
    partial = target.with_suffix(target.suffix + ".part")

    def cleanup_partial() -> None:
        partial.unlink(missing_ok=True)
        if created_dir is not None and created_dir.is_dir():
            shutil.rmtree(created_dir, ignore_errors=True)

    checksums_text = ""
    try:
        checksums_text = _trusted_checksums_text(release, timeout)
    except UpdateError:
        if created_dir is not None:
            shutil.rmtree(created_dir, ignore_errors=True)
        raise
    except Exception:
        if created_dir is not None:
            shutil.rmtree(created_dir, ignore_errors=True)
        raise
    expected = parse_checksums(checksums_text).get(name.lower())
    if not expected:
        if created_dir is not None:
            shutil.rmtree(created_dir, ignore_errors=True)
        raise UpdateError(
            f"The release checksums do not list {name}; refusing to install it."
        )
    if target.is_file() and sha256_file(target).lower() == expected:
        # A verified installer from an earlier attempt is already on disk.
        _check_authenticode(target)
        _remember_verified(target, expected)
        _FRESH_DOWNLOADS.add(os.path.normcase(str(target.resolve())))
        return target

    try:
        target.unlink(missing_ok=True)
    except OSError:
        if created_dir is not None:
            shutil.rmtree(created_dir, ignore_errors=True)
        raise UpdateError("Could not replace the previous cached installer.")

    digest = hashlib.sha256()
    downloaded = 0
    total = release.installer_size
    try:
        with _open_url(release.installer_url or "", timeout) as response:
            content_type = str(response.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type or "text/plain" in content_type:
                raise UpdateError("The installer URL returned a web page, not an installer.")
            try:
                response_size = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                response_size = 0
            if response_size > MAX_INSTALLER_BYTES:
                raise UpdateError("The installer exceeds the download size limit.")
            total = response_size or total
            with partial.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > MAX_INSTALLER_BYTES:
                        raise UpdateError("The installer exceeded the download size limit.")
                    handle.write(chunk)
                    digest.update(chunk)
                    if progress:
                        progress(downloaded, total)
    except UpdateError:
        cleanup_partial()
        raise
    except urllib.error.HTTPError as exc:
        cleanup_partial()
        raise UpdateError(f"Installer download returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        cleanup_partial()
        raise UpdateError(f"Download failed: {exc.reason}") from exc
    except OSError as exc:
        cleanup_partial()
        raise UpdateError(f"Could not save the installer: {exc}") from exc

    try:
        if downloaded == 0:
            raise UpdateError("The downloaded installer is empty.")
        if release.installer_size > 0 and downloaded != release.installer_size:
            raise UpdateError(
                f"Installer download is truncated ({downloaded} of "
                f"{release.installer_size} bytes)."
            )
        with partial.open("rb") as handle:
            if handle.read(2) != b"MZ":
                raise UpdateError("The downloaded file is not a Windows executable.")
        actual = digest.hexdigest()
        if actual != expected:
            raise UpdateError(
                "The downloaded installer failed SHA-256 verification "
                f"(expected {expected[:12]}..., got {actual[:12]}...)."
            )
        partial.replace(target)
        try:
            _check_authenticode(target)
        except UpdateError:
            target.unlink(missing_ok=True)
            raise
        _remember_verified(target, expected)
        _FRESH_DOWNLOADS.add(os.path.normcase(str(target.resolve())))
    except UpdateError:
        cleanup_partial()
        raise
    except OSError as exc:
        cleanup_partial()
        raise UpdateError(f"Could not finalize the installer: {exc}") from exc
    return target


def cleanup_download(path: Path | str) -> None:
    """Remove a verified installer and its unique download directory."""

    try:
        target = Path(path).resolve()
        parent = target.parent
        temp_root = Path(tempfile.gettempdir()).resolve()
        if parent.name.startswith("clipper-update-"):
            try:
                parent.relative_to(temp_root)
            except ValueError:
                return
            shutil.rmtree(parent, ignore_errors=True)
    except OSError:
        pass


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _registered_install_exe() -> Path | None:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Clipper") as key:
                folder = str(winreg.QueryValueEx(key, "InstallDir")[0])
                candidate = Path(folder) / "Clipper.exe"
                if candidate.is_file():
                    return candidate
        except OSError:
            pass
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidate = Path(local) / "Programs" / "Clipper" / "Clipper.exe"
        if candidate.is_file():
            return candidate
    return None


def installed_exe() -> Path:
    """Best guess at the installed Clipper.exe path."""

    registered = _registered_install_exe()
    if registered is not None:
        return registered
    return Path(sys.executable)


def is_installed_build() -> bool:
    """True when running the frozen app from the registered install folder."""

    if not getattr(sys, "frozen", False) or os.name != "nt":
        return False
    exe = Path(sys.executable).resolve()
    if exe.name.lower() != "clipper.exe":
        return False
    registered = _registered_install_exe()
    if registered is None:
        return False
    try:
        return exe == registered.resolve()
    except OSError:
        return False


def installed_release_proof() -> tuple[Path, str] | None:
    """Prove the running install root and the version its own tree names.

    An automatic fallback must not trust ``__version__`` or a plain local flag:
    the app has to be the registered installed build, its executable has to still
    exist at that root, and the payload's own ``BUILD_INFO.txt`` has to name a
    version. Returns ``(root, BUILD_INFO version)`` or ``None``.
    """

    if os.name != "nt" or not is_installed_build():
        return None
    try:
        exe = installed_exe()
        root = exe.parent
        if not exe.is_file() or not (root / "Clipper.exe").is_file():
            return None
    except (OSError, ValueError):
        return None
    version = _local_version_file_ok(root)
    if not version:
        return None
    return root, version


def _existing_clipper_exe(folder: str | Path | None) -> Path | None:
    """``folder\\Clipper.exe`` when that file really exists, else ``None``."""

    if folder is None:
        return None
    try:
        candidate = Path(folder) / "Clipper.exe"
        return candidate if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def install_folder() -> Path | None:
    """The install folder Setup itself would resolve, for messages only.

    Setup prefers the uninstall entry, then ``Software\\Clipper``, then App
    Paths, and every step requires a real ``Clipper.exe``; this mirrors that
    order so a failure message can name the same folder Setup used. The result
    is display-only: nothing is written, moved, or launched from it.
    """

    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - Windows-only module
        return None
    registrable = (
        (
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper",
            "InstallLocation",
        ),
        (r"Software\Clipper", "InstallDir"),
    )
    for key_path, value_name in registrable:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                folder = str(winreg.QueryValueEx(key, value_name)[0]).strip()
        except OSError:
            continue
        exe = _existing_clipper_exe(folder)
        if exe is not None:
            return exe.parent
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe",
        ) as key:
            value = str(winreg.QueryValueEx(key, "")[0]).strip()
    except OSError:
        value = ""
    # Setup drops the trailing "\Clipper.exe" (12 characters) and then requires a
    # real Clipper.exe in the remainder; mirror that check exactly rather than
    # guessing at the value's name.
    if len(value) > 12:
        exe = _existing_clipper_exe(value[:-12])
        if exe is not None:
            return exe.parent
    local = os.environ.get("LOCALAPPDATA")
    exe = _existing_clipper_exe(Path(local) / "Programs" / "Clipper" if local else None)
    return exe.parent if exe is not None else None


def _display_path(path: Path | None) -> str:
    """A path safe to put in a label, tooltip, or dialog."""

    if path is None:
        return ""
    text = "".join(
        char for char in str(path) if char >= " " and char != "\x7f"
    )
    return text.strip()


_INSTALLER_FAILED_DETAIL_RE = re.compile(r"installer failed:\s*(-?\d+)", re.IGNORECASE)


def _installer_exit_code(detail: str) -> int | None:
    match = _INSTALLER_FAILED_DETAIL_RE.search(str(detail or ""))
    if match is None:
        return None
    try:
        return int(match.group(1))
    except ValueError:  # pragma: no cover - regex only admits digits
        return None


def _launcher_display_path(folder: Path | None) -> str:
    """The sibling launcher folder for *folder*, display-only."""

    if folder is None:
        return ""
    return _display_path(folder.parent / "ClipperLauncher")


def install_failure_message(outcome: str, detail: str = "") -> str:
    """Concise, actionable result for a handoff that did not install.

    The installer's raw ``detail`` stays in ``update.log`` and the recorded retry
    state; it is not appended here. Exit 4 is Setup refusing the launcher folder,
    and exit 5 is the same refusal reached after the main payload step, so the
    wording only promises that the launcher folder itself was untouched (an
    older installer reports both cases as 4). The folder is resolved once, in
    Setup's own registry order, and is displayed only - never adopted or run.
    """

    outcome = str(outcome or "")
    code = (
        _installer_exit_code(detail)
        if outcome in ("", "installer-failed")
        else None
    )
    if code in (4, 5):
        launcher = _launcher_display_path(install_folder())
        if launcher:
            if code == 5:
                return (
                    f"Setup stopped at its launcher step: {launcher} is not a "
                    "Clipper launcher folder. Nothing was written to that folder. "
                    "Rename it as a backup, then retry."
                )
            return (
                f"Setup could not use {launcher}: it is not a Clipper launcher "
                "folder. Nothing was written to that folder. Rename it as a "
                "backup, then retry."
            )
        if code == 5:
            return (
                "Setup stopped at its launcher step: the launcher folder is not a "
                "Clipper launcher folder. Nothing was written to that folder. "
                "Rename it as a backup, then retry."
            )
        return (
            "Setup could not use the launcher folder beside the install folder: "
            "it is not a Clipper launcher folder. Nothing was written to that "
            "folder. Rename it as a backup, then retry."
        )
    if code == 8:
        return (
            "Setup installed Clipper but could not clear its update record, so "
            "Clipper stays paused. Contact support before opening Clipper again."
        )
    if code == 7:
        return (
            "Setup could not verify the automatic update hand-off, so nothing was "
            "changed. Retry the update."
        )
    if code == 6:
        return (
            "Setup could not take the Clipper update lock, so nothing was changed. "
            "Close Clipper, then retry the update."
        )
    if code == 3:
        folder = _display_path(install_folder())
        where = f" {folder}" if folder else " the install folder"
        return (
            f"Setup stopped because{where} is not a confirmed Clipper folder and "
            "is not empty. Nothing there was changed. Choose an empty folder or "
            "uninstall the other software, then retry."
        )
    if code == 2:
        return (
            "Setup could not close the running copy of Clipper. Close Clipper, "
            "then retry."
        )
    if code == 1:
        return "Setup was closed before it finished. Retry to install the update."
    if outcome == "integrity-failed":
        return (
            "The installer changed after Clipper verified it, so it was not run. "
            "Download the update again."
        )
    if outcome == "interlocked":
        return (
            "Another update was applying, so the full installer was not started. "
            "Retry the update."
        )
    if outcome == "interlock-failed":
        return (
            "The install or the signed update changed, so the full installer was "
            "not started. Retry the update."
        )
    if outcome == "marker-failed":
        return (
            "Clipper could not record that an automatic Setup was starting, so it "
            "was not run. Retry the update."
        )
    if outcome == "installer-uncertain":
        return (
            "Setup's outcome could not be confirmed. Clipper will not run it again "
            "automatically; use the full installer or contact support."
        )
    if outcome == "timeout":
        return "Setup took too long and was stopped. Retry to install the update."
    if outcome == "launch-failed":
        return "Setup could not be started. Retry to install the update."
    return "The last install attempt did not finish. Retry to install the update."


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _update_log(message: str) -> None:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    path = Path(base) / "Clipper" / "update.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def _update_status_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "Clipper" / "update-result.json"


@dataclass(frozen=True)
class HelperOutcome:
    """Durable result written by the detached installer helper."""

    key: str
    outcome: str
    detail: str
    attempt: int
    written: str


def read_helper_outcome() -> HelperOutcome | None:
    """Read the helper's durable result file; UTF-8 with or without BOM."""

    try:
        raw = _update_status_path().read_bytes()
    except OSError:
        return None
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return HelperOutcome(
        key=str(payload.get("key") or ""),
        outcome=str(payload.get("outcome") or ""),
        detail=str(payload.get("detail") or ""),
        attempt=max(0, _safe_int(payload.get("attempt", 0), 0)),
        written=str(payload.get("written") or ""),
    )


def _clear_helper_outcome() -> None:
    try:
        _update_status_path().unlink(missing_ok=True)
    except OSError:
        pass


def _write_helper_script(path: Path, lines: list[str]) -> None:
    """Write a PowerShell 5.1 script as CRLF UTF-8 with a BOM.

    Windows PowerShell 5.1 decodes a BOM-less .ps1 as ANSI, which mangles
    non-ASCII install paths. Lines are normalised first so a line that already
    ends in CR cannot become ``\\r\\r\\n`` when joined.
    """

    normalised: list[str] = []
    for line in lines:
        replaced = str(line).replace("\r\n", "\n").replace("\r", "\n")
        parts = replaced.split("\n")
        if len(parts) > 1 and parts[-1] == "":
            parts.pop()
        normalised.extend(parts)
    text = "\r\n".join(normalised) + "\r\n"
    path.write_bytes(text.encode("utf-8-sig"))


def _wait_for_helper_marker(
    log_path: Path, offset: int, timeout: float = 6.0
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with log_path.open("rb") as handle:
                handle.seek(max(0, offset))
                chunk = handle.read().decode("utf-8", errors="replace")
            if "helper start" in chunk:
                return True
        except OSError:
            pass
        time.sleep(0.2)
    return False


def installer_progress_supported(installer: Path | str) -> bool:
    """True when this setup file is a 0.9.11+ build with the attended handoff.

    Those builds also keep their late launcher refusal on exit 5, so the helper
    may treat exit 4 as pre-write for them. Gated on the installer's own
    versioned filename, never on caller input: an older installer ignores the
    switch, so it must keep receiving ``/S``.
    """

    name_version = _installer_name_version(Path(installer).name)
    if name_version is None:
        return False
    try:
        return parse_version(name_version) >= (0, 9, 11)
    except UpdateError:  # pragma: no cover - name validation already parsed it
        return False


def _helper_script(
    installer_path: Path,
    exe: Path,
    log_path: Path,
    *,
    relaunch: bool,
    wait_pid: int | None,
    status_path: Path | None = None,
    status_key: str = "",
    keep_installer: bool = False,
    attempt: int = 0,
    expected_sha256: str = "",
    progress: bool = False,
    split_launcher_exit: bool = False,
    interlock: dict[str, str] | None = None,
) -> list[str]:
    installer_dir = installer_path.parent
    if exe.name.lower() == "clipper.exe":
        install_dir = exe.parent
    else:
        install_dir = (
            Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
            / "Programs"
            / "Clipper"
        )
    interlock_values = interlock or {}
    interlock_enabled = bool(interlock_values)
    status_function: list[str] = []
    if status_path is not None:
        status_function = [
            f"$status = {_ps_quote(str(status_path))}",
            "function Write-UpdateStatus([string]$outcome, [string]$detail) {",
            "  $record = [pscustomobject]@{",
            "    schema = 1",
            "    key = " + _ps_quote(status_key),
            "    outcome = $outcome",
            "    detail = $detail",
            "    attempt = " + str(int(attempt)),
            "    written = (Get-Date).ToUniversalTime().ToString('o')",
            "  }",
            "  try {",
            "    $null = New-Item -ItemType Directory -Force -Path "
            "(Split-Path -Parent $status) -ErrorAction Stop",
            "    # UTF-8 without BOM keeps the file readable by any parser.",
            "    [System.IO.File]::WriteAllText($status, "
            "($record | ConvertTo-Json -Compress), "
            "(New-Object System.Text.UTF8Encoding($false)))",
            "  } catch { Write-UpdateLog \"could not record outcome: $_\" }",
            "}",
        ]
    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$log = {_ps_quote(str(log_path))}",
        "function Write-UpdateLog([string]$message) { "
        "Add-Content -LiteralPath $log -Value \"$(Get-Date -Format o) $message\" }",
        *status_function,
        f"$installerDir = {_ps_quote(str(installer_dir))}",
        "$helperDir = Split-Path -Parent $MyInvocation.MyCommand.Path",
        "function Remove-InstallerDir {",
        "  # A cached download is kept so a failed install can be retried without "
        "downloading again; only unique temp directories are removed.",
        "  if ($keepInstaller) { return }",
        "  if ($installerDir -like \"$env:TEMP\\clipper-update-*\") { "
        "Remove-Item -LiteralPath $installerDir -Recurse -Force -ErrorAction SilentlyContinue }",
        "}",
        "function Remove-HelperDir {",
        "  Remove-Item -LiteralPath $helperDir -Recurse -Force -ErrorAction SilentlyContinue",
        "}",
        "function Remove-TempDirs { Remove-InstallerDir; Remove-HelperDir }",
        # A failed handoff must not leave the user with no window and no app. The
        # helper relaunches the still-installed app whenever the failure left one
        # in place, so its update bar can explain the result; the exception is a
        # copy that Setup could not close, which is already running.
        f"$exe = {_ps_quote(str(exe))}",
        f"$relaunchWanted = ${'true' if relaunch else 'false'}",
        f"$launcherExitSplit = ${'true' if split_launcher_exit else 'false'}",
        "function Test-ClipperRunning { (Get-ClipperProcess).Count -gt 0 }",
        "function Start-ClipperIfWanted {",
        "  if (-not $relaunchWanted) { return }",
        "  # Never start over a copy that is still running.",
        "  if (Test-ClipperRunning) { return }",
        "  if (Test-Path -LiteralPath $exe) { Start-Process -FilePath $exe }",
        "}",
        "function Complete-Run([int]$code, [bool]$relaunchApp) {",
        "  Release-UpdateInterlock",
        "  Remove-TempDirs",
        "  if ($relaunchApp) { Start-ClipperIfWanted }",
        "  exit $code",
        "}",
        "function Fail-Update([string]$outcome, [string]$detail, [int]$code, "
        "[bool]$relaunchApp = $true) {",
        "  Write-UpdateLog $detail",
        "  if (Get-Command Write-UpdateStatus -ErrorAction SilentlyContinue) "
        "{ Write-UpdateStatus $outcome $detail }",
        "  Complete-Run $code $relaunchApp",
        "}",
        f"$keepInstaller = ${'true' if keep_installer else 'false'}",
        f"$expectedSha256 = {_ps_quote(str(expected_sha256 or '').lower())}",
        "function Test-InstallerDigest {",
        "  if (-not $expectedSha256) { return $true }",
        "  $stream = [System.IO.File]::OpenRead($installer)",
        "  try {",
        "    $sha = [System.Security.Cryptography.SHA256]::Create()",
        "    try { $actual = ([System.BitConverter]::ToString("
        "$sha.ComputeHash($stream))).Replace('-', '').ToLowerInvariant() }",
        "    finally { $sha.Dispose() }",
        "  } finally { $stream.Dispose() }",
        "  return $actual -eq $expectedSha256",
        "}",
        f"$installDir = {_ps_quote(str(install_dir).rstrip(chr(92)))}",
        # Automatic full-installer interlock. It uses the same byte lock as
        # update_activate.transaction_lock (msvcrt.locking on transaction.lock):
        # FileStream.Lock(0, 1) is a Windows byte-range lock and conflicts with
        # that msvcrt lock, so an activation cannot start while identity is being
        # checked. The helper releases the lock before spawning a compliant Setup;
        # Setup re-takes it and asserts the durable claim.
        f"$interlockWanted = ${'true' if interlock_enabled else 'false'}",
        f"$setupInterlockProtocol = {_ps_quote(str(interlock_values.get('setup_interlock_protocol') or ''))}",
        f"$lockPath = {_ps_quote(str(interlock_values.get('lock_path') or ''))}",
        f"$journalPath = {_ps_quote(str(interlock_values.get('journal_path') or ''))}",
        f"$journalSha256 = {_ps_quote(str(interlock_values.get('journal_sha256') or '').lower())}",
        (
            "$envelopePath = "
            + _ps_quote(str(interlock_values.get("envelope_path") or ""))
        ),
        (
            "$expectedEnvelopeSha256 = "
            + _ps_quote(
                str(interlock_values.get("envelope_sha256") or "").lower()
            )
        ),
        (
            "$expectedTargetManifestSha256 = "
            + _ps_quote(
                str(interlock_values.get("target_manifest_sha256") or "").lower()
            )
        ),
        (
            "$expectedBaseVersion = "
            + _ps_quote(str(interlock_values.get("base_version") or ""))
        ),
        (
            "$expectedTargetVersion = "
            + _ps_quote(str(interlock_values.get("target_version") or ""))
        ),
        (
            "$markerRoot = "
            + _ps_quote(str(interlock_values.get("transaction_root") or ""))
        ),
        (
            "$markerPath = "
            + _ps_quote(str(interlock_values.get("marker_path") or ""))
        ),
        (
            "$claimPath = "
            + _ps_quote(str(interlock_values.get("claim_path") or ""))
        ),
        "$OwnClaimId = ''",
        "$interlockStream = $null",
        "function Release-UpdateInterlock {",
        "  if ($null -ne $script:interlockStream) {",
        "    try { $script:interlockStream.Unlock(0, 1) } catch { }",
        "    try { $script:interlockStream.Dispose() } catch { }",
        "    $script:interlockStream = $null",
        "  }",
        "}",
        "function Acquire-UpdateInterlock {",
        "  try {",
        "    $parent = Split-Path -Parent $lockPath",
        "    if ($parent) { $null = New-Item -ItemType Directory -Force "
        "-Path $parent -ErrorAction Stop }",
        "    $script:interlockStream = [System.IO.File]::Open("
        "$lockPath, [System.IO.FileMode]::OpenOrCreate, "
        "[System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::ReadWrite)",
        "    if ($script:interlockStream.Length -lt 1) {",
        "      $script:interlockStream.WriteByte(0)",
        "      $script:interlockStream.Flush()",
        "    }",
        "    $script:interlockStream.Lock(0, 1)",
        "    return $true",
        "  } catch {",
        "    Write-UpdateLog \"interlock unavailable: $_\"",
        "    Release-UpdateInterlock",
        "    return $false",
        "  }",
        "}",
        "function Test-RecordInsideRoot([string]$candidate) {",
        "  try {",
        "    if (-not $candidate) { return $false }",
        "    $full = [System.IO.Path]::GetFullPath($candidate)",
        "    $rootPrefix = $markerRoot.TrimEnd([char]92) + [char]92",
        "    return $full.StartsWith($rootPrefix, "
        "[System.StringComparison]::OrdinalIgnoreCase)",
        "  } catch { return $false }",
        "}",
        "function Test-TerminalJournal {",
        "  # A failed compact activation leaves its journal behind in the terminal",
        "  # rolled_back state. That is the one case where this fallback may proceed:",
        "  # the app proved the signed base is live, and this exact journal (digest,",
        "  # versions, target manifest and install root) is the terminal record of",
        "  # the same operation. Prepared/swapped/verified/foreign journals refuse.",
        "  if (-not (Test-Path -LiteralPath $journalPath)) {",
        "    if ($journalSha256) {",
        "      Write-UpdateLog 'expected terminal journal is missing; refusing automatic Setup'",
        "      return $false",
        "    }",
        "    return $true",
        "  }",
        "  if (-not $journalSha256) {",
        "    Write-UpdateLog 'unexpected activation journal present; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  try {",
        "    $info = Get-Item -LiteralPath $journalPath -Force -ErrorAction Stop",
        "    if (($info.Attributes -band [System.IO.FileAttributes]::Directory) -ne 0 "
        "-or ($info.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {",
        "      Write-UpdateLog 'activation journal is a directory or link; refusing automatic Setup'",
        "      return $false",
        "    }",
        "    $bytes = [System.IO.File]::ReadAllBytes($journalPath)",
        "    $sha = [System.Security.Cryptography.SHA256]::Create()",
        "    try { $actual = ([System.BitConverter]::ToString("
        "$sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant() } "
        "finally { $sha.Dispose() }",
        "    $record = ([System.Text.Encoding]::UTF8.GetString($bytes)) "
        "| ConvertFrom-Json -ErrorAction Stop",
        "  } catch {",
        "    Write-UpdateLog \"activation journal unreadable: $_\"",
        "    return $false",
        "  }",
        "  if ($actual -ne $journalSha256) {",
        "    Write-UpdateLog 'activation journal changed after proof; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if ($record.schema -ne 1 -or $record.state -cne 'rolled_back') {",
        "    Write-UpdateLog 'activation journal is not terminal rolled_back; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if ($record.version -ne $expectedTargetVersion -or "
        "$record.base_version -ne $expectedBaseVersion) {",
        "    Write-UpdateLog 'activation journal versions differ; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if ($record.target_manifest_sha256 -ne $expectedTargetManifestSha256) {",
        "    Write-UpdateLog 'activation journal target differs; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  $journalInstall = ([string]$record.install_dir).TrimEnd([char]92)",
        "  if ($journalInstall -ne $installDir) {",
        "    Write-UpdateLog 'activation journal install root differs; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if (-not (Test-RecordInsideRoot ([string]$record.staging_dir)) -or "
        "-not (Test-RecordInsideRoot ([string]$record.backup_dir))) {",
        "    Write-UpdateLog 'activation journal paths are outside the state root; "
        "refusing automatic Setup'",
        "    return $false",
        "  }",
        "  Write-UpdateLog ('terminal rolled_back activation journal verified: ' + $actual)",
        "  return $true",
        "}",
        "function Archive-TerminalJournal {",
        "  # Move only the exact journal bytes the app proved, and never delete a",
        "  # backup/failed tree. A free claim-id name keeps older evidence intact.",
        "  if (-not (Test-Path -LiteralPath $journalPath)) { return $true }",
        "  if (-not $journalSha256) {",
        "    Write-UpdateLog 'unexpected journal appeared before archive; refusing'",
        "    return $false",
        "  }",
        "  try {",
        "    $quarantine = Join-Path $markerRoot 'quarantine'",
        "    if (-not (Test-Path -LiteralPath $quarantine)) {",
        "      $null = New-Item -ItemType Directory -Path $quarantine "
        "-ErrorAction Stop",
        "    }",
        "    $qinfo = Get-Item -LiteralPath $quarantine -Force -ErrorAction Stop",
        "    if (($qinfo.Attributes -band "
        "[System.IO.FileAttributes]::ReparsePoint) -ne 0) {",
        "      Write-UpdateLog 'quarantine is a reparse point; refusing to archive'",
        "      return $false",
        "    }",
        "    $archive = Join-Path $quarantine ('activation.' + $OwnClaimId + "
        "'.' + $journalSha256.Substring(0, 12) + '.json')",
        "    [System.IO.File]::Move($journalPath, $archive)",
        "    Write-UpdateLog ('terminal activation journal archived: ' + $archive)",
        "    return $true",
        "  } catch {",
        "    Write-UpdateLog \"terminal activation journal could not be archived: $_\"",
        "    return $false",
        "  }",
        "}",
        "function Test-InterlockIdentity {",
        "  if (Test-Path -LiteralPath $markerPath) {",
        "    Write-UpdateLog 'setup marker already present; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if (Test-Path -LiteralPath $claimPath) {",
        "    Write-UpdateLog 'setup claim already present; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if (-not (Test-TerminalJournal)) { return $false }",
        "  $info = Join-Path $installDir 'BUILD_INFO.txt'",
        "  try { $first = ([System.IO.File]::ReadAllLines($info))[0] } catch {",
        "    Write-UpdateLog 'BUILD_INFO unreadable; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if ($first -ne ('Clipper ' + $expectedBaseVersion)) {",
        "    Write-UpdateLog 'installed version changed; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if (-not (Test-Path -LiteralPath $envelopePath)) {",
        "    Write-UpdateLog 'signed envelope missing; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  try { $hash = Get-FileHash -LiteralPath $envelopePath "
        "-Algorithm SHA256 } catch {",
        "    Write-UpdateLog 'signed envelope unreadable; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  if ($hash.Hash.ToLowerInvariant() -ne $expectedEnvelopeSha256) {",
        "    Write-UpdateLog 'signed envelope changed; refusing automatic Setup'",
        "    return $false",
        "  }",
        "  return $true",
        "}",
        # Durable, non-expiring evidence that an automatic Setup may have been
        # writing. The marker is JSON; the claim is the exact 8-line UTF-16LE
        # record (no BOM) packaging/clipper.nsi asserts. Both are written under
        # the transaction lock before Start-Process and removed only by the exact
        # Setup process after a verified complete install (or by this helper for
        # its own pre-write exits, under the same lock).
        "function Write-SetupMarker {",
        "  try {",
        "    $record = [pscustomobject]@{",
        "      schema = 1",
        "      kind = 'clipper-automatic-setup-interlock'",
        "      phase = 'starting'",
        "      claim_id = $OwnClaimId",
        "      setup_interlock_protocol = 1",
        "      installer = $installer",
        "      installer_sha256 = $expectedSha256",
        "      target_version = $expectedTargetVersion",
        "      base_version = $expectedBaseVersion",
        "      target_manifest_sha256 = $expectedTargetManifestSha256",
        "      envelope_sha256 = $expectedEnvelopeSha256",
        "      journal_sha256 = $journalSha256",
        "      install_root = $installDir",
        "      transaction_root = $markerRoot",
        "      started_at = (Get-Date).ToUniversalTime().ToString('o')",
        "      setup_pid = 0",
        "    }",
        "    $encoding = New-Object System.Text.UTF8Encoding($false)",
        "    $bytes = $encoding.GetBytes(($record | ConvertTo-Json -Compress))",
        "    $stream = [System.IO.File]::Open($markerPath, "
        "[System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, "
        "[System.IO.FileShare]::Read)",
        "    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } "
        "finally { $stream.Dispose() }",
        "    return $true",
        "  } catch {",
        "    Write-UpdateLog \"setup marker could not be written: $_\"",
        "    return $false",
        "  }",
        "}",
        "function Write-SetupClaim {",
        "  try {",
        "    # Exact contract from packaging/clipper.nsi: scheme, 32-char id, base,",
        "    # target, installer digest, envelope digest, install root, state root.",
        "    # UTF-16LE without a BOM is the primary encoding (ordinary Unicode paths",
        "    # work); Setup still accepts legacy ASCII claims.",
        "    $lines = @(",
        "      'clipper-setup-claim/1',",
        "      $OwnClaimId,",
        "      $expectedBaseVersion,",
        "      $expectedTargetVersion,",
        "      $expectedSha256,",
        "      $expectedEnvelopeSha256,",
        "      $installDir,",
        "      $markerRoot",
        "    )",
        "    $text = ($lines -join \"`r`n\") + \"`r`n\"",
        "    $encoding = New-Object -TypeName System.Text.UnicodeEncoding "
        "-ArgumentList $false, $false",
        "    $bytes = $encoding.GetBytes($text)",
        "    $stream = [System.IO.File]::Open($claimPath, "
        "[System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, "
        "[System.IO.FileShare]::Read)",
        "    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } "
        "finally { $stream.Dispose() }",
        "    return $true",
        "  } catch {",
        "    Write-UpdateLog \"setup claim could not be written: $_\"",
        "    return $false",
        "  }",
        "}",
        "function Set-SetupMarkerPid([int]$setupPid) {",
        "  try {",
        "    $record = [System.IO.File]::ReadAllText($markerPath) | ConvertFrom-Json",
        "    $record.setup_pid = $setupPid",
        "    $record.phase = 'running'",
        "    [System.IO.File]::WriteAllText($markerPath, "
        "($record | ConvertTo-Json -Compress), "
        "(New-Object System.Text.UTF8Encoding($false)))",
        "  } catch { Write-UpdateLog \"setup marker pid update failed: $_\" }",
        "}",
        "function Test-OwnSetupRecords {",
        "  try {",
        "    if (-not (Test-Path -LiteralPath $claimPath) -or "
        "-not (Test-Path -LiteralPath $markerPath)) { return $false }",
        "    $claimLines = [System.IO.File]::ReadAllText($claimPath, "
        "[System.Text.Encoding]::Unicode) -split \"`r?`n\"",
        "    if ($claimLines.Count -lt 2) { return $false }",
        "    if ($claimLines[0] -cne 'clipper-setup-claim/1') { return $false }",
        "    if ($claimLines[1] -cne $OwnClaimId) { return $false }",
        "    $marker = [System.IO.File]::ReadAllText($markerPath) "
        "| ConvertFrom-Json -ErrorAction Stop",
        "    if ($marker.kind -cne 'clipper-automatic-setup-interlock') { return $false }",
        "    if ($marker.claim_id -cne $OwnClaimId) { return $false }",
        "    return $true",
        "  } catch {",
        "    Write-UpdateLog \"could not verify own Setup records: $_\"",
        "    return $false",
        "  }",
        "}",
        "function Clear-OwnSetupRecords {",
        "  if (-not $OwnClaimId) { return $false }",
        "  if (-not (Test-OwnSetupRecords)) {",
        "    Write-UpdateLog 'Setup records do not belong to this attempt; leaving them'",
        "    return $false",
        "  }",
        "  try { [System.IO.File]::Delete($claimPath) } catch {",
        "    Write-UpdateLog \"setup claim could not be cleared: $_\"",
        "    return $false",
        "  }",
        "  try { [System.IO.File]::Delete($markerPath) } catch {",
        "    Write-UpdateLog \"setup marker could not be cleared: $_\"",
        "    return $false",
        "  }",
        "  return $true",
        "}",
        "function Test-SetupRecordsAbsent {",
        "  return ((-not (Test-Path -LiteralPath $markerPath)) -and "
        "(-not (Test-Path -LiteralPath $claimPath)))",
        "}",
        # Only touch Clipper processes running from this install folder; an
        # unrelated program that happens to be called Clipper.exe is left alone.
        "function Get-ClipperProcess { @(Get-CimInstance Win32_Process "
        "-Filter \"Name='Clipper.exe'\" -ErrorAction SilentlyContinue | "
        "Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($installDir + '\\', "
        "[System.StringComparison]::OrdinalIgnoreCase) } | "
        "ForEach-Object { Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }) }",
        "Write-UpdateLog 'helper start'",
        f"$targetPid = {int(wait_pid or 0)}",
        "$deadline = (Get-Date).AddSeconds(90)",
        "while ($targetPid -gt 0 -and (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) "
        "-and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 250 }",
        "$deadline = (Get-Date).AddSeconds(90)",
        "while ((Get-ClipperProcess).Count -gt 0 "
        "-and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 250 }",
        "$running = Get-ClipperProcess",
        "if ($running.Count -gt 0) {",
        "  $running | ForEach-Object { $_.CloseMainWindow() | Out-Null }",
        "  Start-Sleep -Seconds 3",
        "}",
        "$running = Get-ClipperProcess",
        "if ($running.Count -gt 0) {",
        "  $running | Stop-Process -Force -ErrorAction SilentlyContinue",
        "  Start-Sleep -Seconds 2",
        "}",
        "if ((Get-ClipperProcess).Count -gt 0) {",
        "  Fail-Update 'aborted' 'Clipper did not exit; aborting before install' 92 $false",
        "}",
        f"$installer = {_ps_quote(str(installer_path))}",
        # The app has exited and the wait interval has passed, so re-prove the
        # bytes match the digest the app verified before starting the installer.
        "if (-not (Test-InstallerDigest)) {",
        "  Fail-Update 'integrity-failed' "
        "'installer changed after verification; refusing to run it' 94",
        "}",
        # The automatic path takes the transaction lock only for the identity
        # check and the durable handshake. It then releases it before starting a
        # compliant Setup: Setup re-takes the same byte lock and asserts the
        # claim, so holding it here would deadlock the install.
        "if ($interlockWanted) {",
        "  if ($setupInterlockProtocol -ne '1') {",
        "    Fail-Update 'interlock-failed' 'the automatic Setup protocol is not 1; "
        "refusing to run Setup' 95 $false",
        "  }",
        "  if ($markerRoot -match '[\\x00-\\x1F]' -or "
        "$installDir -match '[\\x00-\\x1F]' -or "
        "$lockPath -match '[\\x00-\\x1F]' -or "
        "$journalPath -match '[\\x00-\\x1F]' -or "
        "$markerPath -match '[\\x00-\\x1F]' -or "
        "$claimPath -match '[\\x00-\\x1F]') {",
        "    Fail-Update 'interlock-failed' 'an automatic Setup path contains a "
        "control character; refusing to write a mismatched claim' 95 $false",
        "  }",
        "  $OwnClaimId = [guid]::NewGuid().ToString('N')",
        "  if (-not (Acquire-UpdateInterlock)) {",
        "    $OwnClaimId = ''",
        "    Fail-Update 'interlocked' 'another update transaction is active; "
        "refusing to run Setup' 95",
        "  }",
        "  if (-not (Test-InterlockIdentity)) {",
        "    $OwnClaimId = ''",
        "    Fail-Update 'interlock-failed' 'the install or signed update changed; "
        "refusing to run Setup' 95",
        "  }",
        "  if (-not (Archive-TerminalJournal)) {",
        "    $OwnClaimId = ''",
        "    Fail-Update 'interlock-failed' 'the terminal activation journal could "
        "not be archived; refusing to run Setup' 95",
        "  }",
        "  if (-not (Write-SetupMarker)) {",
        "    $OwnClaimId = ''",
        "    Fail-Update 'marker-failed' 'the automatic Setup marker could not be "
        "written; refusing to run Setup' 95 $false",
        "  }",
        "  if (-not (Write-SetupClaim)) {",
        # No Setup process has started, but the marker is already durable and the
        # claim write may be partial. Do not clear either record: uncertainty is
        # resolved by a manual Setup/support, never by guessing under pressure.
        "    $OwnClaimId = ''",
        "    Fail-Update 'marker-failed' 'the automatic Setup claim could not be "
        "written; refusing to run Setup' 95 $false",
        "  }",
        "  Write-UpdateLog ('automatic Setup claim ready: ' + $OwnClaimId)",
        "  # Release before spawning Setup. The durable marker and claim now block",
        "  # every compact/launch owner until Setup proves a complete install.",
        "  Release-UpdateInterlock",
        "}",
        "Write-UpdateLog 'running installer'",
        # Attended handoffs run Setup with its own progress window
        # (/CLIPPERPROGRESS); silent /S stays the default for CLI, scripted and
        # automatic callers.
        f"$installerArgs = {_ps_quote('/CLIPPERPROGRESS' if progress else '/S')}",
        "if ($interlockWanted) { $installerArgs = $installerArgs + ' /CLIPPERCLAIM=' + $OwnClaimId }",
        "try {",
        "  $proc = Start-Process -FilePath $installer -ArgumentList $installerArgs "
        "-PassThru -ErrorAction Stop",
        "} catch {",
        # The automatic marker already exists. A failed Start-Process is not
        # proof that no Setup process began, so keep the marker and do not
        # relaunch over it; support reconciliation decides. Manual keeps its
        # previous safe relaunch.
        "  Fail-Update 'launch-failed' \"installer launch failed: $_\" 90 "
        + ("$false" if interlock_enabled else "$true"),
        "}",
        "if ($null -eq $proc) {",
        "  Fail-Update 'launch-failed' 'installer did not return a process handle' 90 "
        + ("$false" if interlock_enabled else "$true"),
        "}",
        "if ($interlockWanted) { Set-SetupMarkerPid $proc.Id }",
        "$installerTimeoutMs = 900000",
        "$exited = $false",
        "try { $exited = $proc.WaitForExit($installerTimeoutMs) } catch {",
        "  Write-UpdateLog \"installer wait failed: $_\"",
        "  Fail-Update 'installer-uncertain' 'Setup outcome could not be confirmed; "
        "not running it again automatically' 96 $false",
        "}",
        "if (-not $exited) {",
        "  Write-UpdateLog 'installer timed out; terminating it'",
        "  & \"$env:SystemRoot\\System32\\taskkill.exe\" /F /PID $proc.Id /T | Out-Null",
        "  $stopped = $false",
        "  try { $stopped = $proc.WaitForExit(10000) } catch { $stopped = $false }",
        "  if ($stopped) {",
        "    # A timeout is not a proven pre-write stop. Keep the marker and claim",
        "    # and never relaunch into a paused app; support reconciles it.",
        "    Fail-Update 'timeout' 'installer timed out; terminating it' 93 $false",
        "  }",
        "  Fail-Update 'installer-uncertain' 'Setup did not exit after the timeout; "
        "not running it again automatically' 96 $false",
        "}",
        "try { $proc.Refresh(); $exitCode = $proc.ExitCode } catch {",
        "  Fail-Update 'installer-uncertain' 'Setup exited but its result could not "
        "be read; not running it again automatically' 96 $false",
        "}",
        "if ($exitCode -ne 0) {",
        # Clear only a proven pre-write refusal: close/target/launcher-prewrite,
        # and the new lock/claim refusals (6/7). A late launcher refusal (5), a
        # residue failure (8), cancel, timeout and unknown exits keep the durable
        # records and never relaunch into a paused app.
        "  $preWrite = $false",
        "  if ($exitCode -eq 2) { $preWrite = $true }",
        "  if ($exitCode -eq 3) { $preWrite = $true }",
        "  if ($exitCode -eq 4 -and $launcherExitSplit) { $preWrite = $true }",
        "  if ($exitCode -eq 6 -or $exitCode -eq 7) { $preWrite = $true }",
        "  if ($interlockWanted -and $preWrite) {",
        "    if (-not (Acquire-UpdateInterlock)) {",
        "      Fail-Update 'installer-uncertain' 'Setup stopped before writing, but "
        "the update lock could not be reacquired to clear its records; Clipper "
        "stays paused' 96 $false",
        "    }",
        "    if (-not (Clear-OwnSetupRecords)) {",
        "      Release-UpdateInterlock",
        "      Fail-Update 'installer-uncertain' 'Setup stopped before writing, but "
        "its update records could not be cleared safely; Clipper stays paused' "
        "96 $false",
        "    }",
        "    Release-UpdateInterlock",
        "  }",
        "  if ($exitCode -eq 8) {",
        "    Fail-Update 'installer-failed' ('installer failed: ' + $exitCode) "
        "91 $false",
        "  }",
        "  Fail-Update 'installer-failed' ('installer failed: ' + $exitCode) "
        "91 $preWrite",
        "}",
        "if ($interlockWanted) {",
        "  # Setup removes the claim and marker itself only after a verified",
        "  # complete install. If either survives, do not manufacture success.",
        "  if (-not (Test-SetupRecordsAbsent)) {",
        "    Fail-Update 'installer-uncertain' 'Setup finished but its update record "
        "remains; Clipper stays paused' 96 $false",
        "  }",
        "}",
        "Write-UpdateLog 'installer finished'",
        "if (Get-Command Write-UpdateStatus -ErrorAction SilentlyContinue) "
        "{ Write-UpdateStatus 'installed' '' }",
        # Release before touching temp files or relaunching the app: the new
        # app (or a launcher) may take the same transaction lock immediately.
        "Release-UpdateInterlock",
        "if ($keepInstaller) { Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue } "
        "else { Remove-InstallerDir }",
        "Remove-HelperDir",
        "Start-ClipperIfWanted",
        "exit 0",
    ]
    return lines


def _trusted_installer_location(
    installer: Path | str, release: ReleaseInfo | None = None
) -> Path:
    """Resolve an installer path and prove it lives in Clipper's own cache.

    Rejects symlinks, ``..`` traversal and arbitrary files. With *release*, the
    path must be exactly the release's cached installer (or a legacy unique
    ``clipper-update-*`` download directory).
    """

    path = Path(installer)
    if _is_reparse_point(path):
        raise UpdateError("The installer path must not be a symbolic link.")
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise UpdateError("The installer path could not be resolved.") from exc
    if not resolved.is_file():
        raise UpdateError(f"Installer not found: {resolved}")
    name_version = _installer_name_version(resolved.name)
    if name_version is None:
        raise UpdateError("Installer filename is not a ClipperSetup executable.")
    temp_root = Path(tempfile.gettempdir())
    legacy_temp = (
        resolved.parent.name.startswith("clipper-update-")
        and _path_within(resolved.parent, temp_root)
    )
    if release is not None:
        expected = _expected_cache_path(release)
        try:
            if resolved == expected.resolve():
                return expected
        except OSError:
            pass
        if legacy_temp and resolved.name.lower() == expected.name.lower():
            return resolved
        raise UpdateError("Installer path does not match the pending update.")
    cache_root = _cache_root()
    if _path_within(resolved, cache_root):
        _reject_owned_reparse(cache_root)
        try:
            _reject_reparse_between(path.absolute(), cache_root)
            relative = resolved.relative_to(cache_root.resolve())
        except (OSError, ValueError, UpdateError) as exc:
            raise UpdateError("Installer path is outside the update cache.") from exc
        if (
            len(relative.parts) != 2
            or parse_version(relative.parts[0]) != parse_version(name_version)
        ):
            raise UpdateError("Installer path is not the expected cache layout.")
        return resolved
    if legacy_temp:
        return resolved
    raise UpdateError("Installer path is outside the update temp/cache directory.")


def _record_launch_failure(
    release: ReleaseInfo | None, outcome: str, message: str
) -> None:
    if release is not None:
        _record_auto_outcome(release, outcome, message)


_INTERLOCK_KEYS = (
    "transaction_root",
    "install_root",
    "lock_path",
    "journal_path",
    "envelope_path",
    "envelope_sha256",
    "base_version",
    "target_version",
    "installer_sha256",
    "marker_path",
    "claim_path",
    "target_manifest_sha256",
    "setup_interlock_protocol",
    "journal_sha256",
)

_INTERLOCK_REQUIRED_KEYS = tuple(
    key for key in _INTERLOCK_KEYS if key != "journal_sha256"
)

_INTERLOCK_FIXED_PATHS = {
    "lock_path": "transaction.lock",
    "journal_path": "activation.json",
    "marker_path": "setup-interlock.json",
    "claim_path": "setup-claim.txt",
}


def _claim_safe_text(value: str) -> bool:
    """True for text that survives one line of the UTF-16LE claim contract.

    Unicode paths are supported (the claim is UTF-16LE without a BOM). The only
    rejected values are empty text, NUL, CR or LF: any of those would change the
    line structure and make Setup assert a different path.
    """

    return bool(value) and not any(char in value for char in ("\x00", "\r", "\n"))


def _validated_interlock(
    interlock: dict | None, exe: Path
) -> dict[str, str] | None:
    """Validate the automatic-full-installer interlock facts, or refuse.

    Only the automatic fallback supplies this; a manual call passes ``None`` and
    keeps the exact previous helper. Every field becomes a PowerShell literal, so
    incomplete, outside-the-state-root, non-local-drive or mismatched values fail
    closed here. Ordinary Unicode paths are supported because the helper writes
    the claim as UTF-16LE without a BOM; control line breaks are still refused.

    ``setup_interlock_protocol`` must be exactly ``"1"``: that value comes from
    the Ed25519-authenticated compact envelope and is the only proof the target
    Setup understands ``/CLIPPERCLAIM``. A missing or other protocol is refused,
    which leaves the manual full-installer flow untouched. ``journal_sha256`` is
    empty for "no journal" and otherwise pins the exact terminal ``rolled_back``
    journal the helper may archive.
    """

    if interlock is None:
        return None
    if not isinstance(interlock, dict):
        raise UpdateError("The automatic install interlock is malformed.")
    values = {key: str(interlock.get(key) or "").strip() for key in _INTERLOCK_KEYS}
    if not all(values[key] for key in _INTERLOCK_REQUIRED_KEYS):
        raise UpdateError("The automatic install interlock is incomplete.")
    if values["setup_interlock_protocol"] != "1":
        raise UpdateError(
            "The automatic install interlock protocol is missing or unsupported."
        )
    for key in ("envelope_sha256", "installer_sha256", "target_manifest_sha256"):
        values[key] = values[key].lower()
        if not re.fullmatch(r"[0-9a-f]{64}", values[key]):
            raise UpdateError("The automatic install interlock digest is malformed.")
    if values["journal_sha256"]:
        values["journal_sha256"] = values["journal_sha256"].lower()
        if not re.fullmatch(r"[0-9a-f]{64}", values["journal_sha256"]):
            raise UpdateError(
                "The automatic install interlock journal fingerprint is malformed."
            )
    for key in ("base_version", "target_version"):
        if not re.fullmatch(r"\d+(?:\.\d+){1,3}", values[key]):
            raise UpdateError("The automatic install interlock version is malformed.")
    for key in (
        "transaction_root",
        "install_root",
        "lock_path",
        "journal_path",
        "envelope_path",
        "marker_path",
        "claim_path",
    ):
        if not _claim_safe_text(values[key]):
            # A NUL/CR/LF would change the claim's line structure. Refuse here
            # rather than write a silently different path.
            raise UpdateError(
                "The automatic install interlock path is not safe for the "
                "Setup claim; the automatic Setup hand-off is unavailable."
            )
    try:
        transaction = Path(values["transaction_root"]).resolve()
        install_root = Path(values["install_root"]).resolve()
        if not transaction.is_dir():
            raise UpdateError(
                "The automatic install interlock state root does not exist."
            )
        for key in ("lock_path", "journal_path", "envelope_path", "marker_path", "claim_path"):
            if not _path_within(Path(values[key]), transaction):
                raise UpdateError(
                    "The automatic install interlock path is outside the "
                    "update state root."
                )
        for key, name in _INTERLOCK_FIXED_PATHS.items():
            if Path(values[key]).resolve() != (transaction / name).resolve():
                raise UpdateError(
                    "The automatic install interlock record path does not match "
                    "the Setup contract."
                )
        if install_root != exe.parent.resolve():
            raise UpdateError(
                "The automatic install interlock does not belong to this install."
            )
        if os.name == "nt":
            for key in ("transaction_root", "install_root"):
                drive = Path(values[key]).drive
                if len(drive) != 2 or drive[1] != ":":
                    raise UpdateError(
                        "The automatic install interlock requires a local drive "
                        "path, not a relative path or UNC share."
                    )
    except OSError as exc:
        raise UpdateError("The automatic install interlock paths are unusable.") from exc
    values["transaction_root"] = str(transaction)
    values["install_root"] = str(install_root)
    return values


def launch_installer(
    installer: Path | str,
    *,
    relaunch: bool = True,
    wait_pid: int | None = None,
    release: ReleaseInfo | None = None,
    automatic: bool = False,
    progress: bool = False,
    interlock: dict[str, str] | None = None,
) -> Path:
    """Install after this process exits, then optionally relaunch.

    Every call is a user-approved handoff: something asked to install, and this
    never fires on its own at launch. Existing callers keep the original
    behaviour: the path must be a Clipper download inside the update cache or a
    unique ``clipper-update-*`` temp directory, and no digest is involved. A
    release-bound call (``release=``) requires that *this process* already
    verified the file via :func:`verify_pending_update` or
    :func:`download_installer`; the bytes are re-hashed here, and again by the
    helper immediately before ``Start-Process``. There is deliberately no
    parameter to supply a digest. Each handoff is persisted as an attempt before
    the helper starts, and the helper's durable result disarms further automatic
    retries for the dormant ``automatic=True`` route.

    ``progress`` is for an attended handoff only: the helper runs Setup with its
    own progress window, so the user sees the install after Clipper closes, and
    a refusal is explained in a native dialog. It is ignored for ``automatic``
    installs and for installers older than 0.9.11, which stay silent exactly as
    before; CLI and scripted callers never pass it.

    ``interlock`` is supplied only by the automatic signed full fallback, and
    only when the authenticated compact envelope declares
    ``setup_interlock_protocol: 1``. The helper takes the same exclusive byte
    lock on the update transaction file that staging/activation use
    (``update_activate.transaction_lock``), revalidates the installed base
    version, authenticated envelope, installer bytes and (when present) the exact
    terminal ``rolled_back`` journal under that lock. It archives only that
    journal, writes the durable non-expiring marker plus the UTF-16LE Setup
    claim (no BOM), releases the lock, and starts Setup with
    ``/CLIPPERCLAIM=<32 hex>``. Setup re-takes the lock and asserts the claim; it
    removes the records only after a verified complete install. This helper
    clears them only for its own proven pre-write Setup exits
    (2/3/4-for-0.9.11+/6/7), under the same lock and only when the claim id and
    marker identify this attempt. Exit 5, exit 8, cancel,
    timeout, unknown exits and launch uncertainty keep the records and never
    relaunch into a paused app. If the lock is held or any fact changed, Setup is
    not started and a durable ``interlocked``/``interlock-failed`` result is
    written. Manual callers never pass ``interlock``, so their handoff is
    unchanged.

    A failed handoff reopens the app only when the install is known to have
    stopped before writing (helper-side verification/launch failures, Setup
    exit 2/3/6/7, or exit 4 from a 0.9.11+ build that reports its late launcher
    refusal on exit 5). Cancel, timeout, unknown and late errors may leave a
    partial payload, so the durable result stays for the next launch instead of
    restarting the app over it.

    Returns the helper script path (useful for diagnostics and tests).
    """

    if os.name != "nt":
        raise UpdateError("Silent install is only supported on Windows.")
    installer_path = _trusted_installer_location(installer, release)
    supports_attended = installer_progress_supported(installer_path)
    if progress and not automatic and not supports_attended:
        _update_log("installer has no progress mode; using a silent install")
    progress = bool(progress) and supports_attended and not automatic
    trusted_digest = ""
    if release is not None:
        remembered = _verified_digest(installer_path)
        if not remembered:
            raise UpdateError(
                "This installer has not been verified against the published "
                "release in this session; call verify_pending_update() or "
                "download_installer() first."
            )
        if _file_sha256(installer_path) != remembered:
            raise UpdateError(
                "The installer changed after verification; refusing to install it."
            )
        trusted_digest = remembered
        if automatic and pending_retry_count(release) >= MAX_AUTO_ATTEMPTS:
            raise UpdateError(
                "Automatic install was already attempted; choose Restart and "
                "install to try again."
            )
    elif automatic:
        raise UpdateError("An automatic install needs its release metadata.")
    if interlock is not None and trusted_digest.lower() != str(
        (interlock or {}).get("installer_sha256") or ""
    ).lower():
        raise UpdateError(
            "The verified installer does not match the signed update that was "
            "approved."
        )
    exe = installed_exe()
    interlock_values = _validated_interlock(interlock, exe)
    # A source/pip CLI has no app to relaunch; the installer adds a Start Menu
    # shortcut instead of opening python.exe with no arguments.
    if relaunch and not getattr(sys, "frozen", False):
        relaunch = False
    log_path = (
        Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
        / "Clipper"
        / "update.log"
    )
    try:
        log_offset = log_path.stat().st_size
    except OSError:
        log_offset = 0
    attempt = 0
    status_path = None
    status_key = ""
    if release is not None:
        attempt = _record_auto_attempt(release)
        if automatic and pending_retry_count(release) != attempt:
            _record_launch_failure(
                release, "launch-failed", "could not persist the install attempt"
            )
            raise UpdateError(
                "Could not record the update attempt; refusing to install in the "
                "background. Use the manual installer instead."
            )
        status_path = _update_status_path()
        status_key = _retry_release_key(release)
        _clear_helper_outcome()
    _update_log(
        f"install requested: {installer_path} relaunch={relaunch} "
        f"wait_pid={wait_pid} automatic={automatic} attempt={attempt} "
        f"progress={progress} launcher_exit_split={supports_attended} "
        f"interlock={bool(interlock_values)}"
    )

    lines = _helper_script(
        installer_path,
        exe,
        log_path,
        relaunch=relaunch,
        wait_pid=wait_pid,
        status_path=status_path,
        status_key=status_key,
        keep_installer=_path_within(installer_path, _cache_root()),
        attempt=attempt,
        expected_sha256=trusted_digest,
        progress=progress,
        split_launcher_exit=supports_attended,
        interlock=interlock_values,
    )

    try:
        helper_dir = Path(tempfile.mkdtemp(prefix="clipper-helper-"))
    except OSError as exc:
        _record_launch_failure(release, "launch-failed", str(exc))
        raise UpdateError(f"Could not create the installer helper: {exc}") from exc
    helper = helper_dir / "install.ps1"
    try:
        _write_helper_script(helper, lines)
    except OSError as exc:
        shutil.rmtree(helper_dir, ignore_errors=True)
        _record_launch_failure(release, "launch-failed", str(exc))
        raise UpdateError(f"Could not create the installer helper: {exc}") from exc

    powershell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    if not powershell.is_file():
        found = shutil.which("powershell.exe")
        if not found:
            shutil.rmtree(helper_dir, ignore_errors=True)
            _record_launch_failure(release, "launch-failed", "PowerShell not found")
            raise UpdateError("Could not find Windows PowerShell.")
        powershell = Path(found)
    command = [
        str(powershell),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(helper),
    ]
    # ShellExecute hands the helper to Explorer, outside this process's job
    # object. A plain Popen child can be killed when the app exits, and an
    # installer cannot replace a running Clipper.exe.
    try:
        _spawn_helper(command)
    except UpdateError as exc:
        shutil.rmtree(helper_dir, ignore_errors=True)
        _record_launch_failure(release, "launch-failed", str(exc))
        raise

    if _wait_for_helper_marker(log_path, log_offset):
        return helper
    shutil.rmtree(helper_dir, ignore_errors=True)
    _update_log("helper did not confirm startup")
    _record_launch_failure(release, "launch-failed", "helper did not confirm startup")
    raise UpdateError(
        "The installer helper did not start. Please retry the update."
    )


def _spawn_helper(command: list[str]) -> None:
    """Start the detached PowerShell helper (patched out in tests).

    The helper (and Setup, which inherits it) runs from the system temp root,
    never from the install root: a process whose working directory is the payload
    folder can keep Setup from replacing or moving that folder. The directory is
    deliberately not one the helper later deletes, so cleanup still succeeds.
    """

    try:
        workdir = str(Path(tempfile.gettempdir()).resolve())
    except (OSError, ValueError):
        workdir = None
    shell_started = False
    if os.name == "nt":
        try:
            import ctypes

            parameters = subprocess.list2cmdline(command[1:])
            result = ctypes.windll.shell32.ShellExecuteW(
                None,
                "open",
                command[0],
                parameters,
                workdir,
                0,  # SW_HIDE
            )
            _update_log(f"ShellExecute result={result} powershell={command[0]}")
            shell_started = result > 32
        except Exception as exc:
            _update_log(f"ShellExecute failed: {exc}")

    if shell_started:
        return
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    try:
        process = subprocess.Popen(
            command,
            creationflags=creationflags,
            close_fds=True,
            cwd=workdir,
        )
        _update_log(f"Popen helper pid={process.pid}")
    except OSError as exc:
        _update_log(f"Popen helper failed: {exc}")
        raise UpdateError(f"Could not start the installer helper: {exc}") from exc


def open_release_page(release: ReleaseInfo | None = None) -> None:
    url = release.page_url if release else RELEASES_PAGE
    try:
        _validate_https_url(url)
    except UpdateError:
        url = RELEASES_PAGE
    try:
        import webbrowser

        webbrowser.open(url)
    except (AttributeError, OSError):
        pass
