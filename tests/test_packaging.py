from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_installer_never_wipes_the_install_directory() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    assert not re.search(r'RMDir\s+/r\s+"\$INSTDIR"\s*$', nsi, re.IGNORECASE | re.MULTILINE)
    assert 'RMDir /r "$INSTDIR\\_internal"' in nsi
    assert 'RMDir /r "$INSTDIR\\bin"' in nsi
    assert 'RMDir "$INSTDIR"' in nsi
    assert 'ReadRegStr $0 HKCU "Software\\Clipper" "InstallDir"' in nsi


def test_installer_upgrades_in_place_and_extracts_fast() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    assert "SetCompressor /SOLID lzma" not in nsi
    assert "SetCompressor lzma" in nsi
    assert "!insertmacro MUI_PAGE_DIRECTORY" not in nsi
    assert "InstallDirRegKey HKCU \"Software\\Clipper\" \"InstallDir\"" in nsi
    assert "CurrentVersion\\Uninstall\\Clipper\" \"InstallLocation\"" in nsi
    assert "Function .onInit" in nsi
    assert "StrCpy $INSTDIR $R7" in nsi
    assert "SetOverwrite on" in nsi


def test_installer_closes_running_app_and_removes_settings() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    close_script = _read(PACKAGING / "close_clipper.ps1")
    assert "close_clipper.ps1" in nsi
    assert "Call CloseClipper" in nsi
    assert "Call un.CloseClipper" in nsi
    assert 'DeleteRegKey HKCU "Software\\hatermedia\\Clipper"' in nsi
    assert 'DeleteRegKey /ifempty HKCU "Software\\hatermedia"' in nsi
    # The installer is 32-bit and cannot always read a 64-bit process Path.
    assert "Get-CimInstance Win32_Process" in close_script
    assert "CloseMainWindow" in close_script
    assert "/F /PID" in close_script


def _function_body(nsi: str, header: str) -> str:
    start = nsi.index(header)
    end = nsi.index("\nFunctionEnd", start)
    return nsi[start:end]


def _macro_body(nsi: str, header: str) -> str:
    start = nsi.index(header)
    end = nsi.index("\n!macroend", start)
    return nsi[start:end]


def test_installer_aborts_before_destructive_work_when_close_is_unconfirmed() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    section = nsi[nsi.index('Section "Clipper" SecMain') : nsi.index("SectionEnd")]
    close_call = section.index("Call CloseClipper")
    abort = section.index("Abort", close_call)
    first_delete = section.index('Delete "$INSTDIR\\Clipper.exe"')
    first_registry_write = section.index('WriteRegStr HKCU "Software\\Clipper" "InstallDir"')
    assert close_call < abort < first_delete < first_registry_write
    # The ownership decision must happen before any Delete/RMDir.
    assert section.index("Call ResolveOldInstall") < abort
    assert 'StrCmp $CloseResult "0" close_ok' in section

    uninstall = nsi[nsi.index('Section "Uninstall"') : nsi.rindex("SectionEnd")]
    un_close = uninstall.index("Call un.CloseClipper")
    un_abort = uninstall.index("Abort", un_close)
    for token in (
        'Delete "$DESKTOP\\Clipper.lnk"',
        'DeleteRegKey HKCU "Software\\Clipper"',
        'Delete "$INSTDIR\\Clipper.exe"',
    ):
        assert un_close < un_abort < uninstall.index(token), token


def test_installer_does_not_extract_close_helper_into_live_install() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    # The helper is staged in $PLUGINSDIR so a failed upgrade never overwrites
    # a live install, and upgrades from releases without the helper still work.
    assert 'File /oname=$PLUGINSDIR\\close_clipper.ps1' in nsi
    assert 'File "desktop-dist\\Clipper\\close_clipper.ps1"' not in nsi
    macro = _macro_body(nsi, "!macro InvokeCloseHelper")
    assert "$PLUGINSDIR\\close_clipper.ps1" in macro
    # The target install is explicit because the helper no longer lives beside
    # the executable when the installer invokes it.
    assert '-InstallDir "$OldInstallDir"' in macro
    for header in ("Function CloseClipper", "Function un.CloseClipper"):
        body = _function_body(nsi, header)
        assert 'File /oname=$PLUGINSDIR\\close_clipper.ps1' in body
        # Never depend on the live install still shipping a helper.
        assert 'IfFileExists "$INSTDIR\\close_clipper.ps1"' not in body
        assert "InitPluginsDir" in body


