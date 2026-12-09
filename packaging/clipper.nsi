; Clipper native Windows installer (per-user, no admin)
Unicode true
!include "MUI2.nsh"
!include "StrFunc.nsh"
!include "FileFunc.nsh"
${StrRep}
!insertmacro GetParent
!insertmacro GetParameters
!insertmacro GetOptions

!define APPNAME "Clipper"
!define PUBLISHER "hatermedia"
!define APPEXE "Clipper.exe"
!define APPURL "https://github.com/hatermedia/clipper"
!define POWERSHELL "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe"
; close_clipper.ps1 appends diagnostics here. It lives in the user's temp
; folder so an abort leaves a readable trail without touching the install.
!define CLOSE_LOG "$TEMP\Clipper-close.log"

!ifndef VERSION
  !define VERSION "0.3.0"
!endif
!ifndef VI_VERSION
  !define VI_VERSION "0.3.0.0"
!endif

Name "${APPNAME} ${VERSION}"
OutFile "release\ClipperSetup-${VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\Clipper"
InstallDirRegKey HKCU "Software\Clipper" "InstallDir"
RequestExecutionLevel user
; Non-solid LZMA keeps upgrade installs responsive: each file can be extracted
; without first decompressing the whole 1 GB payload. Solid compression made
; the bundled Whisper model.bin look like it was hanging during install.
SetCompressor lzma
SetCompressorDictSize 64
SetOverwrite on

Icon "icon.ico"
UninstallIcon "icon.ico"
VIProductVersion "${VI_VERSION}"
VIAddVersionKey "ProductName" "Clipper"
VIAddVersionKey "CompanyName" "${PUBLISHER}"
VIAddVersionKey "FileDescription" "Clipper native gameplay highlight trimmer"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "MIT licensed"

!define MUI_ABORTWARNING
!define MUI_ICON "icon.ico"
!define MUI_UNICON "icon.ico"
; First-run must use the same stable entry as the shortcuts when it is
; provisioned; otherwise it launches the app directly as before.
!ifdef STABLE_LAUNCHER_DIR_SRC
  !define MUI_FINISHPAGE_RUN "$StableDir\ClipperLauncher.exe"
  !define MUI_FINISHPAGE_RUN_PARAMETERS "route"
!else
  !define MUI_FINISHPAGE_RUN "$INSTDIR\Clipper.exe"
!endif
!define MUI_FINISHPAGE_RUN_TEXT "Launch Clipper"

; No directory page: upgrades always reuse the existing install location.
; Allowing a second path is how two Clipper versions end up side by side.
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

; $OldInstallDir/$OldInstallExe identify a previous Clipper install that may
; have processes to close. $OwnedInstallDir records whether $INSTDIR is really
; a Clipper folder, so clean-up never touches a broadly user-chosen directory.
; $InstallTargetState is "owned" (a proven Clipper folder), "absent" (nothing
; there yet, or an empty folder) or "unsafe" (an existing non-empty folder that
; Clipper cannot prove it owns). Only "owned" and "absent" may be written to.
Var OldInstallDir
Var OldInstallExe
Var OwnedInstallDir
Var CloseResult
Var InstallTargetState
Var StableDir
Var LauncherTargetState

!ifdef STABLE_LAUNCHER_DIR_SRC
  !ifndef STABLE_LAUNCHER_SUBDIR
    !define STABLE_LAUNCHER_SUBDIR "ClipperLauncher"
  !endif

  ; Launcher ownership is proven by all three files this build ships. A folder
  ; with only a homonym executable, or a user folder named ClipperLauncher, is
  ; not ours and is never written to or cleaned.
  !macro TestLauncherOwned PATH PREFIX
    StrCpy $R3 "0"
    IfFileExists "${PATH}\ClipperLauncher.exe" 0 ${PREFIX}_done
    IfFileExists "${PATH}\launcher.json" 0 ${PREFIX}_done
    IfFileExists "${PATH}\ClipperLauncher.build.json" 0 ${PREFIX}_done
    StrCpy $R3 "1"
  ${PREFIX}_done:
  !macroend
!endif

; A directory counts as Clipper's only when its ownership is proven. Nothing
; here treats a bare "Clipper.exe" file name as proof: a user may have chosen
; an unrelated program's folder, and a copied uninstaller can sit next to any
; homonym. Defined before .onInit because NSIS macros must exist at use time.
;
; $R7 = a folder confirmed by an existing Clipper registry entry ("" if none)
; $R8 = which entry proved it: 1 uninstall key, 2 primary key, 3 App Paths
!macro FindRegistrableClipperDir PREFIX
  StrCpy $R7 ""
  StrCpy $R8 "0"
  ; The uninstall entry is rewritten on every install, including /D installs,
  ; so it is the freshest evidence and must outrank a stale primary key.
  ReadRegStr $R1 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "InstallLocation"
  StrCmp $R1 "" ${PREFIX}_primary
  IfFileExists "$R1\Clipper.exe" 0 ${PREFIX}_primary
  StrCpy $R7 $R1
  StrCpy $R8 "1"
  Goto ${PREFIX}_regdone
