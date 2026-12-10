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

; Automatic-Setup transaction interlock (compile-time opt-in).
;
; A compliant signed Setup takes the same advisory byte-0 kernel lock as
; update_activate.transaction_lock: <transaction_root>\transaction.lock, one
; byte at offset 0, exclusive, non-blocking. The OS owns the lock, so a crashed
; Setup releases it; there is no TTL and no process liveness heuristic.
;
; The lock alone is not the handshake. The automatic helper validates identity
; under the lock, writes a durable claim, releases the lock, and then starts
; Setup with /CLIPPERCLAIM=<id>. Setup re-takes the lock, asserts the claim
; against its own target version and install root, and only then writes
; anything. Claim file, one value per line, written under the lock and flushed:
;
;   clipper-setup-claim/1
;   <claim_id, 32 characters>
;   <base_version>
;   <target_version>
;   <installer_sha256, 64 lowercase hex characters>
;   <envelope_sha256, 64 lowercase hex characters>
;   <install_root, exactly the installed install folder>
;   <transaction_root, exactly the state folder locked here>
;
; Two encodings are accepted, detected from the first two bytes (a UTF-16LE
; "c" is 0x63 0x00):
;
; * UTF-16LE without a BOM: preferred, and the only form that can carry a
;   non-ASCII install or state path exactly. FileReadUTF16LE compares wide
;   strings, so the path round-trips.
; * ASCII: the legacy/compat helper form. It is only safe when every value is
;   printable ASCII; the helper must refuse to use it for any non-ASCII path,
;   because the ANSI conversion is code-page dependent. Setup still compares
;   the converted value with its own Unicode $INSTDIR, so a mismatch refuses.
;
; A BOM, UTF-8, UTF-16BE or any other encoding does not match the magic line
; and is refused (exit 7) rather than guessed at; the user can always run
; Setup manually from Downloads.
;
; A malformed, missing or mismatched claim refuses the run; it never falls
; back to the unattended manual route. A manual Setup may repair an orphaned
; record only after a verified complete install, by moving the records into
; <transaction_root>\quarantine (never deleting them) and only while it holds
; the lock.
;
; Build tooling enables this define only with -SetupInterlock, for a release
; whose automatic helper takes the lock, writes the claim and releases the lock
; before starting Setup. A helper that still holds transaction.lock across
; Start-Process would make every automatic run refuse before any write, so the
; define must not be enabled for such a build.
;
; Exit split: 6 lock unavailable (pre-write), 7 claim/precondition refused
; (pre-write), 8 install complete but the durable record could not be
; quarantined (late; the app must stay paused).
!ifdef CLIPPER_SETUP_INTERLOCK
  !ifndef TRANSACTION_ROOT
    !error "CLIPPER_SETUP_INTERLOCK requires TRANSACTION_ROOT (runtime state root)."
  !endif
  !define TX_LOCK_NAME "transaction.lock"
  !define TX_MARKER_NAME "setup-interlock.json"
  !define TX_CLAIM_NAME "setup-claim.txt"
  !define TX_JOURNAL_NAME "activation.json"
  !define TX_QUARANTINE_DIR "quarantine"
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
; Compile-time evidence for release tooling. This key exists only when the
; interlock code below is compiled in, and it lives in the installer's PE
; version resource, so it is covered by the installer's signed SHA-256.
; prepare_compact_release.py refuses to advertise setup_interlock_protocol
; unless this exact marker is present in the exact signed installer. Rename it
; only together with update_manifest.SETUP_INTERLOCK_MARKER.
!ifdef CLIPPER_SETUP_INTERLOCK
  VIAddVersionKey "ClipperSetupInterlockProtocol1" "1"
!endif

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
!ifdef CLIPPER_SETUP_INTERLOCK
  Var TxLockRoot
  Var TxLockHandle
  Var TxLockOverlapped
  Var TxLockState
  Var TxClaimMode
  Var TxClaimId
  Var TxClaimEncoding
  Var TxResidue
  Var TxInterlockState
  Var TxRunId
