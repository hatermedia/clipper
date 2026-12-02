; Clipper native Windows installer (per-user, no admin)
Unicode true
!include "MUI2.nsh"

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
!define MUI_FINISHPAGE_RUN "$INSTDIR\Clipper.exe"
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
Var OldInstallDir
Var OldInstallExe
Var OwnedInstallDir
Var CloseResult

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
!macro CountClipperMarkers PREFIX
  StrCpy $R9 "0"
  IfFileExists "$INSTDIR\_internal\clipper\assets\game_titles.json" 0 +2
    IntOp $R9 $R9 + 1
  IfFileExists "$INSTDIR\_internal\clipper\__init__.py" 0 +2
    IntOp $R9 $R9 + 1
  IfFileExists "$INSTDIR\COPYING.GPLv3.txt" 0 +2
    IntOp $R9 $R9 + 1
  IfFileExists "$INSTDIR\FFMPEG_NOTICE.txt" 0 +2
    IntOp $R9 $R9 + 1
  IfFileExists "$INSTDIR\close_clipper.ps1" 0 +2
    IntOp $R9 $R9 + 1
!macroend

Function .onInit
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
  ; No usable registry entry (legacy layout or cleaned keys). Require several
  ; Clipper markers and the executable; a lone Clipper.exe is not ownership.
  !insertmacro CountClipperMarkers resolve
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
  Call CloseClipper
  StrCmp $CloseResult "0" close_ok
  ; Abort before touching files or registry entries: an upgrade over a running
  ; app can corrupt the payload or leave locked files behind.
  DetailPrint "Setup stopped before changing any files or registry entries."
  SetErrorLevel 2
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Clipper is still running and could not be closed automatically. Close Clipper, then run Setup again. No files were changed." /SD IDOK
  Abort
close_ok:
  SetOutPath "$INSTDIR"

  ; Remove only known Clipper-owned files/directories, and only when this is
  ; an existing Clipper install. Never wipe a user-chosen install directory
  ; recursively.
  StrCmp $OwnedInstallDir "1" 0 cleanup_done
  Delete "$INSTDIR\Clipper.exe"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\README.txt"
  Delete "$INSTDIR\BUILD_INFO.txt"
  Delete "$INSTDIR\THIRD_PARTY_NOTICES.txt"
  Delete "$INSTDIR\FFMPEG_NOTICE.txt"
  Delete "$INSTDIR\COPYING.GPLv3.txt"
  Delete "$INSTDIR\close_clipper.ps1"
  RMDir /r "$INSTDIR\_internal"
  RMDir /r "$INSTDIR\bin"
  RMDir /r "$INSTDIR\licenses"

cleanup_done:
  File /r "desktop-dist\Clipper\*.*"

  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateShortCut "$SMPROGRAMS\Clipper.lnk" "$INSTDIR\${APPEXE}"
  CreateShortCut "$DESKTOP\Clipper.lnk" "$INSTDIR\${APPEXE}"

  WriteRegStr HKCU "Software\Clipper" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "Software\Clipper" "Version" "${VERSION}"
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
  ; Legacy/no-registry install: require the executable plus several Clipper
  ; markers, so an unrelated Clipper.exe in a user-chosen folder is refused.
  IfFileExists "$INSTDIR\Clipper.exe" 0 un_verify_done
  !insertmacro CountClipperMarkers unverify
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
  RMDir /r "$INSTDIR\_internal"
  RMDir /r "$INSTDIR\bin"
  RMDir /r "$INSTDIR\licenses"
  RMDir "$INSTDIR"
SectionEnd