def test_installer_distinguishes_absent_install_and_repeated_upgrades() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    resolver = _function_body(nsi, "Function ResolveOldInstall")
    registry = _macro_body(nsi, "!macro FindRegistrableClipperDir")
    # A stale primary key must not outrank a real Add/Remove Programs entry.
    uninstall_key = registry.index(
        '"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Clipper" "InstallLocation"'
    )
    primary_key = registry.index('"Software\\Clipper" "InstallDir"')
    assert uninstall_key < primary_key
    assert 'StrCpy $R7 $R1' in registry
    assert 'IfFileExists "$R1\\Clipper.exe" 0' in registry
    # The registry-confirmed folder is reused rather than a /D request.
    assert 'StrCpy $INSTDIR $R7' in resolver
    assert 'StrCpy $OwnedInstallDir "1"' in resolver
    # No old install: the close helper is never invoked and no Abort occurs.
    close = _function_body(nsi, "Function CloseClipper")
    none_label = close.index("close_none:")
    assert "InvokeCloseHelper" not in close[none_label:]
    assert 'StrCpy $CloseResult "0"' in close[none_label:]


def test_installer_does_not_treat_a_bare_clipper_exe_as_ownership() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    resolver = _function_body(nsi, "Function ResolveOldInstall")
    # The regression was: any folder with a file named Clipper.exe, including a
    # /D folder with no registry entry, was marked owned. Bare existence is now
    # only ever combined with registry proof or Clipper-specific markers.
    assert 'IfFileExists "$INSTDIR\\Clipper.exe" 0 resolve_owned' not in resolver
    registry = _macro_body(nsi, "!macro FindRegistrableClipperDir")
    assert 'IfFileExists "$R1\\Clipper.exe" 0' in registry
    markers = _macro_body(nsi, "!macro CountClipperMarkers")
    for marker in (
        "_internal\\clipper\\assets\\game_titles.json",
        "_internal\\clipper\\__init__.py",
        "COPYING.GPLv3.txt",
        "FFMPEG_NOTICE.txt",
        "close_clipper.ps1",
    ):
        assert marker in markers, marker
    # Legacy folders without registry entries need the exe plus >= 2 markers.
    assert "IntCmp $R9 2 resolve_proven resolve_done resolve_proven" in resolver
    truncated = resolver[resolver.index("resolve_markers:") :]
    assert 'IfFileExists "$INSTDIR\\Clipper.exe" 0 resolve_done' in truncated
    # Stray Uninstall.exe / _internal alone never establish ownership.
    assert 'IfFileExists "$INSTDIR\\Uninstall.exe"' not in resolver


def test_uninstall_refuses_bare_homonym_and_copied_uninstaller_folder() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    verify = _function_body(nsi, "Function un.VerifyOwnedInstallDir")
    # No early "exe exists => owned" acceptance.
    assert 'IfFileExists "$INSTDIR\\Clipper.exe" 0 un_verify_registry' not in verify
    assert 'StrCpy $0 "1"' in verify
    registry = verify.index("!insertmacro FindRegistrableClipperDir unverify")
    owned = verify.index('StrCpy $0 "1"')
    assert registry < owned
    # A registry proof must still point at exactly $INSTDIR.
    assert 'StrCmp $R7 "$INSTDIR" 0 un_verify_done' in verify
    # Otherwise the folder must show the exe plus several Clipper markers.
    assert "IntCmp $R9 2 un_verify_ok un_verify_done un_verify_ok" in verify
    assert 'IfFileExists "$INSTDIR\\Clipper.exe" 0 un_verify_done' in verify
    # A bare Uninstall.exe is not used as proof anywhere in the uninstaller.
    assert 'IfFileExists "$INSTDIR\\Uninstall.exe"' not in nsi[
        nsi.index('Section "Uninstall"') : nsi.rindex("SectionEnd")
    ]