!endif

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

!ifdef CLIPPER_SETUP_INTERLOCK
; Sets $R3 to "1" when the path exists (file, directory or link), else "0".
; GetFileAttributesW does not follow a reparse point, and a missing path
; returns -1, so this handles a directory planted at a record name.
!macro TestPathExists PATH PREFIX
  StrCpy $R3 "0"
  System::Call 'kernel32::GetFileAttributesW(w "${PATH}")i.R0'
  IntCmp $R0 -1 ${PREFIX}_done
  StrCpy $R3 "1"
${PREFIX}_done:
!macroend

; Reads one claim line in the detected encoding. The helper may write UTF-16LE
; (preferred, supports every path) or ASCII (legacy, printable-ASCII paths
; only); Setup never guesses per line. FileRead and FileReadUTF16LE keep the
; line terminator (a lone LF or the CRLF pair; see NSIS exec.c EW_FGETS /
; EW_FGETWS), so the terminator is removed here before any field comparison.
; Only the terminator is removed: leading/trailing field whitespace is part of
; the value and is preserved. PREFIX must be unique per invocation because
; these labels are global to the compiled script.
!macro ClaimLine HANDLE OUT PREFIX
  StrCmp $TxClaimEncoding "utf16" 0 ${PREFIX}_ansi
  FileReadUTF16LE ${HANDLE} ${OUT}
  Goto ${PREFIX}_trim
${PREFIX}_ansi:
  FileRead ${HANDLE} ${OUT}
${PREFIX}_trim:
  ; Strip one LF first, then one CR, so both LF and CRLF are handled. $2 is
  ; scratch here; the caller's normalised install root is left untouched.
  StrCpy $2 ${OUT} 1 -1
  StrCmp $2 "$\n" 0 ${PREFIX}_cr
  StrCpy ${OUT} ${OUT} -1
  StrCpy $2 ${OUT} 1 -1
${PREFIX}_cr:
  StrCmp $2 "$\r" 0 ${PREFIX}_done
  StrCpy ${OUT} ${OUT} -1
${PREFIX}_done:
!macroend

; Sets $0 to "1" when $TxLockRoot is an absolute local drive path. A relative
; path or a UNC share is refused: Setup only ever locks a per-user state folder.
Function ValidateTransactionRoot
  StrCpy $0 "0"
  StrLen $1 $TxLockRoot
  IntCmp $1 3 vtxr_done
  StrCpy $2 $TxLockRoot 1 1
  StrCmp $2 ":" 0 vtxr_done
  StrCpy $2 $TxLockRoot 1 2
  StrCmp $2 "\" 0 vtxr_done
  StrCpy $2 $TxLockRoot 2 0
  StrCmp $2 "\\" vtxr_done
  StrCpy $0 "1"
vtxr_done:
FunctionEnd

; Takes the shared byte-0 lock. Mirrors update_activate.transaction_lock: the
; lock file is opened read/write with read/write sharing, grown to one byte
; when empty (msvcrt.locking locks an existing byte), and byte 0 is locked
; exclusively via LockFileEx + LOCKFILE_FAIL_IMMEDIATELY. LockFile itself can
; wait for the lock, so it is deliberately not used.
;
; $TxLockState: ok | busy | error. The memory block is a zeroed OVERLAPPED
; (offsets 0) that is reused for UnlockFileEx. The second use as WriteFile's
; byte-count pointer is safe: the kernel reads the source byte before writing
; the count, and the byte's value is irrelevant.
Function AcquireTransactionLock
  StrCpy $TxLockState "error"
  StrCmp $TxLockHandle "" txacq_fresh
  StrCpy $TxLockState "ok"
  Return