${PREFIX}_primary:
  ReadRegStr $R1 HKCU "Software\Clipper" "InstallDir"
  StrCmp $R1 "" ${PREFIX}_apppaths
  IfFileExists "$R1\Clipper.exe" 0 ${PREFIX}_apppaths
  StrCpy $R7 $R1
  StrCpy $R8 "2"
  Goto ${PREFIX}_regdone
${PREFIX}_apppaths:
  ReadRegStr $R1 HKCU "Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe" ""
  StrCmp $R1 "" ${PREFIX}_regdone
  ; Derive the folder from "...\Clipper.exe" ("\Clipper.exe" is 12 chars).
  StrCpy $R2 $R1 -12
  StrCmp $R2 "" ${PREFIX}_regdone
  IfFileExists "$R2\Clipper.exe" 0 ${PREFIX}_regdone
  StrCpy $R7 $R2
  StrCpy $R8 "3"
${PREFIX}_regdone:
!macroend

; $R9 = number of distinct Clipper-only markers inside $INSTDIR. These file
; names ship with Clipper and not with unrelated applications, so they are
; meaningful ownership evidence when no registry entry survives.
; $R6 is set to "1" when the PyInstaller bundle marker is present. Notice files
; alone are weak evidence (two files with common names), so callers also require
; this bundle marker before treating a folder as a legacy Clipper install.
!macro CountClipperMarkers PREFIX
  StrCpy $R9 "0"
  StrCpy $R6 "0"
  IfFileExists "$INSTDIR\_internal\clipper\assets\game_titles.json" 0 +2
    IntOp $R9 $R9 + 1
  IfFileExists "$INSTDIR\_internal\clipper\__init__.py" 0 +3
    IntOp $R9 $R9 + 1
    StrCpy $R6 "1"
  IfFileExists "$INSTDIR\COPYING.GPLv3.txt" 0 +2
    IntOp $R9 $R9 + 1
  IfFileExists "$INSTDIR\FFMPEG_NOTICE.txt" 0 +2
    IntOp $R9 $R9 + 1
  IfFileExists "$INSTDIR\close_clipper.ps1" 0 +2
    IntOp $R9 $R9 + 1
!macroend

; $R4 = "1" when $INSTDIR exists and already holds anything other than "." and
; "..", else "0". IfFileExists "$dir\*.*" is true even for an empty folder and
; FindFirst returns "." for both empty and missing folders, so neither is an
; emptiness test on its own: pair the FindFirst result with an existence check.
!macro FolderHasEntries PREFIX
  StrCpy $R4 "0"
  IfFileExists "$INSTDIR\." ${PREFIX}_scan ${PREFIX}_done
${PREFIX}_scan:
  FindFirst $R5 $R6 "$INSTDIR\*.*"
${PREFIX}_loop:
  StrCmp $R6 "" ${PREFIX}_end
  StrCmp $R6 "." ${PREFIX}_next
  StrCmp $R6 ".." ${PREFIX}_next
  StrCpy $R4 "1"
  Goto ${PREFIX}_end
${PREFIX}_next:
  FindNext $R5 $R6
  Goto ${PREFIX}_loop
${PREFIX}_end:
  FindClose $R5
${PREFIX}_done:
!macroend

; Same emptiness probe for an arbitrary path, since FolderHasEntries is scoped
; to $INSTDIR. Sets $R4 to "1" when the folder exists and holds any entry.
!macro PathHasEntries PATH PREFIX
  StrCpy $R4 "0"
  IfFileExists "${PATH}\." ${PREFIX}_scan ${PREFIX}_done
${PREFIX}_scan:
  FindFirst $R5 $R6 "${PATH}\*.*"
${PREFIX}_loop:
  StrCmp $R6 "" ${PREFIX}_end
  StrCmp $R6 "." ${PREFIX}_next
  StrCmp $R6 ".." ${PREFIX}_next
  StrCpy $R4 "1"
  Goto ${PREFIX}_end
${PREFIX}_next:
  FindNext $R5 $R6
  Goto ${PREFIX}_loop
${PREFIX}_end:
  FindClose $R5
${PREFIX}_done:
!macroend

; Sets $R3 to "1" when the given path exists and is a reparse point
; (junction/symlink), else "0". RMDir /r follows a junction and deletes the
; linked folder's contents (verified with NSIS 3.11), so no recursive removal may
; ever be applied to a link or to a tree containing one.
!macro TestReparsePoint PATH PREFIX
  StrCpy $R3 "0"
  System::Call 'kernel32::GetFileAttributesW(w "${PATH}")i.R0'
  IntCmp $R0 -1 ${PREFIX}_done ${PREFIX}_check ${PREFIX}_check
