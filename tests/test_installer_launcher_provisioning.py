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


def test_launcher_folder_is_computed_at_runtime() -> None:
    nsi = _nsi()
    # The launcher lives beside the install root, computed from $INSTDIR at
    # install time, never a build-machine path baked by the build script.
    assert "${GetParent} \"$INSTDIR\" $R2" in nsi
    assert 'StrCpy $StableDir "$R2\\${STABLE_LAUNCHER_SUBDIR}"' in nsi
    assert "STABLE_LAUNCHER_SUBDIR" in nsi
    # The onedir bundle is installed with File /r so its _internal runtime is
    # included. A flat CopyFiles "*.*" silently drops it.
    assert 'SetOutPath "$StableDir"' in nsi
    assert 'File /r "${STABLE_LAUNCHER_DIR_SRC}\\*.*"' in nsi
    assert 'CopyFiles /SILENT "$INSTDIR\\_launcher_stage' not in nsi


def test_launcher_target_is_proven_before_any_write() -> None:
    nsi = _nsi()
    # The sibling target is decided before the app is closed and before any
    # payload write. A reparse point or a foreign non-empty folder is refused,
    # so Setup cannot write through it or clean it later.
    check_at = nsi.index("Function CheckLauncherTarget")
    call_at = nsi.index("Call CheckLauncherTarget")
    close_at = nsi.index("Call CloseClipper")
    payload_at = nsi.index('File /r "desktop-dist\\Clipper\\*.*"')
    assert check_at < call_at < close_at < payload_at
    assert '!insertmacro TestReparsePoint "$StableDir" cltlink' in nsi
    assert '!insertmacro TestLauncherOwned "$StableDir" cltown' in nsi
    assert "launcher_target_refused" in nsi
    # The marker set is the three files this build ships, not a bare exe name.
    assert 'IfFileExists "${PATH}\\ClipperLauncher.build.json"' in nsi
    # A re-check right before writing closes the check/write gap.
    assert '!insertmacro TestReparsePoint "$StableDir" launcherrelink' in nsi
    assert "launcher_link_refused" in nsi


def test_launcher_cleanup_never_follows_links_or_removes_the_root() -> None:
    nsi = _nsi()
    # Known files and the bundle tree only; the tree is removed with the
    # reparse-safe walker, and the folder itself only when empty.
    assert "Call DeleteTreeSafe" in nsi
    assert 'Push "$StableDir\\_internal"' in nsi
    assert 'RMDir /r "$StableDir' not in nsi
    assert 'RMDir "$StableDir"' in nsi
    # No wholesale deletion of the install or of the parent folder.
    assert 'RMDir /r "$INSTDIR"' not in nsi
    assert 'RMDir /r "$R2"' not in nsi


def test_build_script_does_not_bake_a_build_path() -> None:
    script = (PACKAGING / "build_installer.ps1").read_text(encoding="utf-8")
    # The launcher directory must not be derived from $Release.
    assert '$RootKey = Join-Path $Release' not in script
    # The default transaction root must use the environment variable form; the
    # bare $LOCALAPPDATA would expand to a broken empty-root path.
    assert "'$LOCALAPPDATA\\Clipper'" in script
    assert '"$LOCALAPPDATA\\Clipper"' not in script


def test_shortcuts_point_at_the_stable_entry() -> None:
    nsi = _nsi()
    assert 'CreateShortCut "$SMPROGRAMS\\Clipper.lnk" "$StableDir\\ClipperLauncher.exe" "route"' in nsi
    assert 'CreateShortCut "$DESKTOP\\Clipper.lnk" "$StableDir\\ClipperLauncher.exe" "route"' in nsi
    # First-run uses the same stable entry once it is provisioned.
    assert '!define MUI_FINISHPAGE_RUN "$StableDir\\ClipperLauncher.exe"' in nsi
    assert '!define MUI_FINISHPAGE_RUN_PARAMETERS "route"' in nsi