txacq_fresh:
  CreateDirectory "$TxLockRoot"
  ; Zeroed 32-byte block (LocalAlloc LPTR): OVERLAPPED with offset 0, also used
  ; as the 1-byte source and as WriteFile's byte-count pointer.
  System::Call 'kernel32::LocalAlloc(i 0x40, i 32) p .R1'
  IntCmp $R1 0 txacq_nomem
  StrCpy $TxLockOverlapped $R1
  System::Call 'kernel32::CreateFileW(w "$TxLockRoot\${TX_LOCK_NAME}", i 0xC0000000, i 0x3, p 0, i 4, i 0x80, p 0) p .R2'
  ; GetFileType is the validity probe: FILE_TYPE_DISK (1) only for a usable
  ; disk-file handle, so no signed comparison against INVALID_HANDLE_VALUE.
  System::Call 'kernel32::GetFileType(p R2) i .R3'
  IntCmp $R3 1 0 txacq_close txacq_close
  ; A zero-length lock file gets its byte before locking, like the Python owner.
  System::Call 'kernel32::SetFilePointer(p R2, i 0, p 0, i 2) i .R3'
  IntCmp $R3 -1 txacq_close
  IntCmp $R3 0 txacq_write txacq_lock txacq_lock
txacq_write:
  System::Call 'kernel32::WriteFile(p R2, p R1, i 1, p R1, p 0) i .R3'
  IntCmp $R3 0 txacq_close
  System::Call 'kernel32::FlushFileBuffers(p R2) i .R3'
txacq_lock:
  System::Call 'kernel32::SetFilePointer(p R2, i 0, p 0, i 0) i .R3'
  System::Call 'kernel32::LockFileEx(p R2, i 0x3, i 0, i 1, i 0, p R1) i .R3'
  IntCmp $R3 0 txacq_busy txacq_ok txacq_ok
txacq_ok:
  StrCpy $TxLockHandle $R2
  StrCpy $TxLockState "ok"
  Return
txacq_busy:
  StrCpy $TxLockState "busy"
txacq_close:
  System::Call 'kernel32::CloseHandle(p R2) i .R3'
txacq_nomem:
  StrCmp $TxLockOverlapped "" +2
    System::Call 'kernel32::LocalFree(p $TxLockOverlapped) i .R3'
  StrCpy $TxLockOverlapped ""
FunctionEnd

; Releases the byte lock (if held) and the OVERLAPPED block. A no-op when no
; lock was taken; the OS also drops the lock if Setup dies.
Function ReleaseTransactionLock
  StrCmp $TxLockHandle "" txrel_done
  StrCmp $TxLockOverlapped "" txrel_close
  System::Call 'kernel32::UnlockFileEx(p $TxLockHandle, i 0, i 1, i 0, p $TxLockOverlapped) i .R3'
txrel_close:
  System::Call 'kernel32::CloseHandle(p $TxLockHandle) i .R3'
  StrCpy $TxLockHandle ""
  StrCmp $TxLockOverlapped "" +2
    System::Call 'kernel32::LocalFree(p $TxLockOverlapped) i .R3'
  StrCpy $TxLockOverlapped ""
txrel_done:
FunctionEnd

; Resolves and validates the state root, then takes the lock only when that
; folder already exists. A first install has no compact state to serialize
; with, so nothing is created for it. A claim can only have been written into
; an existing folder, so a missing root in claim mode is an error (exit 6).
Function PrepareTransactionInterlock
  StrCpy $TxLockState "none"
  StrCpy $TxInterlockState "ok"
  StrCpy $TxResidue "0"
  System::Call 'kernel32::GetCurrentProcessId() i .R0'
  StrCpy $TxRunId $R0
  StrCpy $TxLockRoot "${TRANSACTION_ROOT}"
  ; Strip one trailing separator so every composed path has one separator.
  StrCpy $1 $TxLockRoot 1 -1
  StrCmp $1 "\" 0 txprep_normalized
  StrLen $2 $TxLockRoot
  IntCmp $2 3 txprep_normalized
  StrCpy $TxLockRoot $TxLockRoot -1
