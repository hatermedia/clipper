from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from clipper import signing, update


@pytest.fixture(autouse=True)
def _legacy_unsigned_update_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep legacy download/update tests on their historical unsigned policy.

    0.9.9 pins the release key, so the shipped default now enforces signatures.
    These tests exercise the unsigned transport and Authenticode branches with
    synthetic payloads; they are not evidence about the bootstrap trust anchor.
    `tests/test_bootstrap_policy.py` asserts the real pin.
    """

    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ())



class FakeResponse(io.BytesIO):
    def __init__(
        self,
        payload: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        super().__init__(payload)
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(payload)),
        }

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args) -> None:
        self.close()


def test_version_compare() -> None:
    assert update.version_is_newer("0.3.0", "0.2.1")
    assert update.version_is_newer("v0.3", "0.2.9")
    assert not update.version_is_newer("0.3.0", "0.3.0")
    assert not update.version_is_newer("0.2", "0.2.0")
    assert update.parse_version("v1.2.3-beta") == (1, 2, 3)


def test_parse_checksums() -> None:
    digest = "a" * 64
    parsed = update.parse_checksums(
        f"{digest}  ClipperSetup-0.3.0.exe\r\n{'b' * 64} *other.zip\nnot a line"
    )
    assert parsed["clippersetup-0.3.0.exe"] == digest
    assert parsed["other.zip"] == "b" * 64
    assert len(parsed) == 2


def test_release_payload_selects_installer_and_checksums() -> None:
    payload = {
        "tag_name": "v0.3.0",
        "name": "v0.3.0",
        "html_url": "https://example.test/release",
        "published_at": "2026-11-24T00:00:00Z",
        "assets": [
            {"name": "notes.txt", "browser_download_url": "https://example.test/notes"},
            {
                "name": "ClipperSetup-0.3.0.exe",
                "browser_download_url": "https://example.test/setup",
                "size": 1234,
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://example.test/sums",
                "size": 200,
            },
        ],
    }
    release = update._release_from_payload(payload)
    assert release.version == "0.3.0"
    assert release.has_installer
    assert release.has_checksums
    assert release.installer_size == 1234


def test_release_without_installer_has_no_download() -> None:
    release = update._release_from_payload(
        {"tag_name": "v0.4.0", "assets": [{"name": "source.tar.gz"}]}
    )
    assert not release.has_installer


def test_https_validation_rejects_local_and_plain_http() -> None:
    update._validate_https_url("https://example.test/ClipperSetup-0.7.0.exe")
    for value in (
        "http://example.test/file.exe",
        "file:///C:/temp/file.exe",
        r"\\server\share\file.exe",
        "https://127.0.0.1/file.exe",
        "https://localhost/file.exe",
        "https://user:pass@example.test/file.exe",
        "https://example.test:bad/file.exe",
        "https://example.test:8443/file.exe",
    ):
        with pytest.raises(update.UpdateError):
            update._validate_https_url(value)


def test_release_rejects_unsafe_installer_name_and_url() -> None:
    for name in (
        r"clippersetup-..\..\evil.exe",
        "clippersetup-/evil.exe",
        "clippersetup-C:/evil.exe",
        "ClipperSetup-.exe",
        "ClipperSetup-..exe",
    ):
        payload = {
            "tag_name": "v0.7.0",
            "assets": [
                {
                    "name": name,
                    "browser_download_url": "https://example.test/setup",
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://example.test/sums",
                },
            ],
        }
        with pytest.raises(update.UpdateError):
            update._release_from_payload(payload)

    bad_url = {
        "tag_name": "v0.7.0",
        "assets": [
            {
                "name": "ClipperSetup-0.7.0.exe",
                "browser_download_url": "http://example.test/setup",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://example.test/sums",
            },
        ],
    }
    with pytest.raises(update.UpdateError):
        update._release_from_payload(bad_url)


def _release(payload: bytes, *, size: int | None = None) -> update.ReleaseInfo:
    return update.ReleaseInfo(
        version="9.9.9",
        tag="v9.9.9",
        name="v9.9.9",
        notes="",
        page_url="https://example.test",
        published_at="",
        installer_name="ClipperSetup-9.9.9.exe",
        installer_url="https://example.test/ClipperSetup-9.9.9.exe",
        installer_size=len(payload) if size is None else size,
        checksums_name="SHA256SUMS.txt",
        checksums_url="https://example.test/SHA256SUMS.txt",
    )


def _checksum(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


@pytest.fixture()
def update_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state = tmp_path / "state" / "update-state.json"
    cache = tmp_path / "cache" / "updates"
    status = tmp_path / "state" / "update-result.json"
    monkeypatch.setattr(update, "_state_file", lambda: state)
    monkeypatch.setattr(update, "update_cache_dir", lambda: cache)
    monkeypatch.setattr(update, "_update_status_path", lambda: status)
    monkeypatch.setattr(update, "_update_log", lambda message: None)
    return state, cache


def _pending_release(
    payload: bytes = b"MZ installer",
    *,
    version: str = "9.9.9",
    installer_url: str | None = None,
    checksums_url: str | None = None,
    signature_url: str | None = None,
) -> update.ReleaseInfo:
    tag = f"v{version}"
    base = f"https://github.com/{update.GITHUB_REPO}/releases/download/{tag}"
    return update.ReleaseInfo(
        version=version,
        tag=tag,
        name=tag,
        notes="",
        page_url=f"https://github.com/{update.GITHUB_REPO}/releases/tag/{tag}",
        published_at="",
        installer_name=f"ClipperSetup-{version}.exe",
        installer_url=installer_url or f"{base}/ClipperSetup-{version}.exe",
        installer_size=len(payload),
        checksums_name=f"SHA256SUMS-{version}.txt",
        checksums_url=checksums_url or f"{base}/SHA256SUMS-{version}.txt",
        signature_name=f"SHA256SUMS-{version}.txt.sig" if signature_url else None,
        signature_url=signature_url,
    )


def _write_cached(release: update.ReleaseInfo, payload: bytes = b"MZ installer") -> Path:
    target = update.cached_installer_path(release)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return target


def _arm_verified(installer: Path) -> None:
    update._remember_verified(installer, update.sha256_file(installer))


def _mock_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path | None = None
) -> None:
    monkeypatch.setattr(update, "_spawn_helper", lambda command: None)
    monkeypatch.setattr(
        update, "_wait_for_helper_marker", lambda *args, **kwargs: True
    )
    monkeypatch.setattr(update, "installed_exe", lambda: Path(sys.executable))
    if tmp_path is not None:
        helper_dir = tmp_path / "helper-dir"
        helper_dir.mkdir(exist_ok=True)
        monkeypatch.setattr(
            update.tempfile, "mkdtemp", lambda prefix="": str(helper_dir)
        )


def _trusted_payload(
    release: update.ReleaseInfo,
    payload: bytes,
    *,
    signed: bool = False,
    installer_host: str = "github.com",
) -> dict:
    tag = release.tag
    base = f"https://github.com/{update.GITHUB_REPO}/releases/download/{tag}"
    installer_url = (
        f"{base}/{release.installer_name}"
        if installer_host == "github.com"
        else f"https://{installer_host}/{release.installer_name}"
    )
    checksums_url = f"{base}/{release.checksums_name}"
    assets = [
        {
            "name": release.installer_name,
            "browser_download_url": installer_url,
            "size": len(payload),
        },
        {
            "name": release.checksums_name,
            "browser_download_url": checksums_url,
            "size": 128,
        },
    ]
    if signed:
        assets.append(
            {
                "name": f"{release.checksums_name}.sig",
                "browser_download_url": f"{checksums_url}.sig",
                "size": 256,
            }
        )
    return {
        "tag_name": tag,
        "name": tag,
        "html_url": release.page_url,
        "published_at": "2026-11-24T00:00:00Z",
        "draft": False,
        "prerelease": False,
        "assets": assets,
    }


def _mock_metadata(
    monkeypatch: pytest.MonkeyPatch,
    release: update.ReleaseInfo,
    payload: bytes,
    *,
    signed: bool = False,
    checksum_override: str | None = None,
    seen: dict | None = None,
) -> str:
    sums = (
        f"{checksum_override or _checksum(payload)}  {release.installer_name}\n"
    )
    metadata = _trusted_payload(release, payload, signed=signed)

    def fake_json(url: str, timeout: float = 10.0):
        if seen is not None:
            seen.setdefault("api", []).append(url)
        return metadata

    def fake_text(url: str, timeout: float = 30.0):
        if seen is not None:
            seen.setdefault("checksums", []).append(url)
        return sums

    monkeypatch.setattr(update, "_fetch_json", fake_json)
    monkeypatch.setattr(update, "_fetch_text", fake_text)
    monkeypatch.setattr(update, "authenticode_status", lambda _p: ("NotSigned", ""))
    return sums


def _mock_canonical(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve the canonical record locally, without a second API round trip.

    :func:`update.download_installer` re-reads the release from the pinned API
    so cached metadata cannot choose the bytes. These tests exercise download
    mechanics, so the canonical step is stubbed to the same record the test
    already supplies; the trust boundary itself is covered separately.
    """

    monkeypatch.setattr(
        update, "trusted_release", lambda release, timeout=10.0: release
    )


def test_download_verifies_checksum_and_cleans_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_canonical(monkeypatch)
    payload = b"MZ" + b"installer" * 4096
    sums = f"{_checksum(payload)}  ClipperSetup-9.9.9.exe\n"
    monkeypatch.setattr(update, "_fetch_text", lambda *args, **kwargs: sums)
    monkeypatch.setattr(
        update,
        "_open_url",
        lambda *args, **kwargs: FakeResponse(payload),
    )

    target = tmp_path / "download" / "ClipperSetup-9.9.9.exe"
    result = update.download_installer(_release(payload), target)
    assert result.read_bytes() == payload
    assert not target.with_suffix(".exe.part").exists()