def test_config_carries_paths_not_keys() -> None:
    """Trusted keys must be pinned in the binary, never supplied by config.

    A per-user writable launcher.json must not be able to introduce a key that
    vouches for an arbitrary backup. Recovery may be *requested* by the build,
    but the launcher still forces it off unless the binary pins a key.
    """

    nsi = _nsi()
    assert '"install_dir"' in nsi
    assert '"transaction_root"' in nsi
    assert '"exe_name"' in nsi
    # Keys are never written to the mutable config.
    assert '"public_keys"' not in nsi
    # The recovery switch is emitted only for an explicit build-time request and
    # sits under its define; it cannot add trust on its own.
    assert '!ifdef RECOVERY_ENABLED' in nsi
    assert '"recovery_enabled": true' in nsi
    # The runtime install path is expanded and JSON-escaped.
    assert '${StrRep} $R1 "$INSTDIR" "\\" "\\\\"' in nsi
    assert '"install_dir": "$R1"' in nsi
    assert '"transaction_root": "$R4"' in nsi


def test_uninstaller_removes_only_the_launcher_folder() -> None:
    nsi = _nsi()
    assert 'Delete "$StableDir\\launcher.json"' in nsi
    assert 'Delete "$StableDir\\ClipperLauncher.exe"' in nsi
    assert 'Delete "$StableDir\\ClipperLauncher.build.json"' in nsi
    # The bundle tree is removed with the reparse-safe walker, never a bare
    # recursive RMDir that would follow a junction.
    assert "Call un.DeleteTreeSafe" in nsi
    assert 'RMDir /r "$StableDir' not in nsi
    assert 'RMDir /r "$INSTDIR"' not in nsi
    # A link or a folder without all three markers is left untouched.
    assert '!insertmacro TestReparsePoint "$StableDir" unlauncherlink' in nsi
    assert '!insertmacro TestLauncherOwned "$StableDir" unlauncherown' in nsi
    # And the uninstaller recomputes the same runtime path.
    assert "${un.GetParent} \"$INSTDIR\" $R2" in nsi


def test_app_paths_keeps_pointing_at_the_app() -> None:
    nsi = _nsi()
    # App Paths must stay on the real executable; the launcher is a shortcut
    # target, not the canonical exe for other programs.
    assert 'WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\Clipper.exe" "" "$INSTDIR\\${APPEXE}"' in nsi


def test_build_script_passes_launcher_defines_and_gates() -> None:
    script = (PACKAGING / "build_installer.ps1").read_text(encoding="utf-8")
    for token in (
        "STABLE_LAUNCHER_DIR",
        "STABLE_LAUNCHER_DIR_SRC",
        "TRANSACTION_ROOT",
        "RECOVERY_ENABLED",
    ):
        assert token in script, token
    # Compact-enabled sources must ship the runner and opt-in recovery, and the
    # bundle must prove its exact pinned keys from build metadata.
    assert "COMPACT_UPDATES is enabled" in script
    assert "Assert-LauncherBundle" in script
    assert "ClipperLauncher.build.json" in script
    assert "pinned_public_keys" in script
    assert "requires a pinned release key" in script
    # Opt-in only.
    assert "[string]$StableLauncherSource = \"\"" in script


def test_launcher_build_metadata_is_hash_and_key_complete() -> None:
    script = (PACKAGING / "launcher" / "build_launcher.ps1").read_text(encoding="utf-8")
    assert "ClipperLauncher.build.json" in script
    assert "pinned_public_keys" in script
    assert "Get-FileHash" in script
    assert "sha256" in script
    # A bundle without its own runtime is refused at build time.
    assert "has no _internal runtime folder" in script
    assert "_internal folder is empty" in script