txprep_normalized:
  Call ValidateTransactionRoot
  StrCmp $0 "1" txprep_valid
  StrCpy $TxLockState "error"
  Return
txprep_valid:
  !insertmacro TestPathExists "$TxLockRoot" txpreproot
  StrCmp $R3 "1" txprep_exists txprep_absent
txprep_exists:
  !insertmacro TestReparsePoint "$TxLockRoot" txpreprootlink
  StrCmp $R3 "1" txprep_badroot
  Call AcquireTransactionLock
  Return
txprep_badroot:
  StrCpy $TxLockState "error"
  Return
txprep_absent:
  StrCmp $TxClaimMode "1" 0 txprep_done
  StrCpy $TxLockState "error"
txprep_done:
FunctionEnd

; Detects the claim encoding from the first two bytes. UTF-16LE starts with
; "c\0" (0x63 0x00); everything else is treated as ASCII and will fail the
; magic-line check unless it really is. Refusing an unknown encoding here is
; deliberately stricter than trying several decoders.
Function DetectTransactionClaimEncoding
  StrCpy $TxClaimEncoding "ansi"
  ClearErrors
  FileOpen $0 "$TxLockRoot\${TX_CLAIM_NAME}" r
  IfErrors txenc_done
  FileReadByte $0 $1
  FileReadByte $0 $2
  FileClose $0
  StrCmp $1 99 0 txenc_done
  StrCmp $2 0 0 txenc_done
  StrCpy $TxClaimEncoding "utf16"
txenc_done:
FunctionEnd

; Asserts the helper's durable handshake while the lock is held and before any
; mutation. Every field must agree with this installer and this install; a
; missing, malformed or mismatched claim is refused (exit 7), never downgraded
; to the manual route. On the manual route, any interlock record marks the
; install as repair-on-success only: nothing is removed until a verified
; complete install.
Function AssertTransactionClaim
  StrCpy $TxInterlockState "ok"
  StrCmp $TxClaimMode "1" txclaim_mode
  !insertmacro TestPathExists "$TxLockRoot\${TX_MARKER_NAME}" txclaim_manual_marker
  StrCmp $R3 "1" 0 txclaim_manual_claim
  StrCpy $TxResidue "1"
txclaim_manual_claim:
  !insertmacro TestPathExists "$TxLockRoot\${TX_CLAIM_NAME}" txclaim_manual_done
  StrCmp $R3 "1" 0 txclaim_manual_done
  StrCpy $TxResidue "1"
txclaim_manual_done:
  Goto txclaim_done
txclaim_mode:
  StrCmp $TxLockState "ok" 0 txclaim_refused
  StrCmp $OldInstallDir "" txclaim_refused
  StrCmp $OldInstallDir "$INSTDIR" 0 txclaim_refused
  StrCmp $TxClaimId "" txclaim_refused
  ; Compare the installed folder without a trailing separator. StrCmp is
  ; case-insensitive; the helper must write the path Setup recorded.
  StrCpy $3 "$INSTDIR"
  StrCpy $2 $3 1 -1
  StrCmp $2 "\" 0 txclaim_root_norm
  StrLen $2 $3
  IntCmp $2 3 txclaim_root_norm
  StrCpy $3 $3 -1