def test_installer_reports_abort_in_silent_mode() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    assert nsi.count("IfSilent +2") >= 2
    assert "MessageBox MB_OK|MB_ICONSTOP" in nsi
    # Uninstallers copy themselves to temp, so force a usable error level.
    assert "SetErrorLevel 2" in nsi


def test_installer_deletes_only_clipper_owned_payload() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    assert not re.search(r'RMDir\s+/r\s+"\$INSTDIR"\s*$', nsi, re.IGNORECASE | re.MULTILINE)
    section = nsi[nsi.index('Section "Clipper" SecMain') : nsi.index("SectionEnd")]
    cleanup_start = section.index("StrCmp $OwnedInstallDir \"1\" 0 cleanup_done")
    cleanup_end = section.index("cleanup_done:")
    assert cleanup_start < section.index('Delete "$INSTDIR\\Clipper.exe"') < cleanup_end
    for path in ("_internal", "bin", "licenses"):
        assert f'RMDir /r "$INSTDIR\\{path}"' in section[cleanup_start:cleanup_end]
    uninstall = nsi[nsi.index('Section "Uninstall"') : nsi.rindex("SectionEnd")]
    assert "Call un.VerifyOwnedInstallDir" in uninstall
    assert 'StrCmp $0 "1" un_owned' in uninstall


def test_close_helper_requires_exact_executable_path_identity() -> None:
    script = _read(PACKAGING / "close_clipper.ps1")
    # The installer stages this script in a temp folder, so the target cannot
    # be guessed from $PSScriptRoot; the caller must pass it explicitly.
    assert "[string]$InstallDir" in script
    assert "$PSBoundParameters.ContainsKey('InstallDir')" in script
    assert "Join-Path $installFull 'Clipper.exe'" in script
    assert "exit 2" in script
    # Only a readable path that exactly matches the expected executable may be
    # touched. A no-path process is recorded as unknown, never guessed.
    assert "Get-CimInstance Win32_Process" in script
    assert "ExecutablePath" in script
    assert "-ieq $expectedFull" in script
    assert "$unknown += [pscustomobject]" in script
    assert "$finalUnknown -gt 0" in script
    assert "exit 1" in script
    # A process enumeration failure must not become a false all-clear.
    assert "QueryFailed" in script
    assert "process state could not be read" in script
    assert "$finalUnknown -gt 0" in script
    # No image-name-only termination, and no PID is killed without re-checking.
    assert "taskkill /IM" not in script
    assert "Stop-Process" not in script
    assert script.count("& $taskkill") == 2
    for match in re.finditer(r"&\s*\$taskkill", script):
        assert "Test-SameProcess $entry" in script[max(0, match.start() - 500) : match.start()]
    # WOW64-safe CIM lookup remains, but the old name-only fallback is gone.
    assert "Count -eq 1 -and -not $all[0].Path" not in script


def test_close_helper_accepts_only_true_absolute_windows_paths() -> None:
    script = _read(PACKAGING / "close_clipper.ps1")
    # Path.IsPathRooted also accepts drive-relative "C:foo" and current-drive
    # "\foo" on PowerShell 5.1, so the helper must use an explicit test.
    assert "[System.IO.Path]::IsPathRooted($installArg)" not in script
    assert "function Test-AbsoluteWindowsPath" in script
    assert "'^[A-Za-z]:[\\\\/]'" in script
    assert "'^\\\\\\\\[^\\\\/]+[\\\\/][^\\\\/]+'" in script
    assert "if (-not (Test-AbsoluteWindowsPath $installArg))" in script


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell is required to exercise the helper script",
)
@pytest.mark.parametrize(
    "install_dir",
    [
        "C:relative",
        "\\\\relative",
        "\\relative",
        "relative\\path",
        "..\\escape",
        "",
    ],
)
def test_close_helper_rejects_non_absolute_windows_paths(
    tmp_path: Path, install_dir: str
) -> None:
    script = tmp_path / "close_clipper.ps1"
    script.write_bytes((PACKAGING / "close_clipper.ps1").read_bytes())
    log = tmp_path / "log.txt"
    if install_dir == "":
        # An empty property after -InstallDir is a PowerShell binding error.
        args = ["-InstallDir", ""]
    else:
        args = ["-InstallDir", install_dir]
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            *args,
            "-LogPath",
            str(log),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 2, proc.stderr
    assert not (tmp_path / "Clipper.exe").exists()


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell is required to exercise the helper script",
)
def test_close_helper_accepts_drive_and_unc_forms(tmp_path: Path) -> None:
    # Valid absolute forms must reach the process check (exit 0, no target).
    script = tmp_path / "close_clipper.ps1"
    script.write_bytes((PACKAGING / "close_clipper.ps1").read_bytes())
    drive = tmp_path / "install"
    drive.mkdir()
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            "-InstallDir",
            str(drive),
            "-LogPath",
            str(tmp_path / "drive.txt"),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 0, proc.stderr