def test_build_script_rejects_incomplete_or_mismatched_bundles() -> None:
    script = (PACKAGING / "build_installer.ps1").read_text(encoding="utf-8")
    # Metadata, exact key equality, per-file hashes, and no unlisted riders.
    assert "Assert-LauncherBundle" in script
    assert "pinned_public_keys" in script
    assert "Get-FileHash" in script
    assert "unlisted file(s)" in script
    assert "does not match its build metadata" in script
    assert "reparse point" in script
    # Compact sources cannot skip the runner or the recovery opt-in.
    assert "must provision the stable launcher" in script
    assert "-EnableRecovery is required" in script


@pytest.mark.skipif(
    not (Path.home() / "tools" / "nsis" / "nsis-3.11" / "makensis.exe").is_file(),
    reason="NSIS toolchain not present",
)
def test_installer_compiles_with_the_launcher(tmp_path: Path) -> None:
    """Real NSIS compile against a synthetic payload. Nothing is installed.

    Builds its own disposable payload from this checkout's clipper.nsi, so the
    assertion covers the code in this tree (not an external helper).
    """

    work = tmp_path / "build"
    dist = work / "packaging" / "desktop-dist" / "Clipper"

    def write(rel: str, data: bytes) -> None:
        path = dist / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    write("Clipper.exe", b"MZ" + b"\0" * 64)
    write("README.txt", b"Clipper 0.0.0 - Windows x64\n")
    write("BUILD_INFO.txt", b"Clipper 0.0.0\nCommit: synthetic\n")
    write("close_clipper.ps1", b"# close\n")
    write("THIRD_PARTY_NOTICES.txt", b"notices\n")
    write("FFMPEG_NOTICE.txt", b"ffmpeg\n")
    write("COPYING.GPLv3.txt", b"gpl\n")
    write("LICENSE", b"mit\n")
    write("licenses/Apache-2.0.txt", b"apache\n")
    write("licenses/MPL-2.0.txt", b"mpl\n")
    write("bin/ffmpeg.exe", b"MZ" + b"\0" * 32)
    write("bin/ffprobe.exe", b"MZ" + b"\0" * 32)
    write("_internal/clipper/__init__.py", b"# pkg\n")
    write("_internal/clipper/assets/models/base.en/model.bin", b"model")

    pkg = work / "packaging"
    pkg.mkdir(parents=True, exist_ok=True)
    for name in ("clipper.nsi", "icon.ico", "close_clipper.ps1"):
        shutil.copy2(PACKAGING / name, pkg / name)
    (pkg / "release").mkdir(parents=True, exist_ok=True)

    # A realistic onedir launcher: the exe plus its own runtime subfolder. The
    # installer must copy both; a flat copy would omit the underscore folder.
    stable = work / "launcher" / "ClipperLauncher"
    (stable / "_internal").mkdir(parents=True)
    (stable / "ClipperLauncher.exe").write_bytes(b"MZ" + b"\0" * 64)
    (stable / "_internal" / "python313.dll").write_bytes(b"MZ" + b"\0" * 64)
    (stable / "_internal" / "base_library.zip").write_bytes(b"PK" + b"\0" * 64)

    makensis = Path.home() / "tools" / "nsis" / "nsis-3.11" / "makensis.exe"
    args = [
        str(makensis),
        "/V2",
        "/DVERSION=0.0.0",
        "/DVI_VERSION=0.0.0.0",
        "/DSTABLE_LAUNCHER_SUBDIR=ClipperLauncher",
        f"/DSTABLE_LAUNCHER_DIR_SRC={stable}",
        "/DTRANSACTION_ROOT=$LOCALAPPDATA\\Clipper",
        "/DRECOVERY_ENABLED=true",
        "clipper.nsi",
    ]
    proc = subprocess.run(args, cwd=str(pkg), capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout[-2000:], proc.stderr[-2000:])
    setup = pkg / "release" / "ClipperSetup-0.0.0.exe"
    assert setup.is_file()
    # Sanity: compressed installer is present and non-trivial. The synthetic
    # payload compresses far below a real build, so this is a floor, not a size
    # claim about released artifacts.
    assert setup.stat().st_size > 100_000