txclaim_root_norm:
  !insertmacro TestPathExists "$TxLockRoot\${TX_MARKER_NAME}" txclaim_marker
  StrCmp $R3 "1" 0 txclaim_refused
  !insertmacro TestPathExists "$TxLockRoot\${TX_CLAIM_NAME}" txclaim_claim
  StrCmp $R3 "1" 0 txclaim_refused
  !insertmacro TestReparsePoint "$TxLockRoot\${TX_CLAIM_NAME}" txclaim_link
  StrCmp $R3 "1" txclaim_refused
  Call DetectTransactionClaimEncoding
  ClearErrors
  FileOpen $0 "$TxLockRoot\${TX_CLAIM_NAME}" r
  IfErrors txclaim_refused
  !insertmacro ClaimLine $0 $1 txclaim_magic
  StrCmp $1 "clipper-setup-claim/1" 0 txclaim_close_refused
  !insertmacro ClaimLine $0 $1 txclaim_id
  StrCmp $1 "$TxClaimId" 0 txclaim_close_refused
  StrLen $2 $1
  IntCmp $2 32 0 txclaim_close_refused txclaim_close_refused
  !insertmacro ClaimLine $0 $1 txclaim_base
  StrCmp $1 "" txclaim_close_refused
  !insertmacro ClaimLine $0 $1 txclaim_target
  StrCmp $1 "${VERSION}" 0 txclaim_close_refused
  !insertmacro ClaimLine $0 $1 txclaim_installer
  StrLen $2 $1
  IntCmp $2 64 0 txclaim_close_refused txclaim_close_refused
  !insertmacro ClaimLine $0 $1 txclaim_envelope
  StrLen $2 $1
  IntCmp $2 64 0 txclaim_close_refused txclaim_close_refused
  !insertmacro ClaimLine $0 $1 txclaim_root
  StrCmp $1 "$3" 0 txclaim_close_refused
  !insertmacro ClaimLine $0 $1 txclaim_txroot
  StrCmp $1 "$TxLockRoot" 0 txclaim_close_refused
  FileClose $0
  StrCpy $TxResidue "1"
  Goto txclaim_done
txclaim_close_refused:
  FileClose $0
txclaim_refused:
  StrCpy $TxInterlockState "refused"
txclaim_done:
FunctionEnd

; Proven complete install: the payload markers are present, the uninstaller was
; written, the launcher (when provisioned) is complete, and the recorded
; version is this one. This is presence-level proof of this Setup run, on top
; of the helper's digest check of the installer bytes; it is never used to
; excuse a write.
Function VerifyInstallComplete
  StrCpy $0 "0"
  IfFileExists "$INSTDIR\Clipper.exe" 0 txver_done
  IfFileExists "$INSTDIR\Uninstall.exe" 0 txver_done
  IfFileExists "$INSTDIR\BUILD_INFO.txt" 0 txver_done
  IfFileExists "$INSTDIR\_internal\clipper\__init__.py" 0 txver_done
  ReadRegStr $1 HKCU "Software\Clipper" "Version"
  StrCmp $1 "${VERSION}" 0 txver_done
!ifdef STABLE_LAUNCHER_DIR_SRC
  IfFileExists "$StableDir\ClipperLauncher.exe" 0 txver_done
  IfFileExists "$StableDir\launcher.json" 0 txver_done
  IfFileExists "$StableDir\ClipperLauncher.build.json" 0 txver_done
!endif
  StrCpy $0 "1"
txver_done:
FunctionEnd

; $R1 = source record, $R2 = preferred quarantine destination. $0 = 0 moved
; or absent, 1 refused. A directory, link or failed rename at the record path
; is left in place so the app stays paused instead of losing the evidence. A
; free destination name is chosen first so an older quarantined record with a
; recycled pid can never be overwritten.
Function QuarantineStateFile
  StrCpy $0 "0"
  !insertmacro TestPathExists "$R1" txqsf_probe
  StrCmp $R3 "1" txqsf_exists
  Return
txqsf_exists:
  !insertmacro TestIsDirectory "$R1" txqsfdir
  StrCmp $R3 "1" txqsf_fail
  !insertmacro TestReparsePoint "$R1" txqsflink
  StrCmp $R3 "1" txqsf_fail
  StrCpy $3 "$R2"
  StrCpy $2 "0"