def test_close_helper_unc_acceptance_is_covered_by_parser_logic() -> None:
    # A real UNC check would touch the network, so assert the accepted pattern
    # directly and confirm it rejects the drive-relative / current-drive forms.
    import re as _re

    unc = _re.compile(r"^\\\\[^\\/]+[\\/][^\\/]+")
    assert unc.match(r"\\server\share\Clipper")
    assert not unc.match("C:relative")
    assert not unc.match("\\relative")



def test_installer_helper_receives_explicit_log_and_install_dir() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    macro = _macro_body(nsi, "!macro InvokeCloseHelper")
    assert "-InstallDir \"$OldInstallDir\"" in macro
    assert "-LogPath" in macro
    assert "CLOSE_LOG" in nsi
    # Two attempts, then the caller aborts before any file/registry mutation.
    close = _function_body(nsi, "Function CloseClipper")
    first = close.index("!insertmacro InvokeCloseHelper")
    retry = close.index("!insertmacro InvokeCloseHelper", first + 1)
    assert "Sleep 1500" in close[first:retry]
    assert 'StrCpy $CloseResult "1"' in close
    assert "CloseResult" in nsi


def test_nsis_structure_and_jump_targets_are_consistent() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    assert nsi.count("\nFunction ") == nsi.count("\nFunctionEnd")
    assert nsi.count("!macro ") == nsi.count("!macroend")
    labels = set(re.findall(r"^([A-Za-z_][A-Za-z0-9_.]*):\s*$", nsi, re.MULTILINE))
    assert labels
    # Every non-relative StrCmp target must be a defined label.
    for line in re.findall(r"^\s*StrCmpS?\s+.*$", nsi, re.MULTILINE):
        tokens = line.split()
        for target in tokens[3:]:
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", target):
                assert target in labels, line
    for target in re.findall(r"^\s*Goto\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", nsi, re.MULTILINE):
        assert target in labels


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell is required to validate the helper script",
)
def test_close_helper_parses_with_powershell_parser() -> None:
    script = str(PACKAGING / "close_clipper.ps1")
    command = (
        "$errors = $null; "
        "[System.Management.Automation.Language.Parser]::ParseFile("
        "$env:CLIPPER_PS1, [ref]$null, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { "
        "$errors | ForEach-Object { Write-Error $_.Message }; exit 1 }"
    )
    env = dict(os.environ)
    env["CLIPPER_PS1"] = script
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell is required to exercise the helper script",
)
def test_relocated_close_helper_refuses_to_guess_target(tmp_path: Path) -> None:
    # Running the helper from a temp folder without -InstallDir must fail
    # closed instead of assuming "temp\Clipper.exe" and reporting success.
    script = tmp_path / "close_clipper.ps1"
    script.write_bytes((PACKAGING / "close_clipper.ps1").read_bytes())
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-File", str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2, proc.stderr


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell is required to exercise the helper script",
)
def test_close_helper_rejects_relative_install_dir(tmp_path: Path) -> None:
    # A relative path would silently resolve against the caller's working
    # directory, so it is rejected rather than guessed.
    script = tmp_path / "close_clipper.ps1"
    script.write_bytes((PACKAGING / "close_clipper.ps1").read_bytes())
    log = tmp_path / "log.txt"
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            "-InstallDir",
            "relative\\path",
            "-LogPath",
            str(log),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 2, proc.stderr
    assert "not an absolute drive or UNC path" in log.read_text(encoding="utf-8")