${PREFIX}_check:
  IntOp $R0 $R0 & 0x400
  IntCmp $R0 0 ${PREFIX}_done
  StrCpy $R3 "1"
${PREFIX}_done:
!macroend

; Sets $R3 to "1" when the path exists and is a real directory (not a file).
!macro TestIsDirectory PATH PREFIX
  StrCpy $R3 "0"
  System::Call 'kernel32::GetFileAttributesW(w "${PATH}")i.R0'
  IntCmp $R0 -1 ${PREFIX}_done ${PREFIX}_check ${PREFIX}_check
${PREFIX}_check:
  IntOp $R0 $R0 & 0x10
  IntCmp $R0 0 ${PREFIX}_done
  StrCpy $R3 "1"
${PREFIX}_done:
!macroend

; $R3 = "1" when the install root or any payload-managed subfolder is a reparse
; point, else "0". Covers the owned branch, where a redirected root would send
; both extraction and clean-up into an unrelated folder.
!macro TestManagedLinks PREFIX
  !insertmacro TestReparsePoint "$INSTDIR" ${PREFIX}root
  StrCmp $R3 "1" ${PREFIX}_done
  !insertmacro TestReparsePoint "$INSTDIR\_internal" ${PREFIX}a
  StrCmp $R3 "1" ${PREFIX}_done
  !insertmacro TestReparsePoint "$INSTDIR\bin" ${PREFIX}b
  StrCmp $R3 "1" ${PREFIX}_done
  !insertmacro TestReparsePoint "$INSTDIR\licenses" ${PREFIX}c
${PREFIX}_done:
!macroend

; Removes the small, name-stable parts of the payload without recursing, so a
; file a user put in bin/ or licenses/ survives an upgrade and an uninstall.
; Both folders are then removed only if they are now empty (RMDir is not
; recursive).
;
; _internal is a PyInstaller bundle whose file list changes every release, so it
; cannot be cleaned file-by-file. It is instead removed by DeleteTreeSafe, which
; unlinks any nested junction/symlink rather than recursing through it: a
; plain RMDir /r there would delete the contents of whatever folder a link
; pointed at (verified with NSIS 3.11).
;
; Known limit: a non-Clipper file a user placed *inside* _internal is removed
; with the bundle. There is no per-release ownership manifest to separate them,
; so _internal is treated as payload. Unrelated files at the install root and in
; bin/ and licenses/ are preserved.
!macro CleanManagedSubdirs PREFIX CLEANUP_CALL
  Delete "$INSTDIR\bin\ffmpeg.exe"
  Delete "$INSTDIR\bin\ffprobe.exe"
  ; RMDir is non-recursive: it only succeeds when the folder is now empty, so a
  ; file or link a user left inside bin/ keeps both it and the folder intact.
  RMDir "$INSTDIR\bin"
  Delete "$INSTDIR\licenses\Apache-2.0.txt"
  Delete "$INSTDIR\licenses\BSD-3-Clause.txt"
  Delete "$INSTDIR\licenses\CC-BY-SA-4.0.txt"
  Delete "$INSTDIR\licenses\LGPL-3.0.txt"
  Delete "$INSTDIR\licenses\MIT.txt"
  Delete "$INSTDIR\licenses\MPL-2.0.txt"
  RMDir "$INSTDIR\licenses"
  ; A *_internal* that is itself a link is unlinked by DeleteTreeSafe's own
  ; reparse check at its root, so no separate pre-check is needed here.
  Push "$INSTDIR\_internal"
  ${CLEANUP_CALL}
!macroend

; Recursively removes the folder whose path is pushed on the stack, refusing to
; follow reparse points: a link is unlinked with RMDir (no /r) and its target is
; left untouched. Children are enumerated completely before any deletion,
; because deleting during FindNext is undefined.
;
; Stack contract (verified with NSIS 3.11): the caller Push'es the path; this
; function Exch'es it once on entry and once on exit. The argument slot is never
; popped, and every register pushed in between is popped before returning.
;
; Two copies exist because an uninstall section may only Call un.* functions;
; the shared body macro keeps them from drifting apart.
!macro DeleteTreeSafeBody FUNC
  Exch $R5
  Push $R6
  Push $R7
  Push $R8
  ; The root must be checked before any enumeration: FindFirst through a link
  ; would list the target folder's children and delete them.
  System::Call 'kernel32::GetFileAttributesW(w "$R5")i.R8'
  IntCmp $R8 -1 dts_root_gone dts_root_exam dts_root_exam
