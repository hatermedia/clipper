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
    # No recursive removal of the install root, from any section.
    assert not re.search(
        r'RMDir\s+/r\s+"\$INSTDIR"\s*$', nsi, re.IGNORECASE | re.MULTILINE
    )
    # The folder itself is only ever removed non-recursively (i.e. when empty).
    assert 'RMDir "$INSTDIR"' in nsi
    # _internal is removed by the link-refusing walker, never by a bare RMDir /r,
    # because RMDir /r follows a junction and deletes the target's contents.
    assert 'RMDir /r "$INSTDIR\\_internal"' not in nsi
    assert 'RMDir /r "$INSTDIR\\bin"' not in nsi
    assert 'RMDir /r "$INSTDIR\\licenses"' not in nsi
    assert 'Push "$INSTDIR\\_internal"\n  ${CLEANUP_CALL}' in nsi.replace("\r\n", "\n")
    # bin/ and licenses/ are cleaned file-by-file, then removed only if empty.
    assert 'RMDir "$INSTDIR\\bin"' in nsi
    assert 'RMDir "$INSTDIR\\licenses"' in nsi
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
    # Legacy folders without registry entries need the exe plus >= 2 markers...
    assert "IntCmp $R9 2 resolve_proven resolve_done resolve_proven" in resolver
    truncated = resolver[resolver.index("resolve_markers:") :]
    assert 'IfFileExists "$INSTDIR\\Clipper.exe" 0 resolve_done' in truncated
    # ...and the PyInstaller bundle marker, so notice file names alone are not
    # enough evidence to treat an unrelated folder as Clipper's.
    assert 'StrCmp $R6 "1" 0 resolve_done' in truncated
    assert 'StrCpy $R6 "1"' in markers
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
    # Otherwise the folder must show the exe plus several Clipper markers,
    # including the PyInstaller bundle marker.
    assert "IntCmp $R9 2 un_verify_ok un_verify_done un_verify_ok" in verify
    assert 'IfFileExists "$INSTDIR\\Clipper.exe" 0 un_verify_done' in verify
    assert 'StrCmp $R6 "1" 0 un_verify_done' in verify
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


def test_installer_shows_progress_only_for_the_attended_switch() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    oninit = _function_body(nsi, "Function .onInit")
    # The app's handoff asks for a visible Setup window; an installer without
    # this switch ignores the unknown argument.
    assert '${GetOptions} $R0 "/CLIPPERPROGRESS" $R1' in nsi
    progress = oninit.index("/CLIPPERPROGRESS")
    # /S always wins, so CLI, scripted and automatic installs stay silent.
    silent_guard = oninit.index("IfSilent oninit_progress_done")
    assert progress < silent_guard
    # SetSilent is never forced: a silent command line is never overridden.
    assert "SetSilent normal" not in nsi
    # Closing the only page must not leave a window waiting for a click.
    assert silent_guard < oninit.index("SetAutoClose true")
    assert oninit.index("SetAutoClose true") < oninit.index(
        "FindRegistrableClipperDir"
    )
    # MUI's only inserted page is the progress page: no wizard prompts appear.
    assert nsi.count("!insertmacro MUI_PAGE_") == 1
    assert "!insertmacro MUI_PAGE_INSTFILES" in nsi


def test_exit_four_names_the_launcher_folder_and_the_rename_retry() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    section = nsi[nsi.index('Section "Clipper" SecMain') : nsi.index("SectionEnd")]
    refused = section[
        section.index("launcher_target_refused:") : section.index("close_ok:")
    ]
    # The pre-write refusal keeps error level 4 and the ownership guard, and
    # explains that the user's own folder is renamed aside for a retry.
    assert "SetErrorLevel 4" in refused
    assert "$StableDir exists and is not a Clipper launcher folder" in refused
    assert "Nothing was written to that folder" in refused
    assert "$StableDir.backup" in refused
    assert "Clipper only replaces launcher folders it created itself" in refused
    assert "Delete" not in refused
    assert "RMDir" not in refused


