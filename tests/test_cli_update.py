"""CLI `clipper update` handoff: the release and digest must survive detach.

The desktop app hands the detached helper a release-bound, re-hashed installer.
The CLI used to call ``launch_installer`` with no release, which dropped the
release digest at the handoff and left the installer unbound. These tests pin
the fixed contract without any live network or installer run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clipper import cli, update


def _release(version: str = "9.9.9") -> update.ReleaseInfo:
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
        installer_url=f"{base}/ClipperSetup-{version}.exe",
        installer_size=10,
        checksums_name=f"SHA256SUMS-{version}.txt",
        checksums_url=f"{base}/SHA256SUMS-{version}.txt",
    )


@pytest.fixture()
def win32(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli.sys, "platform", "win32")


def _installed_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, digest: str = "a" * 64
) -> tuple[update.ReleaseInfo, Path]:
    """Patch the update module so `--install --yes` reaches the handoff."""

    release = _release()
    installer = tmp_path / release.installer_name
    installer.write_bytes(b"MZ installer")

    monkeypatch.setattr(update, "check_for_update", lambda *a, **k: release)
    monkeypatch.setattr(
        update, "download_installer", lambda *a, **k: installer
    )
    monkeypatch.setattr(
        update, "verified_installer_digest", lambda path: digest
    )
    return release, installer


def test_cli_install_binds_the_release_at_the_detached_handoff(
    win32, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    release, installer = _installed_download(monkeypatch, tmp_path)
    calls: list[dict] = []

    def fake_launch(path, **kwargs):
        calls.append({"path": Path(path), **kwargs})
        return tmp_path / "install.ps1"

    monkeypatch.setattr(update, "launch_installer", fake_launch)

    code = cli._run_update(["--install", "--yes"])
    assert code == 0
    assert len(calls) == 1
    call = calls[0]
    # The verified release is passed, and no caller-supplied digest is trusted.
    assert call["release"] is release
    assert call["path"] == installer
    assert "digest" not in call and "sha256" not in call


def test_cli_install_reports_the_final_verified_digest(
    win32, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    _installed_download(monkeypatch, tmp_path, digest="b" * 64)
    monkeypatch.setattr(
        update, "launch_installer", lambda *a, **k: tmp_path / "install.ps1"
    )

    assert cli._run_update(["--install", "--yes"]) == 0
    out = capsys.readouterr().out
    assert f"SHA-256: {'b' * 64}" in out


def test_cli_install_refuses_to_hand_off_without_a_verified_digest(
    win32, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    _installed_download(monkeypatch, tmp_path, digest="")
    launched: list = []
    monkeypatch.setattr(
        update, "launch_installer", lambda *a, **k: launched.append(a)
    )

    assert cli._run_update(["--install", "--yes"]) == 1
    assert launched == []
    err = capsys.readouterr().err
    assert "no verified digest" in err


def test_cli_json_check_is_unchanged(win32, monkeypatch, capsys) -> None:
    release = _release()
    monkeypatch.setattr(update, "check_for_update", lambda *a, **k: release)

    assert cli._run_update(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["update"] is True
    assert payload["version"] == release.version


def test_cli_up_to_date_is_unchanged(win32, monkeypatch, capsys) -> None:
    monkeypatch.setattr(update, "check_for_update", lambda *a, **k: None)

    assert cli._run_update([]) == 0
    assert "up to date" in capsys.readouterr().out