dts_root_exam:
  IntOp $R8 $R8 & 0x400
  IntCmp $R8 0 dts_root_real dts_root_link dts_root_link
dts_root_link:
  ; Unlink the link itself. Its target is not ours to touch.
  RMDir "$R5"
  Goto dts_root_gone
dts_root_real:
  Push "@@DTS_END@@"
  FindFirst $R6 $R7 "$R5\*.*"
dts_collect:
  StrCmp $R7 "" dts_collected
  StrCmp $R7 "." dts_next
  StrCmp $R7 ".." dts_next
  Push $R7
dts_next:
  FindNext $R6 $R7
  Goto dts_collect
dts_collected:
  FindClose $R6
dts_take:
  Pop $R7
  StrCmp $R7 "@@DTS_END@@" dts_done
  System::Call 'kernel32::GetFileAttributesW(w "$R5\$R7")i.R8'
  IntCmp $R8 -1 dts_take dts_exam dts_exam
dts_exam:
  IntOp $R8 $R8 & 0x400
  IntCmp $R8 0 dts_notlink dts_unlink dts_unlink
dts_unlink:
  RMDir "$R5\$R7"
  Goto dts_take
dts_notlink:
  System::Call 'kernel32::GetFileAttributesW(w "$R5\$R7")i.R8'
  IntOp $R8 $R8 & 0x10
  IntCmp $R8 0 dts_file dts_dir dts_dir
dts_file:
  Delete "$R5\$R7"
  Goto dts_take
dts_dir:
  Push "$R5\$R7"
  Call ${FUNC}
  Goto dts_take
dts_done:
  RMDir "$R5"
dts_root_gone:
  Pop $R8
  Pop $R7
  Pop $R6
  Exch $R5
!macroend

Function DeleteTreeSafe
  !insertmacro DeleteTreeSafeBody DeleteTreeSafe
FunctionEnd

Function un.DeleteTreeSafe
  !insertmacro DeleteTreeSafeBody un.DeleteTreeSafe
FunctionEnd

; Sets $InstallTargetState by combining ownership proof with the folder's
; contents. This is the gate that stops Setup writing payload into, and later
; recursively deleting, an unrelated non-empty folder that happens to be the
; install target (for example an explicit /D path, or a folder a user picked).
;
; Runs before SetOutPath/File and before any registry write, so a refused target
; is left byte-for-byte untouched.
;
; States:
;   owned   a proven Clipper folder: upgrade in place
;   absent  nothing at that path yet, or an empty folder: fresh install
;   unsafe  a path Clipper cannot safely install into (existing non-empty folder
;           it does not own, a regular file, or a reparse point anywhere in the
;           payload layout)
Function CheckInstallTarget
  StrCpy $InstallTargetState "unsafe"
  ; A reparse point is refused in both branches. On an owned root a link would
  ; send extraction and the clean-up walk into an unrelated folder; on an
  ; unowned root it would do the same while also escaping ownership proof.
  !insertmacro TestManagedLinks chklinks
  StrCmp $R3 "1" chk_done
  ; An existing Clipper registry/marker proof is the only thing that makes a
  ; populated folder writable.
  StrCmp $OwnedInstallDir "1" chk_owned
  !insertmacro TestIsDirectory "$INSTDIR" chkisdir
  StrCmp $R3 "1" chk_is_dir
  ; Not a directory: either nothing is there (safe) or a file is in the way.
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR")i.R0'
  IntCmp $R0 -1 chk_absent chk_done chk_done
chk_is_dir:
  ; An unowned folder is only safe while empty.
  !insertmacro FolderHasEntries chkempty
  StrCmp $R4 "1" chk_done
chk_absent:
  StrCpy $InstallTargetState "absent"
  Goto chk_done
chk_owned:
  !insertmacro FolderHasEntries chkowned
  ; An owned folder with content is a normal upgrade. An owned but empty folder
  ; (payload already gone) is treated as a fresh install.
  StrCmp $R4 "1" chk_owned_ok
  StrCpy $InstallTargetState "absent"
  Goto chk_done
chk_owned_ok:
  StrCpy $InstallTargetState "owned"
chk_done:
FunctionEnd

!ifdef STABLE_LAUNCHER_DIR_SRC
; Decides whether the sibling launcher folder may be written, before the close
; helper runs and before any payload or registry write. States:
;   absent  path does not exist, is an empty real folder, or is a file-free gap
;   owned   a real folder carrying all three launcher markers from a prior build
;   unsafe  a reparse point, a regular file, or a non-empty folder that is not
;           provably ours
; A junction/symlink target is never followed: File would write through it and a
; later recursive cleanup could delete unrelated contents.
Function CheckLauncherTarget
  StrCpy $LauncherTargetState "unsafe"
  ${GetParent} "$INSTDIR" $R2
  StrCpy $StableDir "$R2\${STABLE_LAUNCHER_SUBDIR}"
  System::Call 'kernel32::GetFileAttributesW(w "$StableDir")i.R0'
  IntCmp $R0 -1 clt_absent clt_exists clt_exists