def test_late_launcher_refusal_has_its_own_exit_after_payload() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    section = nsi[nsi.index('Section "Clipper" SecMain') : nsi.index("SectionEnd")]
    late = section[
        section.index("launcher_link_refused:") : section.index("launcher_config:")
    ]
    # The reparse re-check runs after the payload extraction step, so it must not
    # reuse exit 4 (which the app treats as untouched before writing).
    assert "SetErrorLevel 5" in late
    assert "SetErrorLevel 4" not in late
    assert "Nothing was written to that folder" in late
    assert "$StableDir.backup" in late
    assert section.index('File /r "desktop-dist\\Clipper\\*.*"') < section.index(
        "launcher_link_refused:"
    )



def test_installer_refuses_unsafe_existing_destination_before_writing() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    section = nsi[nsi.index('Section "Clipper" SecMain') : nsi.index("SectionEnd")]
    check = section.index("Call CheckInstallTarget")
    refuse = section.index('StrCmp $InstallTargetState "unsafe" target_refused')
    # The refusal must precede every mutation: extraction, uninstaller write,
    # shortcuts, and every registry write.
    for token in (
        'SetOutPath "$INSTDIR"',
        'File /r "desktop-dist\\Clipper\\*.*"',
        'WriteUninstaller',
        'CreateShortCut',
        'WriteRegStr',
    ):
        assert check < refuse < section.index(token), token
    # A refusal must be an error in silent mode and leave the folder alone.
    refused = section[refuse : section.index("close_ok:")]
    assert "Abort" in refused
    assert "SetErrorLevel 3" in refused
    assert "IfSilent +2" in refused
    assert "Delete" not in refused
    assert "RMDir" not in refused


def test_install_target_classification_covers_absent_owned_and_unsafe() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    check = _function_body(nsi, "Function CheckInstallTarget")
    # Default is unsafe: a path must be positively proven safe.
    assert check.index('StrCpy $InstallTargetState "unsafe"') < check.index(
        'StrCpy $InstallTargetState "absent"'
    )
    # Reparse points are refused before either branch is considered.
    links = check.index("!insertmacro TestManagedLinks")
    assert links < check.index("chk_owned:")
    assert links < check.index("chk_is_dir:")
    # A non-directory install path is refused (only a missing path is "absent").
    assert "IntCmp $R0 -1 chk_absent chk_done chk_done" in check
    # An unowned folder is safe only while empty.
    unowned = check[check.index("chk_is_dir:") : check.index("chk_owned:")]
    assert "!insertmacro FolderHasEntries" in unowned
    assert "StrCmp $R4 \"1\" chk_done" in unowned


def test_recursive_cleanup_refuses_reparse_points() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    body = _macro_body(nsi, "!macro DeleteTreeSafeBody")
    # The root is checked before enumeration, so a link root is never walked.
    root_check = body.index("dts_root_link:")
    first_find = body.index('FindFirst $R6 $R7')
    assert root_check < first_find
    assert 'RMDir "$R5"\n  Goto dts_root_gone' in body.replace("\r\n", "\n")
    # Descendants are checked too: a link is unlinked, never recursed into.
    assert "dts_unlink:" in body
    unlink = body[body.index("dts_unlink:") : body.index("dts_notlink:")]
    assert 'RMDir "$R5\\$R7"' in unlink
    assert "Call" not in unlink
    # Both installer and uninstaller copies exist, sharing one body.
    assert "Function DeleteTreeSafe" in nsi
    assert "Function un.DeleteTreeSafe" in nsi
    assert nsi.count('!insertmacro DeleteTreeSafeBody ') == 2


