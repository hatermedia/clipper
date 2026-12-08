"""Tests pinning the installer provisioning contract for the stable launcher.

Source-level assertions, plus one real NSIS compile of a synthetic payload. No
installer is run and no host state is written; the compiled .exe is disposable.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
NSI = PACKAGING / "clipper.nsi"


def _nsi() -> str:
    return NSI.read_text(encoding="utf-8")


def test_launcher_provisioning_is_opt_in() -> None:
    nsi = _nsi()
    assert "!ifdef STABLE_LAUNCHER_DIR" in nsi
    # The default branch keeps the payload shortcut, so an ordinary build is
    # unchanged.
    assert 'CreateShortCut "$SMPROGRAMS\\Clipper.lnk" "$INSTDIR\\${APPEXE}"' in nsi


def test_launcher_folder_is_outside_the_payload_tree() -> None:
    nsi = _nsi()
    # The stable folder is its own define, not a subfolder of $INSTDIR.
    assert "${STABLE_LAUNCHER_DIR}" in nsi
    # It is staged inside $INSTDIR only temporarily, then moved out.
    assert "_launcher_stage" in nsi
    assert 'CopyFiles /SILENT "$INSTDIR\\_launcher_stage\\*.*" "${STABLE_LAUNCHER_DIR}"' in nsi
    assert 'RMDir /r "$INSTDIR\\_launcher_stage"' in nsi


def test_shortcuts_point_at_the_stable_entry() -> None:
    nsi = _nsi()
    assert 'CreateShortCut "$SMPROGRAMS\\Clipper.lnk" "${STABLE_LAUNCHER_DIR}\\ClipperLauncher.exe" "route"' in nsi
    assert 'CreateShortCut "$DESKTOP\\Clipper.lnk" "${STABLE_LAUNCHER_DIR}\\ClipperLauncher.exe" "route"' in nsi


def test_config_is_written_from_provisioned_values() -> None:
    nsi = _nsi()
    for field in ("install_dir", "transaction_root", "recovery_enabled", "public_keys", "exe_name"):
        assert f'"{field}"' in nsi, field
    # The install path is expanded at install time and JSON-escaped, so it is a
    # runtime variable, not a compile-time define.
    assert '${StrRep} $R1 "$INSTDIR" "\\" "\\\\"' in nsi
    assert '"install_dir": "$R1"' in nsi
    assert '"${TRANSACTION_ROOT}"' in nsi
    assert "${RECOVERY_ENABLED}" in nsi
    assert "${PUBLIC_KEYS_JSON}" in nsi


def test_uninstaller_removes_only_the_launcher_folder() -> None:
    nsi = _nsi()
    assert 'Delete "${STABLE_LAUNCHER_DIR}\\launcher.json"' in nsi
    assert 'Delete "${STABLE_LAUNCHER_DIR}\\ClipperLauncher.exe"' in nsi
    # The launcher's own runtime is removed, but never the whole install tree.
    assert 'RMDir /r "${STABLE_LAUNCHER_DIR}\\_internal"' in nsi
    assert 'RMDir /r "$INSTDIR"' not in nsi


def test_app_paths_keeps_pointing_at_the_app() -> None:
    nsi = _nsi()
    # App Paths must stay on the real executable; the launcher is a shortcut
    # target, not the canonical exe for other programs.
    assert 'WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\Clipper.exe" "" "$INSTDIR\\${APPEXE}"' in nsi


def test_build_script_passes_launcher_defines() -> None:
    script = (PACKAGING / "build_installer.ps1").read_text(encoding="utf-8")
    for token in (
        "STABLE_LAUNCHER_DIR",
        "STABLE_LAUNCHER_DIR_SRC",
        "TRANSACTION_ROOT",
        "RECOVERY_ENABLED",
        "PUBLIC_KEYS_JSON",
    ):
        assert token in script, token
    # Opt-in only.
    assert "[string]$StableLauncherSource = \"\"" in script


@pytest.mark.skipif(
    not (Path.home() / "tools" / "nsis" / "nsis-3.11" / "makensis.exe").is_file(),
    reason="NSIS toolchain not present",
)
def test_installer_compiles_with_the_launcher(tmp_path: Path) -> None:
    """Real NSIS compile against a synthetic payload. Nothing is installed."""

    import importlib.util

    helper = Path(
        r"C:\Users\ADMIN\AppData\Local\Temp\opencode\update-size-analysis\nsis_launcher_compile.py"
    )
    if not helper.is_file():
        pytest.skip("NSIS compile helper not available")

    spec = importlib.util.spec_from_file_location("nsis_compile", helper)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    report = module.main()
    try:
        assert report["makensis_exit"] == 0, report["stderr_tail"]
        assert report["setup_created"] is True
        assert report["setup_bytes"] > 1_000_000
    finally:
        work = Path(r"C:\Users\ADMIN\AppData\Local\Temp\opencode\nsis-launcher-check")
        shutil.rmtree(work, ignore_errors=True)