clt_exists:
  !insertmacro TestReparsePoint "$StableDir" cltlink
  StrCmp $R3 "1" clt_done
  !insertmacro TestIsDirectory "$StableDir" cltisdir
  StrCmp $R3 "1" clt_probe clt_done
clt_probe:
  !insertmacro PathHasEntries "$StableDir" cltentries
  StrCmp $R4 "1" clt_owned clt_absent
clt_owned:
  !insertmacro TestLauncherOwned "$StableDir" cltown
  StrCmp $R3 "1" clt_mark_owned clt_done
clt_mark_owned:
  StrCpy $LauncherTargetState "owned"
  Goto clt_done
clt_absent:
  StrCpy $LauncherTargetState "absent"
clt_done:
FunctionEnd
!endif

Function .onInit
  ; The app's Restart and install is an attended handoff: it passes
  ; /CLIPPERPROGRESS so Setup draws its own progress window (MUI's only page is
  ; INSTFILES, so a normal run shows that page and no wizard prompts). /S always
  ; wins, keeping CLI, scripted and automatic callers silent, and installers
  ; older than this one ignore the unknown switch.
  ${GetParameters} $R0
  ${GetOptions} $R0 "/CLIPPERPROGRESS" $R1
  IfErrors oninit_progress_done
  IfSilent oninit_progress_done
  ; Close on completion instead of leaving a window that waits for a click
  ; before the app can reopen.
  SetAutoClose true
oninit_progress_done:
  ; Prefer the Add/Remove Programs location when it is real: the primary key
  ; can be left stale by a later /D install, so a confirmed uninstall location
  ; wins. Falls back to the primary key, then App Paths.
  !insertmacro FindRegistrableClipperDir oninit
  StrCmp $R7 "" done
  StrCpy $INSTDIR $R7
done:
FunctionEnd

; A previous install is only "present" when its Clipper.exe is really there.
; Older releases shipped without close_clipper.ps1; that must not look like
; "nothing to close" while the app is still running. This resolver never
; inspects or rewrites the live install directory.
Function ResolveOldInstall
  StrCpy $OldInstallDir ""
  StrCpy $OldInstallExe ""
  StrCpy $OwnedInstallDir "0"
  !insertmacro FindRegistrableClipperDir resolve
  StrCmp $R7 "" resolve_markers
  ; One install per user: a registry-backed install keeps its folder even if
  ; the command line passed /D, so an upgrade never creates a second copy.
  StrCpy $INSTDIR $R7
  StrCpy $OldInstallDir $R7
  StrCpy $OldInstallExe "$R7\Clipper.exe"
  StrCpy $OwnedInstallDir "1"
  Return
resolve_markers:
  ; No usable registry entry (legacy layout or cleaned keys). Require the
  ; PyInstaller bundle marker, several Clipper markers and the executable; a
  ; lone Clipper.exe, or a couple of common notice file names, is not ownership.
  !insertmacro CountClipperMarkers resolve
  StrCmp $R6 "1" 0 resolve_done
  IntCmp $R9 2 resolve_proven resolve_done resolve_proven
resolve_proven:
  IfFileExists "$INSTDIR\Clipper.exe" 0 resolve_done
  StrCpy $OldInstallDir "$INSTDIR"
  StrCpy $OldInstallExe "$INSTDIR\Clipper.exe"
  StrCpy $OwnedInstallDir "1"
resolve_done:
FunctionEnd

!macro InvokeCloseHelper
  ; The helper is extracted to $PLUGINSDIR, never into $INSTDIR, so a failed
  ; upgrade cannot leave a new helper inside a live installation. Running the
  ; bundled helper also covers upgrades from releases that did not ship one.
  nsExec::ExecToStack '"${POWERSHELL}" -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "$PLUGINSDIR\close_clipper.ps1" -InstallDir "$OldInstallDir" -LogPath "${CLOSE_LOG}"'
  Pop $0
  Pop $1
  DetailPrint "close_clipper.ps1 exit=$0"
!macroend

; Sets $CloseResult to "0" when no matching process remains (or when there is
; no previous install) and "1" when stopping Clipper could not be confirmed.
; It never falls back to taskkill by image name.
Function CloseClipper
  StrCpy $CloseResult "1"
  StrCmp $OldInstallDir "" close_none
  StrCmp $OldInstallExe "" close_none
  InitPluginsDir
  File /oname=$PLUGINSDIR\close_clipper.ps1 "desktop-dist\Clipper\close_clipper.ps1"
  DetailPrint "Closing Clipper from $OldInstallDir"
  !insertmacro InvokeCloseHelper
  StrCmp $0 "0" close_done
  ; One retry: a just-started PyInstaller process can miss WM_CLOSE.
  Sleep 1500
  !insertmacro InvokeCloseHelper
  StrCmp $0 "0" close_done
  DetailPrint "Clipper is still running or could not be verified as stopped; see ${CLOSE_LOG}"
  Return