def test_installer_deletes_only_clipper_owned_payload() -> None:
    nsi = _read(PACKAGING / "clipper.nsi")
    assert not re.search(
        r'RMDir\s+/r\s+"\$INSTDIR"\s*$', nsi, re.IGNORECASE | re.MULTILINE
    )
    section = nsi[nsi.index('Section "Clipper" SecMain') : nsi.index("SectionEnd")]
    # Cleanup is gated on the verified target state, not a raw ownership flag.
    cleanup_start = section.index('StrCmp $InstallTargetState "owned" 0 cleanup_done')
    cleanup_end = section.index("cleanup_done:")
    assert cleanup_start < section.index('Delete "$INSTDIR\\Clipper.exe"') < cleanup_end
    # The gate is set before any write and refuses unsafe destinations outright.
    assert section.index("Call CheckInstallTarget") < section.index(
        'StrCmp $InstallTargetState "unsafe" target_refused'
    ) < section.index("SetOutPath")
    for path in ("_internal", "bin", "licenses"):
        assert f'RMDir /r "$INSTDIR\\{path}"' not in section[cleanup_start:cleanup_end], path
    cleanup = section[cleanup_start:cleanup_end]
    assert '!insertmacro CleanManagedSubdirs install "Call DeleteTreeSafe"' in cleanup
    # bin/ and licenses/ are cleaned by known payload file names only, never by
    # removing the folders recursively.
    cleaner = _macro_body(nsi, "!macro CleanManagedSubdirs")
    for name in ("bin\\ffmpeg.exe", "bin\\ffprobe.exe", "licenses\\MIT.txt"):
        assert name in cleaner, name
    assert 'RMDir "$INSTDIR\\bin"' in cleaner
    assert 'RMDir "$INSTDIR\\licenses"' in cleaner
    assert 'RMDir /r' not in cleaner
    uninstall = nsi[nsi.index('Section "Uninstall"') : nsi.rindex("SectionEnd")]
    assert "Call un.VerifyOwnedInstallDir" in uninstall
    assert 'StrCmp $0 "1" un_owned' in uninstall
    # The uninstaller also refuses to recurse into _internal.
    assert 'RMDir /r "$INSTDIR\\_internal"' not in uninstall
    assert '!insertmacro CleanManagedSubdirs uninstall ' in uninstall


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
    # Use a deterministic non-hosted profile instead of the real home. On a
    # hosted runner Path.home() is runneradmin, which takes the (still
    # rejecting) hosted-vendor branch and would mask this specific assertion.
    profile = _synthetic_profile()
    leak = profile.encode("utf-8", errors="replace")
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
        env=_sanitizer_env(profile),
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


HOSTED_RUNNER_PROFILE = "C:\\Users\\runneradmin"
HOSTED_CARGO_SOURCE = (
    HOSTED_RUNNER_PROFILE
    + "\\.cargo\\registry\\src\\index.crates.io-1949cf8c6b5b557f"
    + "\\pyo3-0.30.1\\src\\types\\sequence.rs"
)
HOSTED_CARGO_SYMBOL = (
    HOSTED_RUNNER_PROFILE
    + "\\.cargo\\registry\\src\\index.crates.io-1949cf8c6b5b557f"
    + "\\hyper-util-0.1.20\\src\\client\\legacy\\pool.rs:492"
    + "hyper_util::client::legacy::pool"
)
HOSTED_NUMPY_INCLUDE = (
    "C:/Users/runneradmin/AppData/Local/Temp/build-env-9ejn_n2c"
    "/Lib/site-packages/numpy/__init__.cython-30.pxd"
)


def _binary_with(*chunks: str) -> bytes:
    payload = bytearray(b"\x00\x01\x02header")
    for chunk in chunks:
        payload += chunk.encode("utf-8", errors="replace") + b"\x00"
    return bytes(payload)


def _synthetic_profile() -> str:
    # A deterministic, non-hosted profile. Windows-style bytes are compared as
    # opaque data, so the same value works when HOME is set on POSIX.
    return "C:\\Users\\ExampleUser"


def _sanitizer_env(profile: str | None) -> dict[str, str]:
    # Path.home() honours USERPROFILE on Windows and HOME elsewhere, so set both
    # to keep the sanitizer's profile detection deterministic on every runner.
    env = dict(os.environ)
    for name in ("USERPROFILE", "HOME"):
        if profile is None:
            env.pop(name, None)
        else:
            env[name] = profile
    return env


def _run_sanitizer(
    dist: Path,
    *,
    profile: str | None = None,
    commit: str = "abc123",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(PACKAGING / "sanitize_payload.py"),
            "--dist",
            str(dist),
            "--version",
            "0.9.6",
            "--commit",
            commit,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_sanitizer_env(profile),
    )


def _payload(tmp_path: Path) -> tuple[Path, Path]:
    dist = tmp_path / "dist"
    internal = dist / "_internal"
    internal.mkdir(parents=True)
    (dist / "Clipper.exe").write_bytes(b"exe")
    return dist, internal


