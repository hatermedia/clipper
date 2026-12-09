"""Tests for compact-update selection and verified staging.

Everything here is local and synthetic: manifests and payload archives are built
from disposable fixture trees, network access is stubbed with the same fakes the
existing updater tests use, and the Ed25519 keys are generated per-test and never
written to disk or reused.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from clipper import signing, update, update_manifest

# The secret half of the per-test Ed25519 key, used only by the metadata fake so
# the production signature verification path runs for real. Never persisted.
_ACTIVE_KEYPAIR: tuple[str, str] | None = None


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture()
def install(tmp_path: Path) -> Path:
    """A fake installed tree with a BUILD_INFO naming a base version."""

    root = tmp_path / "install"
    _write(root, "Clipper.exe", b"BASE-EXE" * 200)
    _write(root, "_internal/keep.dll", b"STABLE" * 300)
    _write(root, "_internal/change.pyd", b"OLD" * 100)
    _write(root, "_internal/drop.txt", b"REMOVE ME")
    _write(root, "BUILD_INFO.txt", b"Clipper 9.9.8\nCommit: abc\n")
    _write(root, "Uninstall.exe", b"NSIS-GENERATED")
    return root


@pytest.fixture()
def target(tmp_path: Path) -> Path:
    root = tmp_path / "target"
    _write(root, "Clipper.exe", b"BASE-EXE" * 200)
    _write(root, "_internal/keep.dll", b"STABLE" * 300)
    _write(root, "_internal/change.pyd", b"NEW" * 150)
    _write(root, "_internal/add.txt", b"ADDED")
    _write(root, "BUILD_INFO.txt", b"Clipper 9.9.9\nCommit: def\n")
    return root


def _manifest_for(root: Path, version: str, *, drop: set[str] | None = None) -> dict:
    """Manifest of *root*, optionally omitting installer-generated files."""

    manifest = update_manifest.build_manifest(root, version)
    if drop:
        manifest["files"] = [e for e in manifest["files"] if e["path"] not in drop]
        manifest["file_count"] = len(manifest["files"])
        manifest["total_bytes"] = sum(e["size"] for e in manifest["files"])
    return manifest


def _build_bundle(tmp_path: Path, install: Path, target: Path) -> dict:
    """Build base manifest, target manifest, envelope, and payload archive."""

    base_manifest = _manifest_for(
        install, "9.9.8", drop=update.INSTALLER_GENERATED_FILES
    )
    target_manifest = _manifest_for(target, "9.9.9")
    plan = update_manifest.diff_manifests(base_manifest, target_manifest)
    archive = tmp_path / "ClipperPayload-9.9.9.zip"
    packed = update_manifest.build_payload(target, plan, archive)
    envelope = update_manifest.payload_envelope(
        base_manifest,
        target_manifest,
        plan,
        base_version="9.9.8",
        target_version="9.9.9",
        archive_bytes=packed["archive_bytes"],
    )
    return {
        "base_manifest": base_manifest,
        "target_manifest": target_manifest,
        "plan": plan,
        "archive": archive,
        "envelope": envelope,
        "envelope_bytes": update_manifest.canonical_manifest_bytes(envelope),
        "base_manifest_bytes": update_manifest.canonical_manifest_bytes(base_manifest),
    }


@pytest.fixture()
def bundle(tmp_path: Path, install: Path, target: Path) -> dict:
    return _build_bundle(tmp_path, install, target)


def _release(bundle: dict) -> update.ReleaseInfo:
    return update.ReleaseInfo(
        version="9.9.9",
        tag="v9.9.9",
        name="v9.9.9",
        notes="",
        page_url="https://github.com/hatermedia/clipper/releases/tag/v9.9.9",
        published_at="2026-12-08T00:00:00Z",
        installer_name="ClipperSetup-9.9.9.exe",
        installer_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperSetup-9.9.9.exe"
        ),
        installer_size=1024,
        checksums_name="SHA256SUMS-9.9.9.txt",
        checksums_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/SHA256SUMS-9.9.9.txt"
        ),
        payload_name="ClipperPayload-9.9.9.zip",
        payload_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperPayload-9.9.9.zip"
        ),
        payload_size=bundle["archive"].stat().st_size,
        payload_envelope_name="ClipperPayload-9.9.9.json",
        payload_envelope_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperPayload-9.9.9.json"
        ),
        payload_base_version="9.9.8",
        payload_base_manifest_name="ClipperManifest-9.9.8.json",
        payload_base_manifest_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperManifest-9.9.8.json"
        ),
    )


def _sums(release: update.ReleaseInfo, bundle: dict, archive_bytes: bytes | None = None) -> str:
    payload = archive_bytes if archive_bytes is not None else bundle["archive"].read_bytes()
    lines = [
        f"{hashlib.sha256(payload).hexdigest()}  {release.payload_name}",
        f"{hashlib.sha256(bundle['envelope_bytes']).hexdigest()}  {release.payload_envelope_name}",
        f"{hashlib.sha256(bundle['base_manifest_bytes']).hexdigest()}  {release.payload_base_manifest_name}",
        f"{hashlib.sha256(b'installer').hexdigest()}  {release.installer_name}",
    ]
    return "\n".join(lines) + "\n"


def _fake_metadata(
    monkeypatch: pytest.MonkeyPatch,
    release: update.ReleaseInfo,
    bundle: dict,
    *,
    sums: str | None = None,
    envelope_bytes: bytes | None = None,
    base_manifest_bytes: bytes | None = None,
    keypair: tuple[str, str] | None = None,
) -> dict:
    """Stub the pinned-API lookup plus the bounded asset downloads.

    When *keypair* is given the checksum file is really signed with that
    ephemeral key, so the production signature path is exercised rather than
    bypassed.
    """

    checksums = sums if sums is not None else _sums(release, bundle)
    envelope = envelope_bytes if envelope_bytes is not None else bundle["envelope_bytes"]
    base_manifest = (
        base_manifest_bytes if base_manifest_bytes is not None
        else bundle["base_manifest_bytes"]
    )
    if keypair is None:
        keypair = _ACTIVE_KEYPAIR
    signature_hex = ""
    if keypair is not None:
        signature_hex = signing.sign(
            bytes.fromhex(keypair[0]), checksums.encode("utf-8")
        ).hex()

    def fake_json(url: str, timeout: float = 10.0):
        assets = [
            {"name": release.installer_name, "browser_download_url": release.installer_url, "size": release.installer_size},
            {"name": release.checksums_name, "browser_download_url": release.checksums_url, "size": 128},
            {"name": release.payload_name, "browser_download_url": release.payload_url, "size": release.payload_size},
            {"name": release.payload_envelope_name, "browser_download_url": release.payload_envelope_url, "size": len(envelope)},
            {"name": release.payload_base_manifest_name, "browser_download_url": release.payload_base_manifest_url, "size": len(base_manifest)},
        ]
        if signature_hex:
            assets.append(
                {
                    "name": f"{release.checksums_name}.sig",
                    "browser_download_url": f"{release.checksums_url}.sig",
                    "size": 128,
                }
            )
        return {
            "tag_name": release.tag,
            "name": release.tag,
            "html_url": release.page_url,
            "published_at": release.published_at,
            "draft": False,
            "prerelease": False,
            "assets": assets,
        }

    def fake_bytes(url: str, timeout: float = 30.0, limit: int = 4 * 1024 * 1024):
        if url == release.checksums_url:
            return checksums.encode("utf-8")
        if url == f"{release.checksums_url}.sig":
            return signature_hex.encode("ascii")
        if url == release.payload_envelope_url:
            return envelope
        if url == release.payload_base_manifest_url:
            return base_manifest
        raise update.UpdateError(f"unexpected asset fetch: {url}")

    monkeypatch.setattr(update, "_fetch_json", fake_json)
    monkeypatch.setattr(update, "_fetch_bytes", fake_bytes)
    return {"sums": checksums}


@pytest.fixture()
def keypair() -> tuple[str, str]:
    """An ephemeral Ed25519 key pair, generated for this test only."""

    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    return secret.hex(), public


@pytest.fixture()
def trusted(monkeypatch: pytest.MonkeyPatch, keypair: tuple[str, str]) -> str:
    """Enable compact updates and configure the ephemeral public key.

    The secret half is kept in a module global so the metadata fake can really
    sign the checksum file, exercising production verification end to end.
    """

    public = keypair[1]
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (public,))
    global _ACTIVE_KEYPAIR
    _ACTIVE_KEYPAIR = keypair
    yield public
    _ACTIVE_KEYPAIR = None


@pytest.fixture()
def stored_install(install: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the updater at the fixture install tree instead of the real one."""

    monkeypatch.setattr(update, "_local_install_root", lambda: install)
    return install