close_done:
  StrCpy $CloseResult "0"
  Return
close_none:
  DetailPrint "No existing Clipper install found; nothing to close"
  StrCpy $CloseResult "0"
FunctionEnd

Section "Clipper" SecMain
  SetShellVarContext current
  Call ResolveOldInstall
  ; Refuse an existing non-empty folder that Clipper cannot prove it owns. This
  ; is checked before the close helper and before any write, so pointing Setup
  ; at an unrelated folder (for example with /D) changes nothing there. The
  ; folder is never marked owned and later recursed into.
  Call CheckInstallTarget
  StrCmp $InstallTargetState "unsafe" target_refused
!ifdef STABLE_LAUNCHER_DIR_SRC
  ; The launcher lives beside the install root; its target is checked with the
  ; same pre-write discipline so a foreign or linked folder is never adopted.
  Call CheckLauncherTarget
  StrCmp $LauncherTargetState "unsafe" launcher_target_refused
!endif
  Call CloseClipper
  StrCmp $CloseResult "0" close_ok
  ; Abort before touching files or registry entries: an upgrade over a running
  ; app can corrupt the payload or leave locked files behind.
  DetailPrint "Setup stopped before changing any files or registry entries."
  SetErrorLevel 2
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Clipper is still running and could not be closed automatically. Close Clipper, then run Setup again. No files were changed." /SD IDOK
  Abort
target_refused:
  DetailPrint "Setup stopped: $INSTDIR is not a confirmed Clipper installation and is not empty."
  SetErrorLevel 3
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "$INSTDIR already contains other files, and it is not a confirmed Clipper installation. Setup did not change anything there. Choose an empty folder or uninstall the other software first." /SD IDOK
  Abort
!ifdef STABLE_LAUNCHER_DIR_SRC
launcher_target_refused:
  DetailPrint "Setup stopped: $StableDir is not a safe launcher target."
  SetErrorLevel 4
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "$StableDir exists and is not a Clipper launcher folder (it holds other files, or it is a link). Nothing was written to that folder. Rename it as a backup - for example to $StableDir.backup - then run Setup again. Clipper only replaces launcher folders it created itself." /SD IDOK
  Abort
!endif
close_ok:
  SetOutPath "$INSTDIR"

  ; Remove only known Clipper-owned payload, and only when this is an existing
  ; Clipper install. Never wipe a user-chosen install directory recursively.
  StrCmp $InstallTargetState "owned" 0 cleanup_done
  Delete "$INSTDIR\Clipper.exe"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\README.txt"
  Delete "$INSTDIR\BUILD_INFO.txt"
  Delete "$INSTDIR\THIRD_PARTY_NOTICES.txt"
  Delete "$INSTDIR\FFMPEG_NOTICE.txt"
  Delete "$INSTDIR\COPYING.GPLv3.txt"
  Delete "$INSTDIR\close_clipper.ps1"
  ; Managed subfolders were verified as real folders (not links) above. Cleaning
  ; known payload paths instead of removing the folders preserves unrelated
  ; files a user may have put beside the app.
  !insertmacro CleanManagedSubdirs install "Call DeleteTreeSafe"

cleanup_done:
  File /r "desktop-dist\Clipper\*.*"

  WriteUninstaller "$INSTDIR\Uninstall.exe"

!ifdef STABLE_LAUNCHER_DIR_SRC
  ; Stable entry in its own folder BESIDE the install root (a sibling of
  ; $INSTDIR), so an interrupted swap of $INSTDIR cannot remove the recoverer.
  ; CheckLauncherTarget proved this target before any write: it is either absent
  ; or a real, non-linked folder carrying all three launcher markers.
  StrCmp $LauncherTargetState "owned" launcher_clean 0
  Goto launcher_write
launcher_clean:
  ; Remove only this launcher's known files and its own bundle tree. DeleteTreeSafe
  ; unlinks a link instead of following it, and unrelated files at the folder
  ; root survive.
  Delete "$StableDir\launcher.json"
  Delete "$StableDir\ClipperLauncher.exe"
  Delete "$StableDir\ClipperLauncher.build.json"
  Push "$StableDir\_internal"
  Call DeleteTreeSafe