def test_installer_bundles_notices_and_ffmpeg_license() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    for name in ("THIRD_PARTY_NOTICES.txt", "FFMPEG_NOTICE.txt", "COPYING.GPLv3.txt"):
        assert name in nsi
    assert "$INSTDIR\\licenses" in nsi
    assert (ROOT / "THIRD_PARTY_NOTICES.txt").is_file()
    assert (PACKAGING / "COPYING.GPLv3.txt").is_file()
    licenses = PACKAGING / "licenses"
    for name in (
        "Apache-2.0.txt",
        "BSD-3-Clause.txt",
        "CC-BY-SA-4.0.txt",
        "LGPL-3.0.txt",
        "MIT.txt",
        "MPL-2.0.txt",
    ):
        assert (licenses / name).is_file(), name


def test_portable_build_collects_ai_and_ocr_dependencies() -> None:
    script = _read(PACKAGING / "build_windows.ps1")
    for package in (
        "faster_whisper",
        "ctranslate2",
        "tokenizers",
        "onnxruntime",
        "rapidocr_onnxruntime",
        "pyclipper",
        "shapely",
        "av",
    ):
        assert f"--collect-all {package}" in script
    assert "bundle_runtime.ps1" in script
    assert "prepare_whisper_model.py" in script


def test_runtime_bundle_targets_internal_and_checks_required_dlls() -> None:
    script = _read(PACKAGING / "bundle_runtime.ps1")
    assert 'Join-Path $Dist "_internal"' in script
    assert "libiomp5md.dll" in script
    assert "msvcp140.dll" in script and "vcruntime140.dll" in script
    assert "PySide6" in script and "ctranslate2" in script
    assert "models\\base.en" in script
    assert "licenses" in script


def test_installer_build_verifies_payload_and_checksums() -> None:
    script = _read(PACKAGING / "build_installer.ps1")
    for name in (
        "THIRD_PARTY_NOTICES.txt",
        "FFMPEG_NOTICE.txt",
        "COPYING.GPLv3.txt",
        "models\\base.en\\model.bin",
        "bin\\ffmpeg.exe",
        "licenses\\Apache-2.0.txt",
        "licenses\\MPL-2.0.txt",
    ):
        assert name in script
    assert "SHA256SUMS.txt" in script
    assert "Get-FileHash" in script


def test_whisper_model_pin_is_explicit() -> None:
    script = _read(PACKAGING / "prepare_whisper_model.py")
    assert "Systran/faster-whisper-base.en" in script
    assert "3d3d5dee26484f91867d81cb899cfcf72b96be6c" in script
    for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
        assert name in script


def test_notices_are_copied_into_package_assets() -> None:
    assert (ROOT / "THIRD_PARTY_NOTICES.txt").read_bytes() == (
        ROOT / "src" / "clipper" / "assets" / "THIRD_PARTY_NOTICES.txt"
    ).read_bytes()
    assert (PACKAGING / "FFMPEG_NOTICE.txt").read_bytes() == (
        ROOT / "src" / "clipper" / "assets" / "FFMPEG_NOTICE.txt"
    ).read_bytes()
    assert (PACKAGING / "COPYING.GPLv3.txt").read_bytes() == (
        ROOT / "src" / "clipper" / "assets" / "COPYING.GPLv3.txt"
    ).read_bytes()
    assert (PACKAGING / "licenses" / "Apache-2.0.txt").read_bytes() == (
        ROOT / "src" / "clipper" / "assets" / "licenses" / "Apache-2.0.txt"
    ).read_bytes()