# --------------------------------------------------------------------------- #
# Capability gating
# --------------------------------------------------------------------------- #
def test_compact_switch_ships_enabled_for_the_launcher_release() -> None:
    # 0.9.10 is the first build that provisions the stable launcher, so it ships
    # the client. Enablement is not sufficient on its own: the key gate below and
    # the runner/eligibility checks still decide whether anything is offered.
    assert update.COMPACT_UPDATES is True


def test_compact_requires_trusted_keys_even_when_enabled(monkeypatch) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ())
    assert update.compact_updates_available() is False


def test_compact_enabled_only_with_switch_and_key(trusted) -> None:
    assert update.compact_updates_available() is True


def test_capability_check_is_network_free(monkeypatch, trusted) -> None:
    def explode(*args, **kwargs):
        raise AssertionError("capability check must not fetch")

    monkeypatch.setattr(update, "_fetch_json", explode)
    monkeypatch.setattr(update, "_fetch_bytes", explode)
    # Enabling the switch and a trusted key is enough; no release is consulted.
    assert update.compact_updates_available() is True


# --------------------------------------------------------------------------- #
# Eligibility
# --------------------------------------------------------------------------- #
def test_plan_refuses_when_compact_disabled(
    monkeypatch, bundle, install, stored_install
) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", False)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "compact_disabled_or_untrusted"