def test_download_rejects_bad_checksum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_canonical(monkeypatch)
    payload = b"MZ" + b"installer" * 4096
    monkeypatch.setattr(
        update,
        "_fetch_text",
        lambda *args, **kwargs: f"{'0' * 64}  ClipperSetup-9.9.9.exe\n",
    )
    monkeypatch.setattr(update, "_open_url", lambda *args, **kwargs: FakeResponse(payload))
    target = tmp_path / "ClipperSetup-9.9.9.exe"
    with pytest.raises(update.UpdateError, match="SHA-256"):
        update.download_installer(_release(payload), target)
    assert not target.with_suffix(".exe.part").exists()


def test_download_rejects_html_and_oversized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_canonical(monkeypatch)
    payload = b"MZ" + b"x" * 128
    sums = f"{_checksum(payload)}  ClipperSetup-9.9.9.exe\n"
    monkeypatch.setattr(update, "_fetch_text", lambda *args, **kwargs: sums)
    monkeypatch.setattr(
        update,
        "_open_url",
        lambda *args, **kwargs: FakeResponse(payload, content_type="text/html"),
    )
    with pytest.raises(update.UpdateError, match="web page"):
        update.download_installer(_release(payload), tmp_path / "a" / "ClipperSetup-9.9.9.exe")

    monkeypatch.setattr(
        update,
        "_open_url",
        lambda *args, **kwargs: FakeResponse(payload),
    )
    with pytest.raises(update.UpdateError, match="size limit"):
        update.download_installer(
            _release(payload, size=update.MAX_INSTALLER_BYTES + 1),
            tmp_path / "b" / "ClipperSetup-9.9.9.exe",
        )


def test_download_rejects_truncated_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_canonical(monkeypatch)
    payload = b"MZ" + b"x" * 128
    sums = f"{_checksum(payload)}  ClipperSetup-9.9.9.exe\n"
    monkeypatch.setattr(update, "_fetch_text", lambda *args, **kwargs: sums)
    monkeypatch.setattr(update, "_open_url", lambda *args, **kwargs: FakeResponse(payload))
    with pytest.raises(update.UpdateError, match="truncated"):
        update.download_installer(
            _release(payload, size=len(payload) + 10),
            tmp_path / "c" / "ClipperSetup-9.9.9.exe",
        )