def _vendor_pyd(internal: Path, namespace: str, name: str) -> Path:
    target = internal / namespace / name
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def test_hosted_runner_upstream_vendor_build_paths_are_allowed(
    tmp_path: Path,
) -> None:
    # Regression: the hosted release runner's own profile is
    # C:\Users\runneradmin, and many GitHub-built wheels embed that public
    # account in Rust/Cython debug strings. Those are unchanged upstream
    # artifacts, not a private machine leak.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE, HOSTED_CARGO_SYMBOL)
    )
    _vendor_pyd(
        internal, "scipy/special", "_ufuncs.cp313-win_amd64.pyd"
    ).write_bytes(_binary_with(HOSTED_NUMPY_INCLUDE))
    _vendor_pyd(internal, "shapely", "_geos.cp313-win_amd64.pyd").write_bytes(
        _binary_with(HOSTED_NUMPY_INCLUDE.replace("/", "\\"))
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode == 0, proc.stderr


def test_hosted_runner_vendor_second_profile_path_is_rejected(
    tmp_path: Path,
) -> None:
    # A genuine extra leak in the same binary as an excused upstream string
    # must still fail: excusal applies per path occurrence, never per file.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(
        internal, "scipy/special", "_ufuncs.cp313-win_amd64.pyd"
    ).write_bytes(
        _binary_with(
            HOSTED_NUMPY_INCLUDE,
            "C:/Users/runneradmin/AppData/Local/Temp/build-env-9ejn_n2c"
            "/Lib/site-packages/scipy/_lib/leak.py",
        )
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "extra hosted runner path" in proc.stderr
    assert "_ufuncs" in proc.stderr


def test_hosted_runner_vendor_with_real_private_path_is_rejected(
    tmp_path: Path,
) -> None:
    # Excusing the standardized runner profile must never excuse a genuine
    # build-machine or worktree path in the same native extension.
    dist, internal = _payload(tmp_path)
    local_profile = "C:\\Users\\ExampleUser"
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(
            HOSTED_CARGO_SOURCE,
            local_profile + "\\clipper\\.venv\\Lib\\site-packages\\x.pyd",
        )
    )
    proc = _run_sanitizer(dist, profile=local_profile)
    assert proc.returncode != 0
    assert "build machine path" in proc.stderr
    assert "hf_xet.pyd" in proc.stderr


def test_hosted_runner_path_in_unverified_native_module_is_rejected(
    tmp_path: Path,
) -> None:
    # Only known third-party vendor namespaces qualify; a path in Clipper's own
    # or any other binary still fails even when the string looks upstream.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "clipper", "helper.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "unverified native module" in proc.stderr