def test_plan_refuses_release_without_compact_assets(
    monkeypatch, trusted, bundle, stored_install
) -> None:
    release = _release(bundle)
    release = update.ReleaseInfo(**{**release.to_dict(), "payload_name": None})
    _fake_metadata(monkeypatch, release, bundle)
    plan = update.plan_compact_update(release)
    assert plan.eligible is False
    assert plan.reason == "release_has_no_compact_payload"


def test_plan_refuses_when_not_an_installed_build(
    monkeypatch, trusted, bundle
) -> None:
    monkeypatch.setattr(update, "_local_install_root", lambda: None)
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "not_an_installed_build"


def test_plan_refuses_unknown_local_version(
    monkeypatch, trusted, bundle, install, stored_install
) -> None:
    (install / "BUILD_INFO.txt").unlink()
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "local_version_unknown"


def test_plan_refuses_base_version_mismatch(
    monkeypatch, trusted, bundle, install, stored_install
) -> None:
    _write(install, "BUILD_INFO.txt", b"Clipper 9.9.0\n")
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "base_version_mismatch"


def test_plan_refuses_when_envelope_not_in_signed_checksums(
    monkeypatch, trusted, bundle, stored_install
) -> None:
    release = _release(bundle)
    sums = "\n".join(
        line for line in _sums(release, bundle).splitlines()
        if release.payload_envelope_name not in line
    ) + "\n"
    _fake_metadata(monkeypatch, release, bundle, sums=sums)
    plan = update.plan_compact_update(release)
    assert plan.eligible is False
    assert plan.reason == "envelope_not_in_signed_checksums"


def test_plan_refuses_when_payload_not_in_signed_checksums(
    monkeypatch, trusted, bundle, stored_install
) -> None:
    release = _release(bundle)
    sums = "\n".join(
        line for line in _sums(release, bundle).splitlines()
        if release.payload_name not in line
    ) + "\n"
    _fake_metadata(monkeypatch, release, bundle, sums=sums)
    plan = update.plan_compact_update(release)
    assert plan.eligible is False
    assert plan.reason == "payload_not_in_signed_checksums"