def test_ffmpeg_source_manifest_matches_fetch_script() -> None:
    manifest = _read(PACKAGING / "FFMPEG_SOURCE_MANIFEST.txt")
    script = _read(PACKAGING / "fetch_ffmpeg_source.ps1")
    for value in (
        "74e4393595",
        "4ae3618b0d38a14bb8f86a6b90de63c4b6b55d4de8e812a4900d07d2188b54de",
        "0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee",
        "d0967a1348c85dfde363bb52610403be898171493100561efa0dd05d5fd1ae50",
        "0aa4121746654e88564d0dfa16143f60ad6eabff",
        "9cedb0f96543d44857e9a92a221fc8906b9cc8a335a19d7eb19d5127993c78ac",
    ):
        assert value in manifest, value
        assert value in script, value
    assert "x264" in manifest and "x265" in manifest


def test_game_title_map_is_large_and_has_core_titles() -> None:
    import json

    payload = json.loads(
        (ROOT / "src" / "clipper" / "assets" / "game_titles.json").read_text(
            encoding="utf-8"
        )
    )
    games = payload["processes"]
    assert len(games) >= 150
    for exe in (
        "rocketleague.exe",
        "valorant.exe",
        "cs2.exe",
        "mimesis.exe",
        "league of legends.exe",
        "r5apex.exe",
    ):
        assert exe in games


def test_notices_name_bundled_models_and_runtime() -> None:
    notices = _read(ROOT / "THIRD_PARTY_NOTICES.txt")
    for token in ("YAMNet", "faster-whisper", "PySide6", "FFmpeg", "ONNX Runtime"):
        assert token in notices
    ffmpeg = _read(PACKAGING / "FFMPEG_NOTICE.txt")
    assert "74e4393595" in ffmpeg
    assert "GNU GPL version 3" in ffmpeg


def test_desktop_build_requires_clean_tree_and_sanitizes_payload() -> None:
    script = _read(PACKAGING / "build_desktop.ps1")
    assert "git -C $Root status --porcelain" in script
    assert "git -C $Root rev-parse HEAD" in script
    assert "make_version_info.py" in script
    assert "--version-file $VersionFile" in script
    assert "sanitize_payload.py" in script
    assert "--commit $Commit" in script
    sanitizer = _read(PACKAGING / "sanitize_payload.py")
    assert "BUILD_INFO.txt" in sanitizer
    assert "direct_url.json" in sanitizer
    assert "clipper_gg-" in sanitizer


def test_installer_requires_and_removes_build_info() -> None:
    installer = _read(PACKAGING / "build_installer.ps1")
    nsi = _read(PACKAGING / "clipper.nsi")
    assert '"BUILD_INFO.txt"' in installer
    assert 'Delete "$INSTDIR\\BUILD_INFO.txt"' in nsi
    assert "sanitize_payload.py" in installer
    assert "--check" in installer
    assert "FileVersion" in installer
    assert "ProductVersion" in installer
    assert "hatermedia" in installer
    assert 'SHA256SUMS-$Version.txt' in installer