txqsf_pick:
  !insertmacro TestPathExists "$3" txqsf_pick_done
  StrCmp $R3 "1" 0 txqsf_move
  IntOp $2 $2 + 1
  IntCmp $2 20 txqsf_fail
  StrCpy $3 "$R2.$2"
  Goto txqsf_pick
txqsf_move:
  Rename "$R1" "$3"
  !insertmacro TestPathExists "$R1" txqsf_after
  StrCmp $R3 "1" txqsf_fail
  Return
txqsf_fail:
  StrCpy $0 "1"
FunctionEnd

; Moves the name-stable records out of the blocking path without deleting them
; and without following a link. Only Clipper's own state folder is touched; the
; install tree and every other file are left alone. Order: journal and claim
; first, marker last, so a partial cleanup can never look safe.
Function QuarantineTransactionResidue
  StrCpy $0 "0"
  StrCpy $1 "$TxLockRoot\${TX_QUARANTINE_DIR}"
  !insertmacro TestPathExists "$1" txq_probe_dir
  StrCmp $R3 "1" txq_have_dir
  CreateDirectory "$1"
  !insertmacro TestPathExists "$1" txq_probe_created
  StrCmp $R3 "1" txq_have_dir
  StrCpy $0 "1"
  Return
txq_have_dir:
  !insertmacro TestReparsePoint "$1" txq_link
  StrCmp $R3 "1" txq_fail
  StrCpy $R1 "$TxLockRoot\${TX_JOURNAL_NAME}"
  StrCpy $R2 "$1\activation.$TxRunId.json"
  Call QuarantineStateFile
  StrCmp $0 "0" 0 txq_fail
  StrCpy $R1 "$TxLockRoot\${TX_CLAIM_NAME}"
  StrCpy $R2 "$1\setup-claim.$TxRunId.txt"
  Call QuarantineStateFile
  StrCmp $0 "0" 0 txq_fail
  StrCpy $R1 "$TxLockRoot\${TX_MARKER_NAME}"
  StrCpy $R2 "$1\setup-interlock.$TxRunId.json"
  Call QuarantineStateFile
  StrCmp $0 "0" 0 txq_fail
  Return
txq_fail:
  StrCpy $0 "1"
FunctionEnd

; Runs only on the success path, while the lock is still held. A claim run
; cannot have a journal (the helper proved it absent under the same lock), so
; one appearing later is treated as residue, not repaired. A manual run may
; quarantine a stale journal, claim and marker after the install is verified
; complete. Any doubt leaves every record in place (exit 8).
Function CompleteTransactionInterlock
  StrCmp $TxLockState "ok" 0 txfin_done
  StrCmp $TxResidue "1" 0 txfin_done
  Call VerifyInstallComplete
  StrCmp $0 "1" 0 txfin_residue
  !insertmacro TestPathExists "$TxLockRoot\${TX_JOURNAL_NAME}" txfin_journal
  StrCmp $R3 "1" 0 txfin_quarantine
  StrCmp $TxClaimMode "1" txfin_residue
txfin_quarantine:
  Call QuarantineTransactionResidue
  StrCmp $0 "0" 0 txfin_residue
  ; The block must really be gone; a record that survived (for example a
  ; directory at the marker name) keeps the app paused.
  !insertmacro TestPathExists "$TxLockRoot\${TX_MARKER_NAME}" txfin_marker
  StrCmp $R3 "1" txfin_residue
  Goto txfin_done
txfin_residue:
  StrCpy $TxInterlockState "residue"
txfin_done:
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
!ifdef CLIPPER_SETUP_INTERLOCK
  ; The automatic helper passes the id of the claim it wrote under the lock.
  ; Any other value/scheme stays on the manual route; a present but malformed
  ; switch is still claim mode, so it is refused rather than silently
  ; downgraded.
  StrCpy $TxClaimMode "0"
  StrCpy $TxClaimId ""
  ${GetOptions} $R0 "/CLIPPERCLAIM" $R1
  IfErrors oninit_claim_done
  StrCpy $TxClaimMode "1"
  StrCpy $R2 $R1 1
  StrCmp $R2 "=" 0 oninit_claim_done
  StrCpy $TxClaimId $R1 32 1