def test_plan_refuses_tampered_envelope_bytes(
    monkeypatch, trusted, bundle, stored_install
) -> None:
    release = _release(bundle)
    tampered = bundle["envelope_bytes"].replace(b"9.9.9", b"9.9.1")
    _fake_metadata(monkeypatch, release, bundle, envelope_bytes=tampered)
    plan = update.plan_compact_update(release)
    assert plan.eligible is False
    assert plan.reason == "envelope_not_in_signed_checksums"


def test_plan_refuses_swapped_target_manifest(
    monkeypatch, trusted, bundle, stored_install
) -> None:
    release = _release(bundle)
    envelope = json.loads(bundle["envelope_bytes"])
    envelope["target_manifest"]["files"][0]["sha256"] = "0" * 64
    forged = update_manifest.canonical_manifest_bytes(envelope)
    sums = _sums(release, bundle).replace(
        hashlib.sha256(bundle["envelope_bytes"]).hexdigest(),
        hashlib.sha256(forged).hexdigest(),
    )
    _fake_metadata(monkeypatch, release, bundle, envelope_bytes=forged, sums=sums)
    plan = update.plan_compact_update(release)
    assert plan.eligible is False
    assert plan.reason == "envelope_target_digest_mismatch"


def test_plan_refuses_envelope_for_another_base(
    monkeypatch, trusted, bundle, stored_install
) -> None:
    release = _release(bundle)
    envelope = json.loads(bundle["envelope_bytes"])
    envelope["base_version"] = "9.9.7"
    forged = update_manifest.canonical_manifest_bytes(envelope)
    sums = _sums(release, bundle).replace(
        hashlib.sha256(bundle["envelope_bytes"]).hexdigest(),
        hashlib.sha256(forged).hexdigest(),
    )
    _fake_metadata(monkeypatch, release, bundle, envelope_bytes=forged, sums=sums)
    plan = update.plan_compact_update(release)
    assert plan.eligible is False
    assert plan.reason == "envelope_base_mismatch"


def test_plan_refuses_corrupted_local_file(
    monkeypatch, trusted, bundle, install, stored_install
) -> None:
    _write(install, "_internal/change.pyd", b"CORRUPTED LOCALLY")
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "base_corrupted"


def test_plan_refuses_missing_local_file(
    monkeypatch, trusted, bundle, install, stored_install
) -> None:
    (install / "_internal/change.pyd").unlink()
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "base_missing"


def test_plan_is_eligible_for_exact_base(
    monkeypatch, trusted, bundle, stored_install
) -> None:
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is True, plan.reason
    assert plan.reason == "eligible"
    assert plan.plan_summary["deliverables"] == len(bundle["plan"].deliverables)
    assert plan.payload_bytes == bundle["archive"].stat().st_size


def test_plan_tolerates_installer_generated_extra(
    monkeypatch, trusted, bundle, install, stored_install
) -> None:
    # Uninstall.exe is not in the manifest; it must not block eligibility.
    assert (install / "Uninstall.exe").is_file()
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is True, plan.reason


@pytest.mark.parametrize("error", [update_manifest.ManifestError, OSError])
def test_plan_falls_back_when_base_is_unreadable_or_reparse(
    monkeypatch, trusted, bundle, stored_install, error
) -> None:
    def unreadable(*args, **kwargs):
        raise error("simulated linked or unreadable base")

    monkeypatch.setattr(update, "verify_base", unreadable)
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "base_unreadable"