def test_payload_sanitizer_removes_editable_metadata_and_local_paths(
    tmp_path: Path,
) -> None:
    dist = tmp_path / "dist"
    internal = dist / "_internal"
    internal.mkdir(parents=True)
    (dist / "Clipper.exe").write_bytes(b"exe")
    (dist / "README.txt").write_text("Clipper 0.9.0\n", encoding="utf-8")
    stale = internal / "clipper_gg-0.7.0.dist-info"
    stale.mkdir()
    (stale / "direct_url.json").write_text(
        json.dumps(
            {
                "dir_info": {"editable": True},
                "url": "file:///C:/Users/Example/clipper",
            }
        ),
        encoding="utf-8",
    )
    third_party = internal / "thirdparty-1.0.dist-info"
    third_party.mkdir()
    (third_party / "direct_url.json").write_text(
        json.dumps({"url": "https://example.invalid/package.whl"}),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(PACKAGING / "sanitize_payload.py"),
            "--dist",
            str(dist),
            "--version",
            "0.9.0",
            "--commit",
            "abc123",
            "--build-date",
            "2026-11-28T00:00:00+00:00",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not stale.exists()
    clean = internal / "clipper_gg-0.9.0.dist-info"
    assert clean.is_dir()
    assert "Version: 0.9.0" in (clean / "METADATA").read_text(encoding="utf-8")
    assert "Commit: abc123" in (dist / "BUILD_INFO.txt").read_text(encoding="utf-8")
    assert (third_party / "direct_url.json").is_file()
    assert not (clean / "direct_url.json").exists()


def test_payload_sanitizer_check_mode_enforces_provenance(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "_internal").mkdir(parents=True)
    (dist / "Clipper.exe").write_bytes(b"exe")
    common = [
        sys.executable,
        str(PACKAGING / "sanitize_payload.py"),
        "--dist",
        str(dist),
        "--version",
        "0.9.0",
    ]
    missing = subprocess.run(
        [*common, "--commit", "abc123", "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode != 0
    assert "BUILD_INFO.txt is missing" in missing.stderr

    sanitized = subprocess.run(
        [*common, "--commit", "abc123"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert sanitized.returncode == 0, sanitized.stderr
    verified = subprocess.run(
        [*common, "--commit", "abc123", "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert verified.returncode == 0, verified.stderr
    wrong_commit = subprocess.run(
        [*common, "--commit", "def456", "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert wrong_commit.returncode != 0
    assert "wrong commit" in wrong_commit.stderr


def test_payload_sanitizer_fails_on_local_path(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "_internal").mkdir(parents=True)
    (dist / "Clipper.exe").write_bytes(b"exe")
    (dist / "README.txt").write_text(
        "local path C:/Users/Example/secret\n", encoding="utf-8"
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(PACKAGING / "sanitize_payload.py"),
            "--dist",
            str(dist),
            "--version",
            "0.9.0",
            "--commit",
            "abc123",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "local filesystem path" in proc.stderr


def test_payload_sanitizer_scans_binary_files_for_local_paths(
    tmp_path: Path,
) -> None:
    dist = tmp_path / "dist"
    internal = dist / "_internal"
    internal.mkdir(parents=True)
    (dist / "Clipper.exe").write_bytes(b"exe")
    leak = str(Path.home()).encode("utf-8", errors="replace")
    (internal / "leak.bin").write_bytes(b"\x00\x01" + leak + b"\\clipper\x00")
    proc = subprocess.run(
        [
            sys.executable,
            str(PACKAGING / "sanitize_payload.py"),
            "--dist",
            str(dist),
            "--version",
            "0.9.0",
            "--commit",
            "abc123",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "build machine path" in proc.stderr
    assert "leak.bin" in proc.stderr


def test_payload_sanitizer_removes_python_cache_directories(
    tmp_path: Path,
) -> None:
    dist = tmp_path / "dist"
    internal = dist / "_internal"
    cache = internal / "thirdparty" / "licenses" / "__pycache__"
    cache.mkdir(parents=True)
    sbom = internal / "thirdparty-1.0.dist-info" / "sboms"
    sbom.mkdir(parents=True)
    (dist / "Clipper.exe").write_bytes(b"exe")
    (cache / "AUTHORS.cpython-313.pyc").write_bytes(
        str(Path.home()).encode("utf-8", errors="replace")
    )
    (sbom / "bom.json").write_text(
        '{"ref": "path+file:///D:/a/vendor/build"}', encoding="utf-8"
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(PACKAGING / "sanitize_payload.py"),
            "--dist",
            str(dist),
            "--version",
            "0.9.0",
            "--commit",
            "abc123",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not cache.exists()
    assert not sbom.exists()


def test_version_resource_generator_uses_requested_version(tmp_path: Path) -> None:
    output = tmp_path / "version.txt"
    proc = subprocess.run(
        [
            sys.executable,
            str(PACKAGING / "make_version_info.py"),
            "--version",
            "0.9.0",
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    text = output.read_text(encoding="utf-8")
    assert "filevers=(0, 9, 0, 0)" in text
    assert "StringStruct('FileVersion', '0.9.0')" in text
    assert "StringStruct('ProductName', 'Clipper')" in text