oninit_claim_done:
!endif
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
!ifdef CLIPPER_SETUP_INTERLOCK
  ; Take the shared transaction lock before reading or writing any install
  ; state, so an in-flight compact activation cannot be observed half-applied.
  Call PrepareTransactionInterlock
  StrCmp $TxLockState "busy" interlock_lock_failed
  StrCmp $TxLockState "error" interlock_lock_failed
!endif
  Call ResolveOldInstall
!ifdef CLIPPER_SETUP_INTERLOCK
  ; The claim is asserted while the lock is held and before the target checks,
  ; the close helper and every payload/registry write.
  Call AssertTransactionClaim
  StrCmp $TxInterlockState "refused" interlock_claim_refused
!endif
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
!ifdef CLIPPER_SETUP_INTERLOCK
  Call ReleaseTransactionLock
!endif
  SetErrorLevel 2
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Clipper is still running and could not be closed automatically. Close Clipper, then run Setup again. No files were changed." /SD IDOK
  Abort
target_refused:
!ifdef CLIPPER_SETUP_INTERLOCK
  Call ReleaseTransactionLock
!endif
  DetailPrint "Setup stopped: $INSTDIR is not a confirmed Clipper installation and is not empty."
  SetErrorLevel 3
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "$INSTDIR already contains other files, and it is not a confirmed Clipper installation. Setup did not change anything there. Choose an empty folder or uninstall the other software first." /SD IDOK
  Abort
!ifdef STABLE_LAUNCHER_DIR_SRC
launcher_target_refused:
!ifdef CLIPPER_SETUP_INTERLOCK
  Call ReleaseTransactionLock
!endif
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
!ifdef CLIPPER_SETUP_INTERLOCK
  ; The payload step already ran; this is a late refusal, never exit 4/6/7.
  ; Keep the claim and marker in place so the app stays paused.
  Call ReleaseTransactionLock
!endif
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
!ifdef CLIPPER_SETUP_INTERLOCK
  ; Last step while the lock is still held. Because only Setup could write
  ; between the claim check and here, a verified complete install is what makes
  ; clearing the durable record safe; a refusal or partial install never
  ; reaches this point. Release happens on every path.
  Call CompleteTransactionInterlock
  StrCmp $TxInterlockState "residue" interlock_residue
  Call ReleaseTransactionLock
  Goto interlock_done
interlock_residue:
  ; The install completed but the blocking record could not be quarantined.
  ; Never report success and never let the helper relaunch into a paused app.
  Call ReleaseTransactionLock
  DetailPrint "Setup installed Clipper but could not clear the update interlock record."
  SetErrorLevel 8
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Clipper was installed, but its update record could not be cleared, so Clipper will stay paused until this is resolved. Contact support." /SD IDOK
  Abort
interlock_lock_failed:
  ; No lock, no mutation. The state folder was held by a live owner, could not
  ; be opened, or this build's root is unusable.
  Call ReleaseTransactionLock
  DetailPrint "Setup stopped: the Clipper update lock is held or unusable."
  SetErrorLevel 6
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Another Clipper update or launch is in progress, or its update folder is unavailable. Nothing was changed. Close Clipper, then run Setup again." /SD IDOK
  Abort
interlock_claim_refused:
  ; A claim-mode caller must prove the hand-off; a missing or mismatched
  ; claim never becomes a manual install. Nothing was written.
  Call ReleaseTransactionLock
  DetailPrint "Setup stopped: the automatic update hand-off could not be verified."
  SetErrorLevel 7
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Setup could not verify the automatic update hand-off, so nothing was changed. Run Setup again from your Downloads folder, or contact support if it repeats." /SD IDOK
  Abort
interlock_done:
!endif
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