def test_hosted_runner_vendor_kind_scope_is_enforced(tmp_path: Path) -> None:
    # A Cargo-only vendor must not silently accept a NumPy build-env path and
    # vice versa; each namespace allows exactly its verified upstream shape.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "tokenizers", "tokenizers.pyd").write_bytes(
        _binary_with(HOSTED_NUMPY_INCLUDE)
    )
    _vendor_pyd(internal, "scipy", "_lib.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "tokenizers.pyd" in proc.stderr
    assert "_lib.pyd" in proc.stderr


def test_hosted_runner_metadata_files_stay_strict(tmp_path: Path) -> None:
    # Plaintext metadata is never excused, including the DELVEWHEEL file that
    # records the wheel builder's environment.
    dist, internal = _payload(tmp_path)
    delv = internal / "scipy-1.18.1.dist-info"
    delv.mkdir(parents=True)
    (delv / "DELVEWHEEL").write_text(
        "the wheel was built in "
        + "C:/Users/runneradmin/AppData/Local/Temp/cibw-run-dm9fi0k5"
        "/cp313-win_amd64/build/venv\n",
        encoding="utf-8",
    )
    (internal / "numpy").mkdir()
    (internal / "numpy" / "__config__.py").write_text(
        '{"path": r"' + HOSTED_RUNNER_PROFILE + '\\Scripts\\python.exe"}\n',
        encoding="utf-8",
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "non-vendor file" in proc.stderr
    # The reported relative path is host-native, so build it with Path instead
    # of hard-coding backslashes (POSIX renders it with forward slashes).
    config_rel = str(Path("_internal") / "numpy" / "__config__.py")
    assert config_rel in proc.stderr
    assert "DELVEWHEEL" in proc.stderr


def test_cargo_source_path_escaping_its_crate_is_rejected(
    tmp_path: Path,
) -> None:
    # Recognized Cargo source paths must stay inside their own crate so the
    # allowlist cannot be used to smuggle an arbitrary directory traversal.
    dist, internal = _payload(tmp_path)
    escaping = (
        HOSTED_RUNNER_PROFILE
        + "\\.cargo\\registry\\src\\index.crates.io-1949cf8c6b5b557f"
        + "\\libc-0.2.0\\..\\..\\vendor\\leak.rs"
    )
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(escaping)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "extra hosted runner path" in proc.stderr


def test_build_root_is_never_excused_for_vendor_binaries(
    tmp_path: Path,
) -> None:
    # Even while running as the hosted account, the repository build root is
    # always fatal in every file, including excused vendor namespaces.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE, str(ROOT) + "\\src\\clipper\\app.py")
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "build machine path" in proc.stderr


def test_recognized_upstream_prefix_cannot_be_extended_into_a_path(
    tmp_path: Path,
) -> None:
    # Regression: a recognized prefix used to be excused with ``.match`` and no
    # right boundary, so a longer path appended to it slipped through.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE + "\\private\\secret.rs")
    )
    _vendor_pyd(internal, "shapely", "_geos.cp313-win_amd64.pyd").write_bytes(
        _binary_with(HOSTED_NUMPY_INCLUDE + "/private/leak.py")
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "extra hosted runner path" in proc.stderr
    assert "hf_xet.pyd" in proc.stderr
    assert "_geos.cp313-win_amd64.pyd" in proc.stderr


def test_cargo_source_cannot_escape_its_crate_with_dotdot(
    tmp_path: Path,
) -> None:
    # ``..`` is legitimate inside a crate (rustls -> ring), so the guard is
    # depth-based: a path that climbs above the crate root must be rejected.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE + "\\..\\..\\private\\secret.rs")
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "extra hosted runner path" in proc.stderr


def test_real_cargo_dotdot_relative_source_is_allowed(tmp_path: Path) -> None:
    # Verified format: rustls embeds ``src/crypto/aws_lc_rs/../ring/quic.rs``.
    dist, internal = _payload(tmp_path)
    relative = (
        HOSTED_RUNNER_PROFILE
        + "\\.cargo\\registry\\src\\index.crates.io-1949cf8c6b5b557f"
        + "\\rustls-0.23.46\\src\\crypto\\aws_lc_rs\\..\\ring\\quic.rs"
    )
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(relative)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("suffix", ["\\", "/", "\\x", "/x"])
def test_recognized_upstream_prefix_followed_by_separator_is_rejected(
    tmp_path: Path, suffix: str
) -> None:
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "watchfiles", "_rust_notify.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE + suffix)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "extra hosted runner path" in proc.stderr


@pytest.mark.parametrize(
    ("dirs", "allowed"),
    [
        (r"\src/../../private", False),
        (r"\src/crypto\aws_lc_rs/../ring", True),
    ],
)
def test_cargo_crate_depth_handles_mixed_separators(
    tmp_path: Path, dirs: str, allowed: bool
) -> None:
    # Regression: splitting on only one separator made ``\src/../../private``
    # look like a single component and hid the crate escape. Both separators
    # must be split so escaping is rejected and the real in-crate form allowed.
    dist, internal = _payload(tmp_path)
    base = (
        HOSTED_RUNNER_PROFILE
        + "\\.cargo\\registry\\src\\index.crates.io-1949cf8c6b5b557f"
        + "\\pyo3-0.30.1"
    )
    leaf = "\\quic.rs" if allowed else "\\secret.rs"
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(base + dirs + leaf)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    if allowed:
        assert proc.returncode == 0, proc.stderr
    else:
        assert proc.returncode != 0
        assert "extra hosted runner path" in proc.stderr


def test_adjacent_upstream_paths_in_one_string_are_allowed(
    tmp_path: Path,
) -> None:
    # Real Rust debug strings interleave two paths: ``<path>:492<symbol><next>``.
    # The boundary must allow a following drive-qualified path, which is itself
    # validated, while still rejecting an arbitrary suffix.
    dist, internal = _payload(tmp_path)
    second = (
        HOSTED_RUNNER_PROFILE
        + "\\.cargo\\registry\\src\\index.crates.io-1949cf8c6b5b557f"
        + "\\hyper-util-0.1.20\\src\\client\\legacy\\pool.rs"
    )
    interleaved = (
        HOSTED_CARGO_SOURCE
        + ":492hyper_util::client::legacy::pool"
        + second
    )
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(interleaved)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode == 0, proc.stderr


def test_bare_hosted_profile_in_binary_is_still_detected(tmp_path: Path) -> None:
    # Regression: the profile regex required a following separator, so a bare
    # NUL-terminated profile in a binary was no longer reported at all.
    dist, internal = _payload(tmp_path)
    (internal / "clipper").mkdir()
    (internal / "clipper" / "helper.pyd").write_bytes(
        b"\x00\x01" + HOSTED_RUNNER_PROFILE.encode() + b"\x00"
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "helper.pyd" in proc.stderr
    assert "unverified native module" in proc.stderr


def test_bare_hosted_profile_in_known_vendor_is_rejected(tmp_path: Path) -> None:
    # A bare profile string is not one of the recognized upstream path shapes,
    # so even a verified vendor binary must fail on it.
    dist, internal = _payload(tmp_path)
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(HOSTED_CARGO_SOURCE, HOSTED_RUNNER_PROFILE)
    )
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode != 0
    assert "extra hosted runner path" in proc.stderr


def test_hosted_profile_account_word_boundary_is_not_overmatched(
    tmp_path: Path,
) -> None:
    # A different account that merely starts with the same word must not be
    # treated as the standardized hosted profile. It is a genuine user path, so
    # with that account as the build profile it is reported as a build-machine
    # path rather than excused by the vendor rule.
    dist, internal = _payload(tmp_path)
    other_profile = "C:\\Users\\runneradmin2"
    _vendor_pyd(internal, "hf_xet", "hf_xet.pyd").write_bytes(
        _binary_with(other_profile + "\\clipper\\leak.pyd")
    )
    proc = _run_sanitizer(dist, profile=other_profile)
    assert proc.returncode != 0
    assert "build machine path" in proc.stderr
    assert "hf_xet.pyd" in proc.stderr


def _installed_site_packages() -> Path | None:
    candidate = Path(sys.executable).resolve().parents[1] / "Lib" / "site-packages"
    return candidate if candidate.is_dir() else None


@pytest.mark.parametrize(
    ("relative", "namespace"),
    [
        ("hf_xet/hf_xet.pyd", "hf_xet"),
        ("watchfiles/_rust_notify.pyd", "watchfiles"),
        ("scipy/special/_ufuncs.cp313-win_amd64.pyd", "scipy/special"),
        ("shapely/_geos.cp313-win_amd64.pyd", "shapely"),
    ],
)
def test_unchanged_upstream_wheels_pass_the_payload_check(
    tmp_path: Path, relative: str, namespace: str
) -> None:
    # Use the real installed wheel bytes (no PyInstaller/NSIS) to confirm the
    # scoped policy accepts genuine hosted-built artifacts.
    site = _installed_site_packages()
    if site is None:
        pytest.skip("no local site-packages")
    source = site / relative
    if not source.is_file():
        pytest.skip(f"wheel not installed: {relative}")
    if b"runneradmin" not in source.read_bytes().lower():
        pytest.skip(f"no hosted runner profile in: {relative}")
    dist, internal = _payload(tmp_path)
    target = _vendor_pyd(internal, namespace, source.name)
    shutil.copyfile(source, target)
    proc = _run_sanitizer(dist, profile=HOSTED_RUNNER_PROFILE)
    assert proc.returncode == 0, proc.stderr


def test_real_upstream_wheel_with_added_private_path_is_rejected(
    tmp_path: Path,
) -> None:
    # Same real wheel bytes, plus one genuine build-machine path appended: the
    # excused upstream occurrences must not mask the added leak.
    site = _installed_site_packages()
    if site is None:
        pytest.skip("no local site-packages")
    source = site / "shapely" / "_geos.cp313-win_amd64.pyd"
    if not source.is_file():
        pytest.skip("shapely wheel not installed")
    data = source.read_bytes()
    if b"runneradmin" not in data.lower():
        pytest.skip("no hosted runner profile in shapely wheel")
    dist, internal = _payload(tmp_path)
    local_profile = "C:\\Users\\ExampleUser"
    leak = local_profile.encode() + b"\\clipper\\packaging\\desktop-dist"
    _vendor_pyd(internal, "shapely", source.name).write_bytes(data + b"\x00" + leak)
    proc = _run_sanitizer(dist, profile=local_profile)
    assert proc.returncode != 0
    assert "build machine path" in proc.stderr
    assert "_geos" in proc.stderr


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