def test_plan_refuses_unknown_file_in_a_write_target(
    monkeypatch, trusted, tmp_path, install
) -> None:
    # Build the bundle from a pristine tree, then add a user file afterwards.
    # The base manifest must describe the release payload, so a file that appears
    # later is genuinely unknown to it.
    target = tmp_path / "target"
    _write(target, "Clipper.exe", b"BASE-EXE" * 200)
    _write(target, "_internal/keep.dll", b"STABLE" * 300)
    _write(target, "_internal/change.pyd", b"NEW" * 150)
    _write(target, "_internal/add.txt", b"ADDED")
    _write(target, "BUILD_INFO.txt", b"Clipper 9.9.9\n")
    bundle = _build_bundle(tmp_path, install, target)

    # A user file sitting exactly where the payload wants to write blocks the path.
    _write(install, "_internal/add.txt", b"A USER FILE")
    monkeypatch.setattr(update, "_local_install_root", lambda: install)
    _fake_metadata(monkeypatch, _release(bundle), bundle)
    plan = update.plan_compact_update(_release(bundle))
    assert plan.eligible is False
    assert plan.reason == "base_extra_conflict"


# --------------------------------------------------------------------------- #
# Signed release metadata surfaces the assets
# --------------------------------------------------------------------------- #
def test_release_payload_selects_complete_compact_trio() -> None:
    payload = {
        "tag_name": "v9.9.9",
        "html_url": "https://github.com/hatermedia/clipper/releases/tag/v9.9.9",
        "assets": [
            {"name": "ClipperSetup-9.9.9.exe", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperSetup-9.9.9.exe", "size": 10},
            {"name": "SHA256SUMS-9.9.9.txt", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/SHA256SUMS-9.9.9.txt", "size": 10},
            {"name": "ClipperPayload-9.9.9.zip", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperPayload-9.9.9.zip", "size": 10},
            {"name": "ClipperPayload-9.9.9.json", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperPayload-9.9.9.json", "size": 10},
            {"name": "ClipperManifest-9.9.8.json", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperManifest-9.9.8.json", "size": 10},
        ],
    }
    release = update._release_from_payload(payload)
    assert release.has_compact_payload is True
    assert release.payload_name == "ClipperPayload-9.9.9.zip"
    assert release.payload_base_version == "9.9.8"


def test_release_payload_ignores_partial_compact_trio() -> None:
    payload = {
        "tag_name": "v9.9.9",
        "assets": [
            {"name": "ClipperSetup-9.9.9.exe", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperSetup-9.9.9.exe", "size": 10},
            {"name": "SHA256SUMS-9.9.9.txt", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/SHA256SUMS-9.9.9.txt", "size": 10},
            {"name": "ClipperPayload-9.9.9.zip", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperPayload-9.9.9.zip", "size": 10},
        ],
    }
    release = update._release_from_payload(payload)
    assert release.has_compact_payload is False


def test_release_payload_falls_back_for_payload_for_another_version() -> None:
    payload = {
        "tag_name": "v9.9.9",
        "assets": [
            {"name": "ClipperSetup-9.9.9.exe", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperSetup-9.9.9.exe", "size": 10},
            {"name": "SHA256SUMS-9.9.9.txt", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/SHA256SUMS-9.9.9.txt", "size": 10},
            {"name": "ClipperPayload-9.9.1.zip", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperPayload-9.9.1.zip", "size": 10},
            {"name": "ClipperPayload-9.9.1.json", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperPayload-9.9.1.json", "size": 10},
            {"name": "ClipperManifest-9.9.8.json", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperManifest-9.9.8.json", "size": 10},
        ],
    }
    release = update._release_from_payload(payload)
    # Malformed compact metadata never hides the full installer.
    assert release.has_compact_payload is False
    assert release.has_installer is True


def test_release_payload_falls_back_for_base_not_older() -> None:
    payload = {
        "tag_name": "v9.9.9",
        "assets": [
            {"name": "ClipperSetup-9.9.9.exe", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperSetup-9.9.9.exe", "size": 10},
            {"name": "SHA256SUMS-9.9.9.txt", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/SHA256SUMS-9.9.9.txt", "size": 10},
            {"name": "ClipperPayload-9.9.9.zip", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperPayload-9.9.9.zip", "size": 10},
            {"name": "ClipperPayload-9.9.9.json", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperPayload-9.9.9.json", "size": 10},
            {"name": "ClipperManifest-9.9.9.json", "browser_download_url": f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/ClipperManifest-9.9.9.json", "size": 10},
        ],
    }
    release = update._release_from_payload(payload)
    assert release.has_compact_payload is False
    assert release.has_installer is True


def _compact_assets(*, base_manifests: list[str], target: str = "9.9.9") -> dict:
    base_url = f"https://github.com/{update.GITHUB_REPO}/releases/download/v{target}"
    assets = [
        {"name": f"ClipperSetup-{target}.exe", "browser_download_url": f"{base_url}/ClipperSetup-{target}.exe", "size": 10},
        {"name": f"SHA256SUMS-{target}.txt", "browser_download_url": f"{base_url}/SHA256SUMS-{target}.txt", "size": 10},
        {"name": f"ClipperPayload-{target}.zip", "browser_download_url": f"{base_url}/ClipperPayload-{target}.zip", "size": 10},
        {"name": f"ClipperPayload-{target}.json", "browser_download_url": f"{base_url}/ClipperPayload-{target}.json", "size": 10},
    ]
    for name in base_manifests:
        assets.append(
            {"name": name, "browser_download_url": f"{base_url}/{name}", "size": 10}
        )
    return {"tag_name": f"v{target}", "assets": assets}


@pytest.mark.parametrize(
    "base_manifests",
    [
        ["ClipperManifest-9.9.9.json", "ClipperManifest-9.9.8.json"],
        ["ClipperManifest-9.9.8.json", "ClipperManifest-9.9.9.json"],
        ["ClipperManifest-9.9.9.json"],
        ["ClipperManifest-9.9.8.json", "ClipperManifest-9.9.7.json"],
        ["ClipperManifest-9.9.8.json", "ClipperManifest-9.9.8.json"],
    ],
)
def test_release_payload_base_selection_is_exactly_one_strictly_older(
    base_manifests
) -> None:
    release = update._release_from_payload(_compact_assets(base_manifests=base_manifests))
    older = [
        name for name in base_manifests
        if name != "ClipperManifest-9.9.9.json"
    ]
    if len(older) == 1:
        # Target-own manifests are ignored, extras do not disturb one older base.
        assert release.has_compact_payload is True
        assert release.payload_base_version == "9.9.8"
        return
    # No base, competing bases, or duplicate bases are ambiguous: full fallback.
    assert release.has_compact_payload is False
    assert release.has_installer is True


# --------------------------------------------------------------------------- #
# Download discipline
# --------------------------------------------------------------------------- #
def test_download_verifies_signed_digest_and_writes_atomically(
    monkeypatch, trusted, bundle, stored_install, tmp_path
) -> None:
    release = _release(bundle)
    _fake_metadata(monkeypatch, release, bundle)
    plan = update.plan_compact_update(release)
    payload = bundle["archive"].read_bytes()

    class FakeResponse:
        def __init__(self, data: bytes) -> None:
            self.data = data
            self.headers: dict[str, str] = {"Content-Length": str(len(data))}

        def read(self, size: int = -1) -> bytes:
            chunk, self.data = self.data[:size], self.data[size:]
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

    monkeypatch.setattr(update, "_open_url", lambda url, timeout: FakeResponse(payload))
    out = update.download_compact_payload(
        plan, destination=tmp_path / "download" / release.payload_name
    )
    assert out.read_bytes() == payload
    assert not out.with_suffix(out.suffix + ".part").exists()


def test_download_rejects_wrong_digest_and_removes_partial(
    monkeypatch, trusted, bundle, stored_install, tmp_path
) -> None:
    release = _release(bundle)
    _fake_metadata(monkeypatch, release, bundle)
    plan = update.plan_compact_update(release)

    class FakeResponse:
        def __init__(self, data: bytes) -> None:
            self.data = data
            self.headers: dict[str, str] = {"Content-Length": str(len(data))}

        def read(self, size: int = -1) -> bytes:
            chunk, self.data = self.data[:size], self.data[size:]
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

    tampered = bytearray(bundle["archive"].read_bytes())
    tampered[100] ^= 0xFF
    monkeypatch.setattr(update, "_open_url", lambda url, timeout: FakeResponse(bytes(tampered)))
    dest = tmp_path / "download" / release.payload_name
    with pytest.raises(update.UpdateError):
        update.download_compact_payload(plan, destination=dest)
    assert not dest.exists()
    assert not (dest.parent / (release.payload_name + ".part")).exists()


def test_download_refuses_ineligible_plan(monkeypatch, bundle) -> None:
    plan = update.CompactPlan(False, "compact_disabled_or_untrusted")
    with pytest.raises(update.CompactUpdateUnavailable):
        update.download_compact_payload(plan)


# --------------------------------------------------------------------------- #
# Verified staging
# --------------------------------------------------------------------------- #
def test_stage_materialises_target_and_leaves_install_untouched(
    monkeypatch, trusted, bundle, install, stored_install, tmp_path
) -> None:
    release = _release(bundle)
    _fake_metadata(monkeypatch, release, bundle)
    plan = update.plan_compact_update(release)
    assert plan.eligible is True, plan.reason

    before = update_manifest.base_tree_fingerprint(install)
    result = update.stage_compact_update(plan, bundle["archive"], tmp_path / "work")
    after = update_manifest.base_tree_fingerprint(install)

    assert before == after
    assert result.complete is True
    for entry in bundle["target_manifest"]["files"]:
        staged = result.staging_root / entry["path"]
        assert staged.is_file()
        assert update_manifest.sha256_file(staged) == entry["sha256"]


def test_stage_refuses_removal_outside_app_bundle(
    monkeypatch, trusted, bundle, install, stored_install, tmp_path
) -> None:
    envelope = json.loads(bundle["envelope_bytes"])
    # Pretend the base listed a root-level file the target no longer has.
    envelope["target_manifest"] = dict(envelope["target_manifest"])
    plan = update.CompactPlan(
        True,
        "eligible",
        release=_release(bundle),
        base_manifest={
            **bundle["base_manifest"],
            "files": bundle["base_manifest"]["files"]
            + [{"path": "README.txt", "size": 1, "sha256": "0" * 64}],
            "file_count": len(bundle["base_manifest"]["files"]) + 1,
        },
        envelope=envelope,
        plan_summary={},
        payload_bytes=bundle["archive"].stat().st_size,
        install_root=install,
    )
    with pytest.raises(update.CompactUpdateUnavailable):
        update.stage_compact_update(plan, bundle["archive"], tmp_path / "work")


def test_stage_refuses_installer_generated_overwrite(
    monkeypatch, trusted, bundle, stored_install, tmp_path, install
) -> None:
    envelope = json.loads(bundle["envelope_bytes"])
    envelope["target_manifest"]["files"].append(
        {"path": "Uninstall.exe", "size": 4, "sha256": "0" * 64}
    )
    plan = update.CompactPlan(
        True, "eligible", release=_release(bundle),
        base_manifest=bundle["base_manifest"], envelope=envelope,
        plan_summary={}, payload_bytes=1, install_root=install,
    )
    with pytest.raises(update.CompactUpdateUnavailable):
        update.stage_compact_update(plan, bundle["archive"], tmp_path / "work")


def test_stage_refuses_ineligible_plan(bundle, tmp_path) -> None:
    plan = update.CompactPlan(False, "compact_disabled_or_untrusted")
    with pytest.raises(update.CompactUpdateUnavailable):
        update.stage_compact_update(plan, bundle["archive"], tmp_path / "work")


def test_stage_refuses_corrupted_install(
    monkeypatch, trusted, bundle, install, stored_install, tmp_path
) -> None:
    release = _release(bundle)
    _fake_metadata(monkeypatch, release, bundle)
    plan = update.plan_compact_update(release)
    assert plan.eligible is True
    # Corrupt the install *after* the plan was made: staging must re-verify.
    _write(install, "_internal/change.pyd", b"CHANGED AFTER PLANNING")
    with pytest.raises(update.ManifestError):
        update.stage_compact_update(plan, bundle["archive"], tmp_path / "work")
    assert not (tmp_path / "work").exists() or not any((tmp_path / "work").iterdir())