launcher_write:
  ; Re-check immediately before writing: a folder swapped for a junction after
  ; the early probe must be refused, not written through.
  !insertmacro TestReparsePoint "$StableDir" launcherrelink
  StrCmp $R3 "1" launcher_link_refused
  ; File /r recurses, so the bundle's own _internal Python runtime is included; a
  ; flat CopyFiles "*.*" would drop it and leave a launcher that cannot start.
  CreateDirectory "$StableDir"
  SetOutPath "$StableDir"
  File /r "${STABLE_LAUNCHER_DIR_SRC}\*.*"
  SetOutPath "$INSTDIR"
  Goto launcher_config
launcher_link_refused:
  DetailPrint "Setup stopped: the launcher folder became a link during install."
  ; Distinct from the pre-write refusal: the main payload step already ran, so
  ; this must never be reported as exit 4 (which the app treats as untouched).
  SetErrorLevel 5
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "The Clipper launcher folder $StableDir was changed while Setup was running. Nothing was written to that folder. Rename it as a backup - for example to $StableDir.backup - then run Setup again." /SD IDOK
  Abort
launcher_config:

  ; Config carries runtime paths plus the opt-in recovery switch. Trusted keys
  ; are pinned inside the launcher binary at build time, so a config edit can
  ; neither introduce a key nor authorize recovery without one; the launcher
  ; forces recovery off when its binary has no pinned key.
  FileOpen $0 "$StableDir\launcher.json" w
  ${StrRep} $R1 "$INSTDIR" "\" "\\"
  ${StrRep} $R4 "${TRANSACTION_ROOT}" "\" "\\"
  FileWrite $0 '{$\r$\n'
  FileWrite $0 '  "schema": 1,$\r$\n'
  FileWrite $0 '  "install_dir": "$R1",$\r$\n'
  FileWrite $0 '  "transaction_root": "$R4",$\r$\n'
!ifdef RECOVERY_ENABLED
  !if "${RECOVERY_ENABLED}" == "true"
  FileWrite $0 '  "recovery_enabled": true,$\r$\n'
  !endif
!endif
  FileWrite $0 '  "exe_name": "Clipper.exe"$\r$\n'
  FileWrite $0 '}$\r$\n'
  FileClose $0

  CreateShortCut "$SMPROGRAMS\Clipper.lnk" "$StableDir\ClipperLauncher.exe" "route"
  CreateShortCut "$DESKTOP\Clipper.lnk" "$StableDir\ClipperLauncher.exe" "route"
!else
  CreateShortCut "$SMPROGRAMS\Clipper.lnk" "$INSTDIR\${APPEXE}"
  CreateShortCut "$DESKTOP\Clipper.lnk" "$INSTDIR\${APPEXE}"
!endif

  WriteRegStr HKCU "Software\Clipper" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "Software\Clipper" "Version" "${VERSION}"
!ifdef STABLE_LAUNCHER_DIR_SRC
  WriteRegStr HKCU "Software\Clipper" "StableLauncherDir" "$StableDir"
!endif
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe" "" "$INSTDIR\${APPEXE}"

  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "DisplayName" "Clipper"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "DisplayIcon" "$INSTDIR\${APPEXE}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "URLInfoAbout" "${APPURL}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper" "NoRepair" 1
SectionEnd

; Uninstaller-side counterpart of ResolveOldInstall. $INSTDIR in the
; uninstaller is the recorded installation folder, so that folder is preferred;
; the registry is only a fallback for legacy layouts.
Function un.ResolveOldInstall
  StrCpy $OldInstallDir ""
  StrCpy $OldInstallExe ""
  IfFileExists "$INSTDIR\Clipper.exe" 0 un_resolve_registry
  StrCpy $OldInstallDir "$INSTDIR"
  StrCpy $OldInstallExe "$INSTDIR\Clipper.exe"
  Return
un_resolve_registry:
  ReadRegStr $0 HKCU "Software\Clipper" "InstallDir"
  StrCmp $0 "" un_resolve_done
  StrCmp $0 "$INSTDIR" 0 un_resolve_done
  IfFileExists "$0\Clipper.exe" 0 un_resolve_done
  StrCpy $OldInstallDir $0
  StrCpy $OldInstallExe "$0\Clipper.exe"
un_resolve_done:
FunctionEnd

; Sets $0 to "1" only when $INSTDIR is a proven Clipper installation.
; A bare Clipper.exe name, a stray Uninstall.exe, or a copied uninstaller
; beside an unrelated homonym is never enough on its own.
Function un.VerifyOwnedInstallDir
  StrCpy $0 "0"
  ; Registry-backed ownership first; the uninstall entry outranks a stale
  ; primary key, and both must actually point at $INSTDIR.
  !insertmacro FindRegistrableClipperDir unverify
  StrCmp $R7 "" un_verify_markers
  StrCmp $R7 "$INSTDIR" 0 un_verify_done
  StrCpy $0 "1"
  Return