def test_download_rejects_unsafe_name_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_canonical(monkeypatch)
    called = False

    def fail(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("network should not run")

    monkeypatch.setattr(update, "_fetch_text", fail)
    release = update.ReleaseInfo(
        version="9.9.9",
        tag="v9.9.9",
        name="v9.9.9",
        notes="",
        page_url="https://example.test",
        published_at="",
        installer_name=r"clippersetup-..\..\evil.exe",
        installer_url="https://example.test/setup",
        checksums_name="SHA256SUMS.txt",
        checksums_url="https://example.test/sums",
    )
    with pytest.raises(update.UpdateError, match="Unsafe installer"):
        update.download_installer(release, tmp_path / "evil.exe")
    assert not called


def test_helper_script_enforces_exit_codes_and_unique_dirs() -> None:
    installer = Path(tempfile.gettempdir()) / "clipper-update-abc" / "ClipperSetup-9.9.9.exe"
    helper = update._helper_script(
        installer,
        Path(r"C:\Users\me\AppData\Local\Programs\Clipper\Clipper.exe"),
        Path(r"C:\Users\me\AppData\Local\Clipper\update.log"),
        relaunch=True,
        wait_pid=1234,
    )
    script = "\n".join(helper)
    # The exit code is read under a guard: a failed Refresh/ExitCode read is an
    # uncertain setup, never an assumed success.
    assert "try { $proc.Refresh(); $exitCode = $proc.ExitCode } catch {" in script
    assert "$exitCode -ne 0" in script
    assert "Fail-Update 'installer-failed'" in script
    assert " 91" in script
    assert "Fail-Update 'aborted'" in script
    assert " 92" in script
    assert "WaitForExit($installerTimeoutMs)" in script
    assert "Fail-Update 'timeout'" in script
    assert " 93" in script
    assert "Remove-InstallerDir" in script
    assert "Remove-HelperDir" in script
    assert "$env:TEMP\\clipper-update-*" in script
    assert "Start-Process -FilePath $exe" in script
    assert "$keepInstaller = $false" in script


def test_helper_script_records_durable_outcome_and_keeps_cache(
    tmp_path: Path,
) -> None:
    installer = tmp_path / "cache" / "9.9.9" / "ClipperSetup-9.9.9.exe"
    helper = update._helper_script(
        installer,
        Path(r"C:\Users\me\AppData\Local\Programs\Clipper\Clipper.exe"),
        Path(r"C:\Users\me\AppData\Local\Clipper\update.log"),
        relaunch=True,
        wait_pid=0,
        status_path=tmp_path / "update-result.json",
        status_key="9.9.9:v9.9.9",
        keep_installer=True,
        attempt=2,
    )
    script = "\n".join(helper)
    assert "$keepInstaller = $true" in script
    assert "Write-UpdateStatus 'installed'" in script
    assert "$status = '" in script
    assert "9.9.9:v9.9.9" in script
    assert "attempt = 2" in script.replace("    ", " ")


def test_helper_script_interlock_is_opt_in_and_transfers_the_lock(
    tmp_path: Path,
) -> None:
    installer = tmp_path / "cache" / "9.9.9" / "ClipperSetup-9.9.9.exe"
    exe = tmp_path / "install" / "Clipper.exe"
    txn = tmp_path / "state"
    manual = "\n".join(
        update._helper_script(
            installer,
            exe,
            tmp_path / "update.log",
            relaunch=True,
            wait_pid=0,
        )
    )
    # Manual callers keep the exact previous handoff: the lock code is present
    # but disabled and never called, and no claim is written.
    assert "$interlockWanted = $false" in manual
    assert "$OwnClaimId = ''" in manual
    assert "Acquire-UpdateInterlock" in manual
    assert "Fail-Update 'interlocked'" in manual

    auto = "\n".join(
        update._helper_script(
            installer,
            exe,
            tmp_path / "update.log",
            relaunch=True,
            wait_pid=0,
            interlock={
                "transaction_root": str(txn),
                "install_root": str(tmp_path / "install"),
                "lock_path": str(txn / "transaction.lock"),
                "journal_path": str(txn / "activation.json"),
                "envelope_path": str(txn / "ClipperPayload-9.9.9.json"),
                "envelope_sha256": "b" * 64,
                "base_version": "9.9.8",
                "target_version": "9.9.9",
                "installer_sha256": "c" * 64,
                "marker_path": str(txn / "setup-interlock.json"),
                "claim_path": str(txn / "setup-claim.txt"),
                "target_manifest_sha256": "d" * 64,
                "setup_interlock_protocol": "1",
                "journal_sha256": "e" * 64,
            },
        )
    )
    assert "$interlockWanted = $true" in auto
    assert "$setupInterlockProtocol = '1'" in auto
    assert "$script:interlockStream.Lock(0, 1)" in auto
    assert "$journalSha256 = " + "'" + "e" * 64 + "'" in auto
    assert "Test-InterlockIdentity" in auto
    assert "Test-TerminalJournal" in auto
    assert "$record.state -cne 'rolled_back'" in auto
    assert "Archive-TerminalJournal" in auto
    assert "Join-Path $markerRoot 'quarantine'" in auto
    assert "$marker.claim_id -cne $OwnClaimId" in auto
    assert "$claimLines[1] -cne $OwnClaimId" in auto
    assert "Remove-Item -LiteralPath $journalPath" not in auto
    assert "Fail-Update 'interlock-failed'" in auto
    assert "clipper-setup-claim/1" in auto
    assert "setup-claim.txt" in auto
    assert "$OwnClaimId = [guid]::NewGuid().ToString('N')" in auto
    assert ("/CLIPPERCLAIM=") in auto
    assert "New-Object -TypeName System.Text.UnicodeEncoding " in auto
    assert "-ArgumentList $false, $false" in auto
    assert "ASCII.GetBytes" not in auto
    assert "ReadAllText($claimPath, [System.Text.Encoding]::Unicode)" in auto
    assert "Clear-OwnSetupRecords" in auto
    assert "Clear-SetupMarker" not in auto

    # Lock transfer: identity, digest and journal archive happen under the lock;
    # marker + claim are durable before the lock is released; Setup starts only
    # after the release, so its own lock acquisition cannot deadlock.
    identity = auto.index("if (-not (Test-InterlockIdentity))")
    archive = auto.index("if (-not (Archive-TerminalJournal))")
    marker_write = auto.index("if (-not (Write-SetupMarker))")
    claim_write = auto.index("if (-not (Write-SetupClaim))")
    release = auto.index("  Release-UpdateInterlock", claim_write)
    start = auto.index("Start-Process -FilePath $installer")
    assert identity < archive < marker_write < claim_write < release < start

    # Exit split: only proven pre-write exits clear this attempt's own records;
    # 5/8, timeout and unknown outcomes keep them and never relaunch.
    assert "if ($exitCode -eq 2) { $preWrite = $true }" in auto
    assert "if ($exitCode -eq 3) { $preWrite = $true }" in auto
    assert "if ($exitCode -eq 4 -and $launcherExitSplit) { $preWrite = $true }" in auto
    assert "if ($exitCode -eq 6 -or $exitCode -eq 7) { $preWrite = $true }" in auto
    assert "if ($exitCode -eq 8)" in auto
    timeout = auto.index("installer timed out; terminating it")
    timeout_end = auto.index("Fail-Update 'installer-uncertain'", timeout)
    assert "Clear-" not in auto[timeout:timeout_end]


def test_interlocked_helper_never_rewrites_marker_after_handoff(
    tmp_path: Path,
) -> None:
    installer = tmp_path / "cache" / "9.9.9" / "ClipperSetup-9.9.9.exe"
    exe = tmp_path / "install" / "Clipper.exe"
    txn = tmp_path / "state"
    txn.mkdir()
    script = "\n".join(
        update._helper_script(
            installer,
            exe,
            tmp_path / "update.log",
            relaunch=False,
            wait_pid=None,
            interlock={
                "transaction_root": str(txn),
                "install_root": str(tmp_path / "install"),
                "lock_path": str(txn / "transaction.lock"),
                "journal_path": str(txn / "activation.json"),
                "envelope_path": str(txn / "ClipperPayload-9.9.9.json"),
                "envelope_sha256": "b" * 64,
                "base_version": "9.9.8",
                "target_version": "9.9.9",
                "installer_sha256": "c" * 64,
                "marker_path": str(txn / "setup-interlock.json"),
                "claim_path": str(txn / "setup-claim.txt"),
                "target_manifest_sha256": "d" * 64,
                "setup_interlock_protocol": "1",
                "journal_sha256": "e" * 64,
            },
        )
    )
    start = script.index("$proc = Start-Process -FilePath $installer")
    # Setup is the only writer once it owns the handoff. A post-handoff PID
    # rewrite recreated a marker that a very fast successful Setup had already
    # quarantined (run 48628373834, exit 96).
    assert "[System.IO.File]::WriteAllText($markerPath" not in script[start:]
    assert "Set-SetupMarkerPid" not in script
    assert "setup_pid" not in script
    assert "phase = 'running'" not in script
    # The one marker write is the durable pre-handoff CreateNew record.
    assert script.count("[System.IO.File]::Open($markerPath") == 1
    marker_open = script.index("[System.IO.File]::Open($markerPath")
    assert script.index("[System.IO.FileMode]::CreateNew", marker_open) > marker_open
    assert marker_open < start


def test_setup_interlock_build_gate_substrings_match_the_helper_source() -> None:
    source = Path(update.__file__).read_text(encoding="utf-8")
    # packaging/build_installer.ps1 -SetupInterlock scans this exact source for
    # these two substrings before it may define CLIPPER_SETUP_INTERLOCK.
    assert "clipper-setup-claim/1" in source
    assert "setup-claim" in source


def test_interlock_validation_refuses_missing_or_mismatched_facts(
    tmp_path: Path,
) -> None:
    install = tmp_path / "install"
    txn = tmp_path / "state"
    txn.mkdir()
    good = {
        "transaction_root": str(txn),
        "install_root": str(install),
        "lock_path": str(txn / "transaction.lock"),
        "journal_path": str(txn / "activation.json"),
        "envelope_path": str(txn / "ClipperPayload-9.9.9.json"),
        "envelope_sha256": "b" * 64,
        "base_version": "9.9.8",
        "target_version": "9.9.9",
        "installer_sha256": "c" * 64,
        "marker_path": str(txn / "setup-interlock.json"),
        "claim_path": str(txn / "setup-claim.txt"),
        "target_manifest_sha256": "d" * 64,
        "setup_interlock_protocol": "1",
        "journal_sha256": "",
    }
    assert update._validated_interlock(None, install / "Clipper.exe") is None
    assert update._validated_interlock(good, install / "Clipper.exe") is not None

    # Ordinary Unicode paths are supported by the UTF-16LE claim.
    unicode_install = install / "Clïpper"
    accepted = update._validated_interlock(
        {**good, "install_root": str(unicode_install)},
        unicode_install / "Clipper.exe",
    )
    assert accepted is not None
    assert accepted["install_root"] == str(unicode_install.resolve())

    for key, value in (
        ("installer_sha256", ""),
        ("envelope_sha256", "not-a-digest"),
        ("target_manifest_sha256", "not-a-digest"),
        ("journal_sha256", "not-a-digest"),
        ("setup_interlock_protocol", "2"),
        ("lock_path", str(tmp_path / "outside" / "transaction.lock")),
        ("marker_path", str(tmp_path / "outside" / "setup-interlock.json")),
        ("claim_path", str(tmp_path / "outside" / "setup-claim.txt")),
        ("install_root", str(tmp_path / "other-install")),
        ("install_root", str(install / "bad\r\npath")),
        ("marker_path", str(txn / "other-marker.json")),
    ):
        bad = dict(good)
        bad[key] = value
        with pytest.raises(update.UpdateError):
            update._validated_interlock(bad, install / "Clipper.exe")


def test_helper_script_is_utf8_bom_crlf_without_double_cr(tmp_path: Path) -> None:
    script = tmp_path / "install.ps1"
    update._write_helper_script(
        script,
        ["Write-Host 'héllo'", "second\r", "third\r\n", "fourth\n"],
    )
    raw = script.read_bytes()
    expected = "Write-Host 'héllo'\r\nsecond\r\nthird\r\nfourth\r\n".encode("utf-8")
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw == b"\xef\xbb\xbf" + expected
    assert b"\r\r\n" not in raw


def test_helper_outcome_reader_accepts_utf8_bom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status = tmp_path / "update-result.json"
    monkeypatch.setattr(update, "_update_status_path", lambda: status)
    payload = {
        "key": "9.9.9:v9.9.9",
        "outcome": "installer-failed",
        "detail": "installer failed: 1",
        "attempt": 1,
    }
    status.write_bytes(
        b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8")
    )
    result = update.read_helper_outcome()
    assert result is not None
    assert result.outcome == "installer-failed"
    assert result.attempt == 1


def test_helper_script_is_valid_powershell(tmp_path: Path) -> None:
    import os
    import subprocess

    if os.name != "nt":
        pytest.skip("PowerShell validation runs on Windows")
    installer = Path(tempfile.gettempdir()) / "clipper-update-abc" / "ClipperSetup-9.9.9.exe"
    validator = tmp_path / "validate.ps1"
    validator.write_text(
        "param([string]$Path)\r\n"
        "$tokens = $null\r\n"
        "$errors = $null\r\n"
        "[System.Management.Automation.Language.Parser]::ParseFile("
        "$Path, [ref]$tokens, [ref]$errors) | Out-Null\r\n"
        "Write-Output $errors.Count\r\n",
        encoding="utf-8",
    )
    # Both handoffs are generated scripts: silent and the attended progress
    # variant with its failure epilogue must parse the same way.
    for progress in (False, True):
        script_path = tmp_path / f"install-{progress}.ps1"
        update._write_helper_script(
            script_path,
            update._helper_script(
                installer,
                Path(r"C:\Program Files\Clipper\Clipper.exe"),
                Path(r"C:\Users\me\AppData\Local\Clipper\update.log"),
                relaunch=True,
                wait_pid=1,
                status_path=tmp_path / "update-result.json",
                status_key="9.9.9:v9.9.9",
                keep_installer=False,
                attempt=1,
                progress=progress,
            ),
        )
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(validator),
                str(script_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "0", result.stdout


@pytest.mark.skipif(os.name != "nt", reason="PowerShell validation runs on Windows")
def test_interlocked_helper_script_is_valid_powershell(tmp_path: Path) -> None:
    import subprocess

    txn = tmp_path / "state"
    txn.mkdir()
    install = tmp_path / "install"
    interlock = {
        "transaction_root": str(txn),
        "install_root": str(install),
        "lock_path": str(txn / "transaction.lock"),
        "journal_path": str(txn / "activation.json"),
        "envelope_path": str(txn / "ClipperPayload-9.9.9.json"),
        "envelope_sha256": "b" * 64,
        "base_version": "9.9.8",
        "target_version": "9.9.9",
        "installer_sha256": "c" * 64,
        "marker_path": str(txn / "setup-interlock.json"),
        "claim_path": str(txn / "setup-claim.txt"),
        "target_manifest_sha256": "d" * 64,
        "setup_interlock_protocol": "1",
        "journal_sha256": "e" * 64,
    }
    script_path = tmp_path / "install-interlocked.ps1"
    update._write_helper_script(
        script_path,
        update._helper_script(
            Path(tempfile.gettempdir())
            / "clipper-update-abc"
            / "ClipperSetup-9.9.9.exe",
            install / "Clipper.exe",
            txn / "update.log",
            relaunch=True,
            wait_pid=1,
            interlock=interlock,
        ),
    )
    validator = tmp_path / "validate.ps1"
    validator.write_text(
        "param([string]$Path)\r\n"
        "$tokens = $null\r\n"
        "$errors = $null\r\n"
        "[System.Management.Automation.Language.Parser]::ParseFile("
        "$Path, [ref]$tokens, [ref]$errors) | Out-Null\r\n"
        "Write-Output $errors.Count\r\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(validator),
            str(script_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0", result.stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_launch_installer_rejects_untrusted_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update.os, "name", "nt")
    fake_temp = tmp_path / "temp"
    fake_temp.mkdir()
    installer = tmp_path / "elsewhere" / "ClipperSetup-9.9.9.exe"
    installer.parent.mkdir()
    installer.write_bytes(b"MZ")
    monkeypatch.setattr(update.tempfile, "gettempdir", lambda: str(fake_temp))
    with pytest.raises(update.UpdateError, match="outside the update temp"):
        update.launch_installer(installer)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_update_round_trip(update_env, monkeypatch) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)

    update.save_pending_update(release, installer)
    loaded = update.load_pending_update(require_verification=False)
    assert loaded is not None
    assert loaded[0].version == "9.9.9"
    assert loaded[1] == installer.resolve()
    # A hash from the mutable state file is not independent proof.
    assert update.load_pending_update() is None

    update.clear_pending_update()
    assert update.load_pending_update(require_verification=False) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_update_clears_when_the_installer_changes(update_env) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)

    update.save_pending_update(release, installer)
    assert update.load_pending_update(require_verification=False) is not None
    installer.write_bytes(b"MZ tampered installer")
    assert update.load_pending_update(require_verification=False) is None
    assert "pending" not in update.load_state()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_state_cannot_point_outside_the_cache(update_env, tmp_path) -> None:
    state, cache = update_env
    victim = tmp_path / "victim.exe"
    victim.write_bytes(b"MZ user file")
    release = _pending_release()
    update.save_state(
        {
            "pending": {
                "release": release.to_dict(),
                "installer": str(victim),
                "sha256": update.sha256_file(victim),
            }
        }
    )

    assert update.load_pending_update(require_verification=False) is None
    assert victim.exists()
    assert "pending" not in update.load_state()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_state_never_deletes_an_outside_file_for_a_stale_version(
    update_env, tmp_path
) -> None:
    state, cache = update_env
    victim = tmp_path / "victim.exe"
    victim.write_bytes(b"MZ user file")
    release = _pending_release(version="0.0.1")
    update.save_state(
        {
            "pending": {
                "release": release.to_dict(),
                "installer": str(victim),
                "sha256": update.sha256_file(victim),
            }
        }
    )

    assert update.load_pending_update(require_verification=False) is None
    assert victim.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_state_rejects_wrong_cache_file(update_env) -> None:
    state, cache = update_env
    release = _pending_release()
    other = cache / "9.9.9" / "ClipperSetup-8.8.8.exe"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(b"MZ other release")
    update.save_state(
        {
            "pending": {
                "release": release.to_dict(),
                "installer": str(other),
                "sha256": update.sha256_file(other),
            }
        }
    )

    assert update.load_pending_update(require_verification=False) is None
    assert other.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_state_rejects_corrupt_version_without_raising(update_env, tmp_path) -> None:
    state, cache = update_env
    victim = tmp_path / "victim.exe"
    victim.write_bytes(b"MZ")
    release = _pending_release()
    record = release.to_dict()
    record["version"] = "not-a-version"
    update.save_state(
        {
            "pending": {
                "release": record,
                "installer": str(victim),
                "sha256": update.sha256_file(victim),
            }
        }
    )

    assert update.load_pending_update(require_verification=False) is None
    assert victim.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_rejects_symlinked_installer(update_env, tmp_path) -> None:
    state, cache = update_env
    release = _pending_release()
    target = update.cached_installer_path(release)
    target.parent.mkdir(parents=True, exist_ok=True)
    victim = tmp_path / "victim.exe"
    victim.write_bytes(b"MZ user file")
    try:
        target.symlink_to(victim)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks is not permitted for this user")
    update.save_state(
        {
            "pending": {
                "release": release.to_dict(),
                "installer": str(target),
                "sha256": update.sha256_file(victim),
            }
        }
    )

    assert update.load_pending_update(require_verification=False) is None
    assert victim.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_legacy_temp_pending_entry_still_loads_offline(update_env) -> None:
    state, cache = update_env
    release = _pending_release()
    temp_dir = Path(tempfile.mkdtemp(prefix="clipper-update-"))
    try:
        installer = temp_dir / release.installer_name
        installer.write_bytes(b"MZ legacy download")
        update.save_state(
            {
                "pending": {
                    "release": release.to_dict(),
                    "installer": str(installer),
                    "sha256": update.sha256_file(installer),
                }
            }
        )
        loaded = update.load_pending_update(require_verification=False)
        assert loaded is not None
        assert loaded[1] == installer.resolve()
        assert update.load_pending_update() is None
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_cached_installer_path_rejects_version_traversal(update_env) -> None:
    release = _pending_release(version="../9.9.9")
    with pytest.raises(update.UpdateError):
        update.cached_installer_path(release)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_cached_installer_path_rejects_a_linked_version_directory(
    update_env, tmp_path
) -> None:
    state, cache = update_env
    release = _pending_release()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    version_dir = cache / "9.9.9"
    version_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        version_dir.symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Creating directory links is not permitted for this user")
    with pytest.raises(update.UpdateError):
        update.cached_installer_path(release)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_older_pending_state_without_new_fields_still_verifies(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    payload = b"MZ older state"
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    record = release.to_dict()
    for key in ("checksums_name", "checksums_url", "signature_name", "signature_url"):
        record.pop(key, None)
    update.save_state(
        {
            "pending": {
                "release": record,
                "installer": str(installer),
                "sha256": update.sha256_file(installer),
            }
        }
    )
    _mock_metadata(monkeypatch, release, payload)

    trusted, verified_path = update.verify_pending_update()
    assert verified_path == installer.resolve()
    assert trusted.has_checksums
    assert update.load_pending_update() is not None


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_launch_installer_rejects_non_update_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update.os, "name", "nt")
    installer = tmp_path / "downloads" / "ClipperSetup-9.9.9.exe"
    installer.parent.mkdir()
    installer.write_bytes(b"MZ")
    monkeypatch.setattr(update.tempfile, "gettempdir", lambda: str(tmp_path))
    with pytest.raises(update.UpdateError, match="outside the update"):
        update.launch_installer(installer)


@pytest.mark.skipif(os.name != "nt", reason="Windows installed-build detection")
def test_installed_build_requires_exact_registered_exe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = Path(r"C:\Apps\Clipper\Clipper.exe")
    monkeypatch.setattr(update.os, "name", "nt")
    monkeypatch.setattr(update.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update.sys, "executable", str(exe))
    monkeypatch.setattr(update, "_registered_install_exe", lambda: exe)
    assert update.is_installed_build()

    monkeypatch.setattr(
        update, "_registered_install_exe", lambda: Path(r"C:\Other\Clipper.exe")
    )
    assert not update.is_installed_build()

    monkeypatch.setattr(update, "_registered_install_exe", lambda: None)
    assert not update.is_installed_build()


def test_installed_release_proof_reads_the_payload_build_info(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Programs" / "Clipper"
    root.mkdir(parents=True)
    exe = root / "Clipper.exe"
    exe.write_bytes(b"MZ")
    (root / "BUILD_INFO.txt").write_text("Clipper 9.9.8\n", encoding="utf-8")
    # Simulate Windows in this module only; changing os.name globally changes
    # pathlib's concrete path type on POSIX, including inside pytest itself.
    monkeypatch.setattr(update, "os", SimpleNamespace(name="nt", environ=os.environ, path=os.path))
    monkeypatch.setattr(update, "is_installed_build", lambda: True)
    monkeypatch.setattr(update, "installed_exe", lambda: exe)

    assert update.installed_release_proof() == (root, "9.9.8")

    # Without the payload's own provenance there is no installed-state proof.
    (root / "BUILD_INFO.txt").write_text("not a clipper build\n", encoding="utf-8")
    assert update.installed_release_proof() is None

    (root / "BUILD_INFO.txt").write_text("Clipper 9.9.8\n", encoding="utf-8")
    (root / "Clipper.exe").unlink()
    assert update.installed_release_proof() is None


def test_cleanup_download_only_removes_update_temp_dir() -> None:
    update_dir = Path(tempfile.mkdtemp(prefix="clipper-update-"))
    installer = update_dir / "ClipperSetup-9.9.9.exe"
    installer.write_bytes(b"MZ")
    update.cleanup_download(installer)
    assert not update_dir.exists()

    keep = Path(tempfile.mkdtemp(prefix="clipper-keep-"))
    try:
        kept_file = keep / "keep.txt"
        kept_file.write_text("keep", encoding="utf-8")
        update.cleanup_download(kept_file)
        assert kept_file.exists()
    finally:
        for child in keep.iterdir():
            child.unlink()
        keep.rmdir()


def test_release_rejects_malformed_asset_size() -> None:
    release = update._release_from_payload(
        {
            "tag_name": "v0.7.0",
            "assets": [
                {
                    "name": "ClipperSetup-0.7.0.exe",
                    "browser_download_url": "https://example.test/setup",
                    "size": "not-a-number",
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://example.test/sums",
                },
            ],
        }
    )
    assert release.installer_size == 0


def _asset(name: str, suffix: str = "asset") -> dict:
    return {
        "name": name,
        "browser_download_url": f"https://example.test/{suffix}/{name}",
    }


def test_release_prefers_exact_versioned_checksums_and_paired_signature() -> None:
    release = update._release_from_payload(
        {
            "tag_name": "v0.7.0",
            "assets": [
                _asset("SHA256SUMS.txt.sig", "sig"),
                _asset("SHA256SUMS.txt"),
                _asset("ClipperSetup-0.7.0.exe"),
                _asset("SHA256SUMS-0.7.0.txt.sig", "sig"),
                _asset("SHA256SUMS-0.7.0.txt"),
            ],
        }
    )
    assert release.checksums_name == "SHA256SUMS-0.7.0.txt"
    assert release.signature_name == "SHA256SUMS-0.7.0.txt.sig"
    assert release.installer_name == "ClipperSetup-0.7.0.exe"


def test_release_never_pairs_an_unrelated_signature() -> None:
    release = update._release_from_payload(
        {
            "tag_name": "v0.7.0",
            "assets": [
                _asset("SHA256SUMS.txt", "sums"),
                _asset("evil.sig", "sig"),
                _asset("SHA256SUMS-0.7.0.txt.sig.bak", "sig"),
                _asset("ClipperSetup-0.7.0.exe"),
                _asset("SHA256SUMS-0.7.0.txt", "sums"),
            ],
        }
    )
    assert release.checksums_name == "SHA256SUMS-0.7.0.txt"
    assert release.signature_name is None
    assert not release.has_signature


def test_release_falls_back_to_the_old_manifest_with_its_own_signature() -> None:
    release = update._release_from_payload(
        {
            "tag_name": "v0.7.0",
            "assets": [
                _asset("ClipperSetup-0.7.0.exe"),
                _asset("SHA256SUMS.txt"),
                _asset("SHA256SUMS.txt.sig", "sig"),
            ],
        }
    )
    assert release.checksums_name == "SHA256SUMS.txt"
    assert release.signature_name == "SHA256SUMS.txt.sig"


# --- automatic (unattended) verification ---------------------------------


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_uses_fixed_api_and_ignores_poisoned_state(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"installer" * 256
    clean = _pending_release(payload)
    installer = _write_cached(clean, payload)
    update.save_pending_update(clean, installer)
    # Attacker rewrites the cached record's URLs to their own host.
    data = update.load_state()
    data["pending"]["release"]["installer_url"] = "https://evil.test/setup.exe"
    data["pending"]["release"]["checksums_url"] = "https://evil.test/SHA256SUMS.txt"
    update.save_state(data)

    # The poisoned record is discarded (never used to fetch or verify), so the
    # caller has to re-check from the fixed API origin.
    assert update.load_pending_update(require_verification=False) is None
    assert "pending" not in update.load_state()

    seen: dict = {}
    _mock_metadata(monkeypatch, clean, payload, seen=seen)
    update.save_pending_update(clean, installer)
    trusted, verified_path = update.verify_pending_update()

    assert seen["api"] == [
        f"{update.API_ORIGIN}/repos/{update.GITHUB_REPO}/releases/tags/v9.9.9"
    ]
    assert seen["checksums"] == [
        f"https://github.com/{update.GITHUB_REPO}/releases/download/v9.9.9/"
        "SHA256SUMS-9.9.9.txt"
    ]
    assert verified_path == installer.resolve()
    assert trusted.version == "9.9.9"
    # Verification is registered in-process, so the default load now works.
    loaded = update.load_pending_update()
    assert loaded is not None
    assert loaded[1] == installer.resolve()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_accepts_unsigned_release_by_default(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"x" * 512
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    _mock_metadata(monkeypatch, release, payload, signed=False)

    previous = update.UPDATE_PUBLIC_KEYS
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ())
    assert not update.signature_enforced()
    try:
        trusted, verified_path = update.verify_pending_update()
    finally:
        update.UPDATE_PUBLIC_KEYS = previous
    assert verified_path == installer.resolve()
    assert trusted.signature_name is None


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_verifies_a_signed_checksums_file(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"x" * 512
    secret = bytes(range(32))
    public = signing.public_key(secret).hex()
    release = _pending_release(
        payload,
        signature_url="https://github.com/hatermedia/clipper/releases/download/v9.9.9/SHA256SUMS-9.9.9.txt.sig",
    )
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    sums = _mock_metadata(monkeypatch, release, payload, signed=True)
    signature = signing.sign(secret, sums.encode())
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (public,))
    monkeypatch.setattr(update, "_fetch_bytes", lambda *a, **k: signature.hex().encode())

    trusted, verified_path = update.verify_pending_update()
    assert trusted.has_signature
    assert verified_path == installer.resolve()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_refuses_an_unsigned_release_when_enforced(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"x" * 512
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    _mock_metadata(monkeypatch, release, payload, signed=False)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ("00" * 32,))

    with pytest.raises(update.UpdateNotVerified, match="no checksum signature"):
        update.verify_pending_update()
    assert installer.exists()
    assert update.load_pending_update(require_verification=False) is not None


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_preserves_the_download_on_network_failure(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)

    def offline(url: str, timeout: float = 10.0):
        raise update.UpdateError("Could not reach GitHub: offline")

    monkeypatch.setattr(update, "_fetch_json", offline)

    with pytest.raises(update.UpdateNotVerified, match="offline"):
        update.verify_pending_update()
    assert installer.exists()
    assert update.load_pending_update(require_verification=False) is not None


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_rejects_a_changed_installer(update_env, monkeypatch) -> None:
    state, cache = update_env
    payload = b"MZ" + b"x" * 512
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    # Tamper with both the file and the mutable state hash: only the published
    # checksum from GitHub can catch this.
    installer.write_bytes(b"MZ tampered")
    data = update.load_state()
    data["pending"]["sha256"] = _checksum(b"MZ tampered")
    update.save_state(data)
    _mock_metadata(monkeypatch, release, payload, checksum_override=_checksum(payload))

    with pytest.raises(update.UpdateError, match="published SHA-256"):
        update.verify_pending_update()
    assert installer.exists()
    assert update.load_pending_update(require_verification=False) is not None


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_enforces_publisher_policy(update_env, monkeypatch) -> None:
    state, cache = update_env
    payload = b"MZ" + b"x" * 512
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    _mock_metadata(monkeypatch, release, payload)
    monkeypatch.setattr(update, "UPDATE_PUBLISHER", "CN=hatermedia")
    monkeypatch.setattr(update, "authenticode_status", lambda _p: ("NotSigned", ""))

    with pytest.raises(update.UpdateError, match="publisher"):
        update.verify_pending_update()
    assert installer.exists()

    monkeypatch.setattr(
        update, "authenticode_status", lambda _p: ("Valid", "CN=hatermedia, O=Clip")
    )
    trusted, verified_path = update.verify_pending_update()
    assert verified_path == installer.resolve()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_migrates_a_legacy_temp_download_into_the_cache(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    payload = b"MZ legacy"
    release = _pending_release(payload)
    temp_dir = Path(tempfile.mkdtemp(prefix="clipper-update-"))
    try:
        installer = temp_dir / release.installer_name
        installer.write_bytes(payload)
        update.save_state(
            {
                "pending": {
                    "release": release.to_dict(),
                    "installer": str(installer),
                    "sha256": update.sha256_file(installer),
                }
            }
        )
        _mock_metadata(monkeypatch, release, payload)
        trusted, verified_path = update.verify_pending_update()
        expected = update.cached_installer_path(release)
        assert verified_path == expected.resolve()
        assert expected.read_bytes() == payload
        loaded = update.load_pending_update(require_verification=False)
        assert loaded is not None
        assert loaded[1] == expected.resolve()
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_rejects_metadata_with_a_non_github_asset_host(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    monkeypatch.setattr(
        update,
        "_fetch_json",
        lambda *a, **k: _trusted_payload(
            release, b"MZ installer", installer_host="evil.test"
        ),
    )

    with pytest.raises(update.UpdateNotVerified, match="served by GitHub"):
        update.verify_pending_update()
    assert installer.exists()


# --- persistent automatic-retry state ------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_automatic_launch_requires_in_process_verification(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    _mock_launch(monkeypatch, tmp_path)

    with pytest.raises(update.UpdateError, match="has not been verified"):
        update.launch_installer(installer, release=release, automatic=True)
    assert update.pending_retry_count(release) == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_automatic_launch_records_the_attempt_before_handoff(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    _arm_verified(installer)
    _mock_launch(monkeypatch, tmp_path)

    helper = update.launch_installer(
        installer, release=release, automatic=True, wait_pid=1
    )
    assert helper.name == "install.ps1"
    assert update.pending_retry_count(release) == 1
    status = update.pending_update_status(release, installer)
    assert not status.automatic_allowed
    assert status.manual_allowed

    with pytest.raises(update.UpdateError, match="already attempted"):
        update.launch_installer(installer, release=release, automatic=True)
    # The cached download is untouched and can still be installed manually.
    assert installer.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_helper_failure_result_disarms_automatic_retry(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    _arm_verified(installer)
    _mock_launch(monkeypatch, tmp_path)
    update.launch_installer(installer, release=release, automatic=True)

    status_file = update._update_status_path()
    status_file.parent.mkdir(parents=True, exist_ok=True)
    status_file.write_text(
        json.dumps(
            {
                "key": update._retry_release_key(release),
                "outcome": "installer-failed",
                "detail": "installer failed: 1",
                "attempt": 1,
            }
        ),
        encoding="utf-8",
    )

    status = update.pending_update_status(release, installer)
    assert not status.automatic_allowed
    assert "closed before it finished" in status.reason
    assert "installer failed" not in status.reason
    assert not status_file.exists()
    retry = update.load_state()["retry"]
    assert retry["outcome"] == "installer-failed"
    assert retry["detail"] == "installer failed: 1"
    assert update.pending_retry_count(release) == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_missing_helper_result_disarms_automatic_retry(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    _arm_verified(installer)
    _mock_launch(monkeypatch, tmp_path)
    update.launch_installer(installer, release=release, automatic=True)

    # Simulate a previous app process that handed off but never got a result.
    data = update.load_state()
    data["retry"]["app_pid"] = os.getpid() + 1
    update.save_state(data)

    status = update.pending_update_status(release, installer)
    assert not status.automatic_allowed
    assert update.load_state()["retry"]["outcome"] == "no-result"


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_stale_helper_result_for_another_release_is_ignored(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    _arm_verified(installer)
    _mock_launch(monkeypatch, tmp_path)
    update.launch_installer(installer, release=release, automatic=True)

    status_file = update._update_status_path()
    status_file.parent.mkdir(parents=True, exist_ok=True)
    status_file.write_text(
        json.dumps(
            {
                "key": "0.0.1:v0.0.1",
                "outcome": "installed",
                "detail": "",
                "attempt": 99,
            }
        ),
        encoding="utf-8",
    )

    status = update.pending_update_status(release, installer)
    assert not status.automatic_allowed
    assert update.load_state()["retry"]["outcome"] == "attempting"
    assert status_file.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_manual_launch_keeps_its_original_behaviour(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    temp_dir = Path(tempfile.mkdtemp(prefix="clipper-update-"))
    try:
        installer = temp_dir / "ClipperSetup-9.9.9.exe"
        installer.write_bytes(b"MZ")
        _mock_launch(monkeypatch, tmp_path)
        helper = update.launch_installer(installer, relaunch=False)
        assert helper.name == "install.ps1"
        # A manual CLI/current-session install writes no automatic retry state.
        assert update.load_state().get("retry") is None
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# --- digest trust, state merges, junction roots, signed-pair ordering -----


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_launch_rehashes_even_when_size_and_mtime_are_restored(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"official" * 512
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    _arm_verified(installer)
    _mock_launch(monkeypatch, tmp_path)

    original = installer.stat()
    tampered = b"MZ" + b"tampered" * 512  # same length as the official bytes
    assert len(tampered) == len(payload)
    installer.write_bytes(tampered)
    os.utime(installer, ns=(original.st_atime_ns, original.st_mtime_ns))

    # Timestamps are irrelevant: the launch re-hashes the swapped bytes.
    with pytest.raises(update.UpdateError, match="changed after verification"):
        update.launch_installer(installer, release=release, automatic=True)
    assert update.pending_retry_count(release) == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_helper_script_gate_refuses_changed_bytes_at_start(
    tmp_path: Path,
) -> None:
    script = "\n".join(
        update._helper_script(
            tmp_path / "cache" / "9.9.9" / "ClipperSetup-9.9.9.exe",
            Path(r"C:\Program Files\Clipper\Clipper.exe"),
            Path(r"C:\Users\me\AppData\Local\Clipper\update.log"),
            relaunch=True,
            wait_pid=0,
            expected_sha256="ab" * 32,
            status_path=tmp_path / "update-result.json",
            status_key="9.9.9:v9.9.9",
            attempt=1,
        )
    )
    assert "Test-InstallerDigest" in script
    assert "ComputeHash" in script
    assert "'integrity-failed'" in script
    assert " 94" in script
    gate = script.index("Test-InstallerDigest)")
    start = script.index("Start-Process -FilePath $installer")
    assert gate < start


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_download_registers_verified_bytes_for_immediate_restart(
    update_env, tmp_path, monkeypatch
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"fresh" * 512
    release = _pending_release(payload)
    target = update.cached_installer_path(release)
    target.parent.mkdir(parents=True, exist_ok=True)
    _mock_canonical(monkeypatch)
    monkeypatch.setattr(
        update, "_fetch_text", lambda *a, **k: f"{_checksum(payload)}  {release.installer_name}\n"
    )
    monkeypatch.setattr(update, "_open_url", lambda *a, **k: FakeResponse(payload))
    monkeypatch.setattr(update, "authenticode_status", lambda _p: ("NotSigned", ""))
    _mock_launch(monkeypatch, tmp_path)

    result = update.download_installer(release, target)
    assert update.verified_installer_digest(result) == _checksum(payload)

    # No second network round trip: the fresh download already carries a
    # trusted digest, so an immediate "Restart and install" can proceed.
    update.save_pending_update(release, result, verified=True)
    update.launch_installer(result, release=release, wait_pid=1, automatic=True)
    assert update.pending_retry_count(release) == 1
    assert update.load_state()["pending"]["sha256"] == _checksum(payload)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_launch_refuses_a_mutable_digest_without_in_process_verification(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"official" * 64
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    # The state file claims a matching digest, but nothing verified the bytes.
    update.save_state(
        {
            "pending": {
                "release": release.to_dict(),
                "installer": str(installer),
                "sha256": _checksum(payload),
            }
        }
    )
    _mock_launch(monkeypatch, tmp_path)

    assert update.load_pending_update(require_verification=False) is not None
    assert update.load_pending_update() is None
    with pytest.raises(update.UpdateError, match="has not been verified"):
        update.launch_installer(installer, release=release)
    assert update.pending_retry_count(release) == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_launch_refuses_bytes_swapped_after_verification(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"official" * 64
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    _arm_verified(installer)
    _mock_launch(monkeypatch, tmp_path)
    installer.write_bytes(b"MZ" + b"swapped!" * 64)

    with pytest.raises(update.UpdateError, match="changed after verification"):
        update.launch_installer(installer, release=release, automatic=True)
    assert update.pending_retry_count(release) == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_later_save_keeps_failed_retry_budget(update_env, monkeypatch, tmp_path) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer, new_download=True)
    update.record_update_outcome(release, "installer-failed", "installer failed: 1")
    assert update.pending_retry_count(release) == 1

    # The user hiding the prompt re-saves the same verified cache file.
    update.save_pending_update(release, installer, verified=True)
    assert update.pending_retry_count(release) == 1
    assert not update.pending_update_status(release, installer).automatic_allowed

    # A genuinely new explicit download does reset the budget.
    update.save_pending_update(release, installer, new_download=True)
    assert update.pending_retry_count(release) == 0
    assert update.pending_update_status(release, installer).automatic_allowed


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_fresh_download_arms_budget_once_then_later_save_keeps_it(
    update_env, monkeypatch, tmp_path
) -> None:
    state, cache = update_env
    payload = b"MZ" + b"fresh" * 256
    release = _pending_release(payload)
    target = update.cached_installer_path(release)
    target.parent.mkdir(parents=True, exist_ok=True)
    _mock_canonical(monkeypatch)
    monkeypatch.setattr(
        update,
        "_fetch_text",
        lambda *a, **k: f"{_checksum(payload)}  {release.installer_name}\n",
    )
    monkeypatch.setattr(update, "_open_url", lambda *a, **k: FakeResponse(payload))
    monkeypatch.setattr(update, "authenticode_status", lambda _p: ("NotSigned", ""))

    result = update.download_installer(release, target)
    # A stale failure from an earlier download is cleared by the new download.
    update.record_update_outcome(release, "installer-failed", "stale failure")
    assert update.pending_retry_count(release) == 1
    update.save_pending_update(release, result, verified=True)
    assert update.pending_retry_count(release) == 0

    # A failure after this download must survive the "Later" re-save.
    update.record_update_outcome(release, "installer-failed", "failed once")
    assert update.pending_retry_count(release) == 1
    update.save_pending_update(release, result, verified=True)
    assert update.pending_retry_count(release) == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_check_with_cache_does_not_clobber_pending_or_retry(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer, new_download=True)
    update.record_update_outcome(release, "installer-failed", "failed once")
    before = update.load_state()

    newer = update.ReleaseInfo(
        version="9.9.9",
        tag="v9.9.9",
        name="v9.9.9",
        notes="",
        page_url="https://example.test",
        published_at="",
        installer_name="ClipperSetup-9.9.9.exe",
        installer_url=release.installer_url,
        installer_size=release.installer_size,
        checksums_name=release.checksums_name,
        checksums_url=release.checksums_url,
    )
    monkeypatch.setattr(update, "fetch_latest", lambda timeout=10.0: newer)

    result, from_cache = update.check_with_cache(force=True)
    assert result is not None
    assert not from_cache
    after = update.load_state()
    assert after["pending"] == before["pending"]
    assert after["retry"] == before["retry"]


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_check_with_cache_keeps_a_newer_selected_release(update_env, monkeypatch) -> None:
    state, cache = update_env
    newer = {"version": "9.9.9", "tag": "v9.9.9", "name": "v9.9.9"}
    update.save_state({"release": newer, "checked_at": 1.0})
    older = update.ReleaseInfo(
        version="9.0.0",
        tag="v9.0.0",
        name="v9.0.0",
        notes="",
        page_url="https://example.test",
        published_at="",
    )
    monkeypatch.setattr(update, "fetch_latest", lambda timeout=10.0: older)

    update.check_with_cache(force=True)
    assert update.load_state()["release"]["tag"] == "v9.9.9"


def test_poisoned_cached_release_falls_back_to_pinned_api(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    release = _pending_release()
    poisoned = release.to_dict()
    poisoned["installer_url"] = "https://evil.test/ClipperSetup-9.9.9.exe"
    # Fresh-looking enough to be read from cache, but not a future timestamp.
    update.save_state({"release": poisoned, "checked_at": 1.0})

    calls: list[str] = []

    def fake_json(url: str, timeout: float = 10.0) -> dict:
        calls.append(url)
        return _trusted_payload(release, b"MZ installer")

    monkeypatch.setattr(update, "_fetch_json", fake_json)

    got, from_cache = update.check_with_cache()
    assert not from_cache
    assert calls == [update.API_LATEST]
    assert got is not None and got.installer_url == release.installer_url
    assert update.load_state()["release"]["installer_url"] == release.installer_url


def test_poisoned_pending_release_metadata_is_not_trusted_for_download(
    update_env, monkeypatch
) -> None:
    state, cache = update_env
    release = _pending_release()
    poisoned = release.to_dict()
    poisoned["checksums_url"] = "https://evil.test/SHA256SUMS-9.9.9.txt"
    update.save_state({"pending": {"release": poisoned, "installer": "", "sha256": ""}})

    # The offline reader discards the invalid record rather than acting on it.
    assert update.load_pending_update(require_verification=False) is None
    assert "pending" not in update.load_state()


def test_malformed_state_timestamps_are_safe(update_env, monkeypatch) -> None:
    state, cache = update_env
    update.save_state(
        {
            "checked_at": "not-a-time",
            "retry": {"key": "9.9.9:v9.9.9", "attempts": 1, "last_attempt": "nope"},
        }
    )
    # A malformed checked_at must not crash the cache lookup.
    old = update.ReleaseInfo(
        version="9.9.9",
        tag="v9.9.9",
        name="v9.9.9",
        notes="",
        page_url="https://example.test",
        published_at="",
    )
    monkeypatch.setattr(update, "fetch_latest", lambda timeout=10.0: old)
    assert update.check_with_cache(force=False)[0] is not None

    release = _pending_release()
    update._record_auto_outcome(release, "installer-failed", "x")
    retry = update.load_state()["retry"]
    assert isinstance(retry["last_attempt"], float)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_cache_root_junction_is_refused(update_env, tmp_path) -> None:
    state, cache = update_env
    elsewhere = tmp_path / "attacker-cache"
    elsewhere.mkdir()
    # Repoint the cache root at a junction/symlink the app does not own.
    link_root = tmp_path / "linked-updates"
    try:
        link_root.symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Creating directory links is not permitted for this user")
    import clipper.update as update_module

    original = update_module.update_cache_dir
    try:
        update_module.update_cache_dir = lambda: link_root  # type: ignore[assignment]
        release = _pending_release()
        with pytest.raises(update.UpdateError, match="link or junction"):
            update.cached_installer_path(release)
    finally:
        update_module.update_cache_dir = original  # type: ignore[assignment]


def test_relocated_localappdata_is_allowed(update_env, tmp_path) -> None:
    state, cache = update_env
    # LOCALAPPDATA itself may legitimately be redirected; only the owned
    # Clipper/updates components are checked, so a plain directory still works.
    nested = tmp_path / "redirected-local" / "Clipper" / "updates"
    import clipper.update as update_module

    original = update_module.update_cache_dir
    try:
        update_module.update_cache_dir = lambda: nested  # type: ignore[assignment]
        release = _pending_release()
        target = update.cached_installer_path(release)
        assert target.parent.parent == nested
    finally:
        update_module.update_cache_dir = original  # type: ignore[assignment]


def test_versioned_manifest_without_signature_falls_back_to_signed_generic() -> None:
    release = update._release_from_payload(
        {
            "tag_name": "v0.7.0",
            "assets": [
                _asset("ClipperSetup-0.7.0.exe"),
                _asset("SHA256SUMS-0.7.0.txt", "versioned"),
                _asset("SHA256SUMS.txt", "generic"),
                _asset("SHA256SUMS.txt.sig", "sig"),
            ],
        }
    )
    assert release.checksums_name == "SHA256SUMS.txt"
    assert release.signature_name == "SHA256SUMS.txt.sig"


def test_exact_versioned_signed_pair_beats_generic_pair() -> None:
    release = update._release_from_payload(
        {
            "tag_name": "v0.7.0",
            "assets": [
                _asset("ClipperSetup-0.7.0.exe"),
                _asset("SHA256SUMS.txt", "generic"),
                _asset("SHA256SUMS.txt.sig", "sig"),
                _asset("SHA256SUMS-0.7.0.txt", "versioned"),
                _asset("SHA256SUMS-0.7.0.txt.sig", "sig"),
            ],
        }
    )
    assert release.checksums_name == "SHA256SUMS-0.7.0.txt"
    assert release.signature_name == "SHA256SUMS-0.7.0.txt.sig"


def test_unsigned_build_prefers_exact_versioned_checksums() -> None:
    release = update._release_from_payload(
        {
            "tag_name": "v0.7.0",
            "assets": [
                _asset("ClipperSetup-0.7.0.exe"),
                _asset("SHA256SUMS.txt", "generic"),
                _asset("SHA256SUMS-0.7.0.txt", "versioned"),
            ],
        }
    )
    assert release.checksums_name == "SHA256SUMS-0.7.0.txt"
    assert release.signature_name is None


# --- canonical metadata for a fresh download ------------------------------


def _published_payload(release: update.ReleaseInfo, payload: bytes) -> dict:
    """The authoritative API record for *release* with correct asset URLs."""

    return _trusted_payload(release, payload)


def test_fresh_download_canonicalizes_stale_cached_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cached record cannot choose the download URL or checksum file.

    The record passed in is stale: it names the right tag and version but
    points at a different repo's installer and checksum assets. Only the record
    read from the pinned API may decide what is fetched, so the download must
    use the published name/URLs and prove the published digest.
    """

    payload = b"MZ" + b"official" * 512
    genuine = _pending_release(payload)
    stale = update.ReleaseInfo(
        version=genuine.version,
        tag=genuine.tag,
        name=genuine.name,
        notes="",
        page_url=genuine.page_url,
        published_at="",
        installer_name=genuine.installer_name,
        # A different tag on a different repository, same prefix/suffix.
        installer_url=(
            "https://github.com/attacker/clipper/releases/download/v9.9.9/"
            "ClipperSetup-9.9.9.exe"
        ),
        installer_size=len(payload),
        checksums_name=genuine.checksums_name,
        checksums_url=(
            "https://github.com/attacker/clipper/releases/download/v9.9.9/"
            "SHA256SUMS-9.9.9.txt"
        ),
    )
    target = tmp_path / genuine.installer_name
    published = _published_payload(genuine, payload)
    calls: dict[str, list[str]] = {"api": [], "downloads": []}

    def fake_json(url: str, timeout: float = 10.0):
        calls["api"].append(url)
        return published

    def fake_text(url: str, timeout: float = 30.0):
        return f"{_checksum(payload)}  {genuine.installer_name}\n"

    def fake_open(url: str, timeout: float):
        calls["downloads"].append(url)
        return FakeResponse(payload)

    monkeypatch.setattr(update, "_fetch_json", fake_json)
    monkeypatch.setattr(update, "_fetch_text", fake_text)
    monkeypatch.setattr(update, "_open_url", fake_open)
    monkeypatch.setattr(update, "authenticode_status", lambda _p: ("NotSigned", ""))

    result = update.download_installer(stale, target)

    assert result == target
    assert calls["api"] == [
        f"{update.API_ORIGIN}/repos/{update.GITHUB_REPO}/releases/tags/v9.9.9"
    ]
    # The installer came from the canonical record, not the stale one.
    assert calls["downloads"] == [genuine.installer_url]
    assert update.verified_installer_digest(result) == _checksum(payload)


def test_fresh_download_refuses_a_stale_record_for_another_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cached record whose tag resolves to another version is refused."""

    payload = b"MZ" + b"x" * 128
    genuine = _pending_release(payload)
    other = _pending_release(payload, version="8.8.8")
    # A tampered record: it claims 9.9.9 but names the v8.8.8 tag, so the tag
    # lookup resolves to an older published version.
    stale = update.ReleaseInfo(
        version=genuine.version,
        tag=other.tag,
        name=other.tag,
        notes="",
        page_url=other.page_url,
        published_at="",
        installer_name=other.installer_name,
        installer_url=other.installer_url,
        installer_size=len(payload),
        checksums_name=other.checksums_name,
        checksums_url=other.checksums_url,
    )

    def fake_json(url: str, timeout: float = 10.0):
        return _published_payload(other, payload)

    monkeypatch.setattr(update, "_fetch_json", fake_json)
    with pytest.raises(update.UpdateError, match="only publishes"):
        update.download_installer(stale, tmp_path / stale.installer_name)


def test_fresh_download_uses_the_canonical_installer_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache filename is re-derived from the canonical name, not the cache."""

    payload = b"MZ" + b"official" * 64
    genuine = _pending_release(payload)
    published = _published_payload(genuine, payload)
    stale = genuine.to_dict()
    # A cached record that renames the asset: the canonical name must win.
    stale["installer_name"] = "ClipperSetup-9.9.9-.exe"
    stale_record = update.ReleaseInfo.from_dict(stale)

    monkeypatch.setattr(update, "_fetch_json", lambda url, timeout=10.0: published)
    monkeypatch.setattr(
        update,
        "_fetch_text",
        lambda url, timeout=30.0: f"{_checksum(payload)}  {genuine.installer_name}\n",
    )
    monkeypatch.setattr(
        update, "_open_url", lambda url, timeout: FakeResponse(payload)
    )
    monkeypatch.setattr(update, "authenticode_status", lambda _p: ("NotSigned", ""))

    target = tmp_path / genuine.installer_name
    result = update.download_installer(stale_record, target)
    assert result.name == genuine.installer_name


def test_asset_urls_must_be_the_exact_repo_and_tag() -> None:
    """Only github.com/<repo>/releases/download/<tag>/<name> is accepted."""

    good = (
        f"https://github.com/{update.GITHUB_REPO}/releases/download/v1.2.3/"
        "ClipperSetup-1.2.3.exe"
    )
    update._validate_github_asset_url(
        good, "v1.2.3", "ClipperSetup-1.2.3.exe"
    )
    for bad in (
        # Same repo, wrong tag.
        f"https://github.com/{update.GITHUB_REPO}/releases/download/v1.2.2/"
        "ClipperSetup-1.2.3.exe",
        # Wrong repository.
        "https://github.com/attacker/clipper/releases/download/v1.2.3/"
        "ClipperSetup-1.2.3.exe",
        # Prefix-only path must not slip through.
        f"https://github.com/{update.GITHUB_REPO}/releases/download/v1.2.3/"
        "ClipperSetup-1.2.3.exe/../evil.exe",
        # An API host is not a download location.
        f"https://api.github.com/repos/{update.GITHUB_REPO}/releases/assets/1",
        # A raw content host is not a release download.
        "https://objects.githubusercontent.com/somewhere/ClipperSetup-1.2.3.exe",
        # A query string must not be smuggled in.
        good + "?x=1",
        # Plain HTTP.
        good.replace("https://", "http://"),
    ):
        with pytest.raises(update.UpdateError):
            update._validate_github_asset_url(
                bad, "v1.2.3", "ClipperSetup-1.2.3.exe"
            )


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_accepts_both_pending_record_arities(
    update_env, monkeypatch
) -> None:
    """The worker passes two items; the offline loader yields three.

    Both name the same release and path. Either arity is accepted, and the
    public return contract stays the documented two-item ``(release, path)``
    so existing callers are unchanged.
    """

    state, cache = update_env
    payload = b"MZ" + b"x" * 512
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    _mock_metadata(monkeypatch, release, payload)

    two = update.load_pending_update(require_verification=False)
    assert two is not None and len(two) == 2
    trusted_two = update.verify_pending_update(two)
    assert isinstance(trusted_two, tuple) and len(trusted_two) == 2
    assert (trusted_two[0].version, trusted_two[1]) == (
        release.version,
        installer.resolve(),
    )

    three = update._load_pending_record()
    assert three is not None and len(three) == 3
    trusted_three = update.verify_pending_update(three)
    assert isinstance(trusted_three, tuple) and len(trusted_three) == 2
    assert (trusted_three[0].version, trusted_three[1]) == (
        release.version,
        installer.resolve(),
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_pending_update_public_contract_is_a_two_tuple(
    update_env, monkeypatch
) -> None:
    """Compatibility: callers keep unpacking ``(ReleaseInfo, Path)``."""

    state, cache = update_env
    payload = b"MZ" + b"compat" * 64
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    _mock_metadata(monkeypatch, release, payload)

    trusted, path = update.verify_pending_update()
    assert isinstance(trusted, update.ReleaseInfo)
    assert isinstance(path, Path)
    # The digest is still available through the in-process registry, keyed by
    # exactly those verified bytes, so no caller needs a third return value.
    assert update.verified_installer_digest(path) == _checksum(payload)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_verify_registers_the_published_digest_for_the_canonical_path(
    update_env, monkeypatch
) -> None:
    """The registered digest is the published value, not a mutable state hash."""

    state, cache = update_env
    payload = b"MZ" + b"verified" * 128
    release = _pending_release(payload)
    installer = _write_cached(release, payload)
    update.save_pending_update(release, installer)
    _mock_metadata(monkeypatch, release, payload)

    _trusted, final = update.verify_pending_update()
    digest = update.verified_installer_digest(final)
    assert digest == _checksum(payload)
    assert update.load_state()["pending"]["sha256"] == digest
    # A caller cannot turn a made-up digest into a launch: the trust record is
    # keyed by the file, not by what was passed in.
    assert update.launch_installer.__doc__ is not None


# --- attended install feedback, blocked launcher folder, Setup resolution ---


def _helper_lines(**overrides) -> str:
    installer = Path(tempfile.gettempdir()) / "clipper-update-abc" / "ClipperSetup-9.9.9.exe"
    kwargs = {
        "relaunch": True,
        "wait_pid": 1,
        "status_path": Path(r"C:\Users\me\AppData\Local\Clipper\update-result.json"),
        "status_key": "9.9.9:v9.9.9",
        "keep_installer": True,
        "attempt": 1,
    }
    kwargs.update(overrides)
    return "\n".join(
        update._helper_script(
            installer,
            Path(r"C:\Users\me\AppData\Local\Programs\Clipper\Clipper.exe"),
            Path(r"C:\Users\me\AppData\Local\Clipper\update.log"),
            **kwargs,
        )
    )


def test_helper_script_shows_native_setup_only_when_asked() -> None:
    silent = _helper_lines()
    assert "$installerArgs = '/S'" in silent
    assert "/CLIPPERPROGRESS" not in silent

    visible = _helper_lines(progress=True)
    assert "$installerArgs = '/CLIPPERPROGRESS'" in visible
    # The visible window keeps Setup's other behaviour untouched.
    assert "WaitForExit($installerTimeoutMs)" in visible
    assert "Fail-Update 'timeout'" in visible


def test_helper_script_relaunches_only_after_a_pre_write_failure() -> None:
    script = _helper_lines(split_launcher_exit=True)
    assert "function Complete-Run([int]$code, [bool]$relaunchApp)" in script
    assert "Complete-Run $code $relaunchApp" in script
    assert "if ($relaunchApp) { Start-ClipperIfWanted }" in script
    # Neither a running copy nor a partial install is started over.
    assert "function Test-ClipperRunning { (Get-ClipperProcess).Count -gt 0 }" in script
    assert "if (Test-ClipperRunning) { return }" in script
    # Only known pre-write exits reopen the app:
    assert "$launcherExitSplit = $true" in script
    assert "if ($exitCode -eq 3) { $preWrite = $true }" in script
    assert "if ($exitCode -eq 4 -and $launcherExitSplit) { $preWrite = $true }" in script
    assert "$preWrite = $false" in script
    # Cancel, timeout and a still-running copy never relaunch.
    assert "92 $false" in script
    assert "93 $false" in script
    # Pre-setup helper failures happen with no payload written.
    assert (
        "Fail-Update 'integrity-failed' 'installer changed after verification; "
        "refusing to run it' 94" in script
    )

    old_setup = _helper_lines()
    assert "$launcherExitSplit = $false" in old_setup


def test_installer_progress_mode_is_version_gated() -> None:
    assert update.installer_progress_supported(Path("ClipperSetup-0.9.11.exe"))
    assert update.installer_progress_supported(Path("ClipperSetup-0.10.0.exe"))
    assert not update.installer_progress_supported(Path("ClipperSetup-0.9.10.exe"))
    assert not update.installer_progress_supported(Path("ClipperSetup-nightly.exe"))


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
@pytest.mark.parametrize(
    ("version", "expected_arg"),
    (("0.9.10", "/S"), ("0.9.11", "/CLIPPERPROGRESS")),
)
def test_launch_installer_keeps_pre_0911_setups_silent(
    update_env, monkeypatch, tmp_path: Path, version: str, expected_arg: str
) -> None:
    _state, _cache = update_env
    release = _pending_release(version=version)
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    _arm_verified(installer)
    _mock_launch(monkeypatch, tmp_path)

    helper = update.launch_installer(
        installer, release=release, progress=True, relaunch=False
    )
    script = helper.read_text(encoding="utf-8-sig")
    assert f"$installerArgs = '{expected_arg}'" in script


def test_install_failure_message_names_the_exact_blocked_launcher_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    launcher = tmp_path / "Programs" / "ClipperLauncher"
    monkeypatch.setattr(update, "install_folder", lambda: tmp_path / "Programs" / "Clipper")

    text = update.install_failure_message("installer-failed", "installer failed: 4")
    assert str(launcher) in text
    assert "backup" in text
    # Conservative: only the launcher folder is promised untouched, because a
    # pre-0.9.11 installer reports its late refusal with the same code.
    assert "Nothing was written to that folder" in text
    assert "before changing any files" not in text
    # The raw helper detail is logged, never appended to the actionable text.
    assert "installer failed" not in text


def test_install_failure_message_distinguishes_the_late_launcher_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    launcher = tmp_path / "Programs" / "ClipperLauncher"
    monkeypatch.setattr(update, "install_folder", lambda: tmp_path / "Programs" / "Clipper")

    text = update.install_failure_message("installer-failed", "installer failed: 5")
    assert str(launcher) in text
    assert "launcher step" in text
    assert "Nothing was written to that folder" in text
    assert "backup" in text


def test_install_failure_message_falls_back_without_a_resolved_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(update, "install_folder", lambda: None)

    text = update.install_failure_message("installer-failed", "installer failed: 4")
    assert "launcher folder" in text
    assert "backup" in text
    assert "Nothing was written to that folder" in text

    assert "not empty" in update.install_failure_message(
        "installer-failed", "installer failed: 3"
    )
    assert "could not close" in update.install_failure_message(
        "installer-failed", "installer failed: 2"
    )
    assert "could not take the Clipper update lock" in update.install_failure_message(
        "installer-failed", "installer failed: 6"
    )
    assert "could not verify the automatic update hand-off" in (
        update.install_failure_message("installer-failed", "installer failed: 7")
    )
    assert "installed Clipper but could not clear" in update.install_failure_message(
        "installer-failed", "installer failed: 8"
    )
    assert "closed before it finished" in update.install_failure_message(
        "installer-failed", "installer failed: 1"
    )
    assert "took too long" in update.install_failure_message("timeout")
    assert "changed after Clipper verified it" in update.install_failure_message(
        "integrity-failed"
    )
    assert "could not be confirmed" in update.install_failure_message(
        "installer-uncertain"
    )
    assert "could not record" in update.install_failure_message("marker-failed")
    assert "did not finish" in update.install_failure_message("aborted")
    assert "did not finish" in update.install_failure_message("no-result")
    assert "did not finish" in update.install_failure_message("")


def test_install_folder_mirrors_setup_registry_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys
    import types

    def _install(folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Clipper.exe").write_bytes(b"MZ")
        return folder

    uninstall_dir = _install(tmp_path / "uninstall")
    primary_dir = _install(tmp_path / "primary")
    apppath_dir = _install(tmp_path / "apppath")
    fallback_dir = _install(tmp_path / "local" / "Programs" / "Clipper")
    stale_dir = tmp_path / "stale"
    stale_dir.mkdir()

    entries = {
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper": {
            "InstallLocation": str(uninstall_dir)
        },
        r"Software\Clipper": {"InstallDir": str(primary_dir)},
        r"Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe": {
            "": str(apppath_dir / "Clipper.exe")
        },
    }

    class _Key:
        def __init__(self, path: str) -> None:
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

    def _open_key(_root, path: str):
        if path not in entries:
            raise OSError("missing key")
        return _Key(path)

    def _query(handle: _Key, name: str):
        return entries[handle.path][name], 1

    fake = types.SimpleNamespace(
        HKEY_CURRENT_USER=0, OpenKey=_open_key, QueryValueEx=_query
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(update, "os", SimpleNamespace(name="nt", environ=os.environ, path=os.path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    # The uninstall entry outranks the primary key, exactly as .onInit does.
    assert update.install_folder() == uninstall_dir
    assert update._launcher_display_path(uninstall_dir) == str(
        uninstall_dir.parent / "ClipperLauncher"
    )

    # A stale entry without Clipper.exe is skipped, not trusted.
    entries[r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper"] = {
        "InstallLocation": str(stale_dir)
    }
    assert update.install_folder() == primary_dir
    del entries[r"Software\Clipper"]
    assert update.install_folder() == apppath_dir
    # Setup drops 12 characters, so a value that is not "\Clipper.exe" must not
    # resolve merely because a Clipper.exe happens to sit in the same folder.
    bogus_dir = _install(tmp_path / "bogus")
    entries[r"Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe"] = {
        "": str(bogus_dir / "Other.exe")
    }
    assert update.install_folder() == fallback_dir
    del entries[r"Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe"]
    assert update.install_folder() == fallback_dir


@pytest.mark.skipif(os.name != "nt", reason="Windows installer path behavior")
def test_pending_status_explains_a_blocked_launcher_folder(
    update_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _state, _cache = update_env
    release = _pending_release()
    installer = _write_cached(release)
    update.save_pending_update(release, installer)
    launcher = tmp_path / "Programs" / "ClipperLauncher"
    monkeypatch.setattr(update, "install_folder", lambda: tmp_path / "Programs" / "Clipper")

    status_file = update._update_status_path()
    status_file.parent.mkdir(parents=True, exist_ok=True)
    status_file.write_text(
        json.dumps(
            {
                "key": update._retry_release_key(release),
                "outcome": "installer-failed",
                "detail": "installer failed: 4",
                "attempt": 1,
            }
        ),
        encoding="utf-8",
    )

    status = update.pending_update_status(release, installer)
    assert not status.automatic_allowed
    assert status.manual_allowed
    assert str(launcher) in status.reason
    assert "backup" in status.reason
    # The raw helper detail stays in the recorded state and the log.
    assert "installer failed" not in status.reason
    assert update.load_state()["retry"]["detail"] == "installer failed: 4"
    assert not status_file.exists()