un_verify_markers:
  ; Legacy/no-registry install: require the executable, the PyInstaller bundle
  ; marker and several Clipper markers, so an unrelated Clipper.exe in a
  ; user-chosen folder - or a folder sharing only notice file names - is refused.
  IfFileExists "$INSTDIR\Clipper.exe" 0 un_verify_done
  !insertmacro CountClipperMarkers unverify
  StrCmp $R6 "1" 0 un_verify_done
  IntCmp $R9 2 un_verify_ok un_verify_done un_verify_ok
un_verify_ok:
  StrCpy $0 "1"
un_verify_done:
FunctionEnd

Function un.CloseClipper
  StrCpy $CloseResult "1"
  StrCmp $OldInstallDir "" close_none
  StrCmp $OldInstallExe "" close_none
  InitPluginsDir
  File /oname=$PLUGINSDIR\close_clipper.ps1 "desktop-dist\Clipper\close_clipper.ps1"
  DetailPrint "Closing Clipper from $OldInstallDir"
  !insertmacro InvokeCloseHelper
  StrCmp $0 "0" close_done
  Sleep 1500
  !insertmacro InvokeCloseHelper
  StrCmp $0 "0" close_done
  DetailPrint "Clipper is still running or could not be verified as stopped; see ${CLOSE_LOG}"
  Return
close_done:
  StrCpy $CloseResult "0"
  Return
close_none:
  DetailPrint "No existing Clipper install found; nothing to close"
  StrCpy $CloseResult "0"
FunctionEnd

Section "Uninstall"
  SetShellVarContext current
  ; Refuse to delete from a folder that is not a confirmed Clipper install.
  Call un.VerifyOwnedInstallDir
  StrCmp $0 "1" un_owned
  DetailPrint "Uninstall stopped: this folder is not a confirmed Clipper installation."
  SetErrorLevel 2
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "This uninstaller is not inside a Clipper installation folder, so nothing was removed. Delete the folder manually if it is a leftover copy." /SD IDOK
  Abort
un_owned:
  Call un.ResolveOldInstall
  Call un.CloseClipper
  StrCmp $CloseResult "0" un_close_ok
  ; Abort before removing shortcuts, registry keys, or files.
  DetailPrint "Uninstall stopped before removing anything because Clipper could not be closed."
  SetErrorLevel 2
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Clipper is still running and could not be closed automatically. Close Clipper, then run the uninstaller again. Nothing was removed." /SD IDOK
  Abort
un_close_ok:
  Sleep 1000
  Delete "$DESKTOP\Clipper.lnk"
  Delete "$SMPROGRAMS\Clipper.lnk"
!ifdef STABLE_LAUNCHER_DIR_SRC
  ; Recompute the same sibling folder from $INSTDIR. A link is never followed,
  ; and only a folder carrying all three launcher markers is treated as ours;
  ; anything else (a user folder named ClipperLauncher, or a redirected path) is
  ; left byte-for-byte untouched. The bundle tree is removed with the reparse-safe
  ; helper, and the folder itself only when it is empty.
  ${un.GetParent} "$INSTDIR" $R2
  StrCpy $StableDir "$R2\${STABLE_LAUNCHER_SUBDIR}"
  !insertmacro TestReparsePoint "$StableDir" unlauncherlink
  StrCmp $R3 "1" un_launcher_done
  !insertmacro TestLauncherOwned "$StableDir" unlauncherown
  StrCmp $R3 "1" 0 un_launcher_done
  Delete "$StableDir\launcher.json"
  Delete "$StableDir\ClipperLauncher.exe"
  Push "$StableDir\_internal"
  Call un.DeleteTreeSafe
  Delete "$StableDir\ClipperLauncher.build.json"
  RMDir "$StableDir"
un_launcher_done:
!endif
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Clipper"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\App Paths\Clipper.exe"
  DeleteRegKey HKCU "Software\Clipper"
  DeleteRegKey HKCU "Software\hatermedia\Clipper"
  DeleteRegKey /ifempty HKCU "Software\hatermedia"
  Delete "$INSTDIR\Clipper.exe"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\README.txt"
  Delete "$INSTDIR\BUILD_INFO.txt"
  Delete "$INSTDIR\THIRD_PARTY_NOTICES.txt"
  Delete "$INSTDIR\FFMPEG_NOTICE.txt"
  Delete "$INSTDIR\COPYING.GPLv3.txt"
  Delete "$INSTDIR\close_clipper.ps1"
  ; Same payload-scoped removal as the installer: known files are deleted, a
  ; file added by the user beside them stays, and a reparse point is unlinked
  ; instead of being walked into. The folder itself is only removed when empty.
  !insertmacro CleanManagedSubdirs uninstall "Call un.DeleteTreeSafe"
  RMDir "$INSTDIR"
SectionEnd


