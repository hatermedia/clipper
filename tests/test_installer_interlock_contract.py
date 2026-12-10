"""Source contract for Setup's opt-in automatic-update transaction interlock.

These tests pin the NSIS side and its Python/PowerShell producer. They never run
an installer except one disposable makensis compile, like the existing launcher
contract test. The lock semantics themselves are hosted QA, not a unit test.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
NSI = PACKAGING / "clipper.nsi"
BUILD = PACKAGING / "build_installer.ps1"


def _nsi() -> str:
    return NSI.read_text(encoding="utf-8")


def _block(source: str, opener: str, closer: str) -> str:
    """Return one macro/function body, including its opener and closer."""

    start = source.index(opener)
    end = source.index(closer, start) + len(closer)
    return source[start:end]


def test_interlock_is_an_explicit_build_opt_in() -> None:
    nsi = _nsi()
    # Guarded as a unit: variables, helper functions and Section calls.
    assert "!ifdef CLIPPER_SETUP_INTERLOCK" in nsi
    assert "!error \"CLIPPER_SETUP_INTERLOCK requires TRANSACTION_ROOT" in nsi
    # The build enables it only through an explicit switch, and therefore the
    # default release output stays byte-identical. There is no version or
    # filename heuristic: the define, and the marker it emits, are the proof.
    build = BUILD.read_text(encoding="utf-8")
    assert "[switch]$SetupInterlock" in build
    define_at = build.index('$MsiArgs += "/DCLIPPER_SETUP_INTERLOCK"')
    guard_at = build.index("if ($SetupInterlock) {", 0)
    assert guard_at < define_at
    # The switch must not require or imply compact assets: a full-only bridge
    # release builds the interlock installer without -EmitCompactManifest.
    assert "$SetupInterlock = $true" not in build
    assert "ClipperSetupInterlockProtocol1" in nsi
    assert "ClipperSetupInterlockProtocol1" in build
    # A define that silently failed to take effect fails the build.
    assert "does not contain the interlock marker" in build
    # The lock is taken before Setup reads or writes install state.
    assert nsi.index("Call PrepareTransactionInterlock") < nsi.index(
        "Call ResolveOldInstall"
    )
    assert nsi.index("Call PrepareTransactionInterlock") < nsi.index(
        "Call CheckInstallTarget"
    )


def test_claim_encoding_is_detected_not_guessed() -> None:
    """Unicode paths need UTF-16LE; the legacy ASCII helper still works."""

    nsi = _nsi()
    claim = nsi[nsi.index("Function AssertTransactionClaim") :]
    claim = claim[: claim.index("FunctionEnd")]
    assert "Call DetectTransactionClaimEncoding" in claim
    # Every field goes through the encoding-aware reader; a plain FileRead here
    # would silently convert through the ANSI code page.
    assert claim.count("!insertmacro ClaimLine") == 8
    assert "FileReadUTF16LE ${HANDLE} ${OUT}" in nsi
    assert "FileRead ${HANDLE} ${OUT}" in nsi
    assert 'StrCpy $TxClaimEncoding "utf16"' in nsi
    # UTF-16LE is recognised from the first wide "c" (0x63 0x00).
    assert "UTF-16LE without a BOM" in nsi
    assert "0x63 0x00" in nsi


def test_claim_reader_strips_the_line_terminator_only() -> None:
    """FileRead keeps the newline; every field must still be compared bare.

    NSIS ``FileRead``/``FileReadUTF16LE`` return the terminator: a lone LF or
    the CRLF pair (exec.c EW_FGETS/EW_FGETWS). The helper writes CRLF after
    every field, including the last, so a reader that compares the raw line can
    never match the magic or any value.
    """

    nsi = _nsi()
    macro = _block(nsi, "!macro ClaimLine", "!macroend")
    # Both encodings converge on the trim block; the wide read must not fall
    # through into the ANSI branch.
    assert "Goto ${PREFIX}_trim" in macro
    assert macro.index("FileReadUTF16LE ${HANDLE} ${OUT}") < macro.index(
        "${PREFIX}_trim:"
    )
    assert macro.index("FileRead ${HANDLE} ${OUT}") < macro.index("${PREFIX}_trim:")
    # LF is stripped first, then CR, which handles CRLF and LF without touching
    # any other character.
    assert 'StrCmp $2 "$\\n" 0 ${PREFIX}_cr' in macro
    assert 'StrCmp $2 "$\\r" 0 ${PREFIX}_done' in macro
    # The output is only ever shortened by one character at a time; no trimming
    # helper or whitespace rewrite is applied to the field itself.
    assert macro.count("StrCpy ${OUT}") == 2
    assert macro.count("StrCpy ${OUT} ${OUT} -1") == 2
    # $3 holds the normalised install root across all eight reads.
    assert "$3" not in macro
    # The field order and count are the exact eight-line contract, and no read
    # path bypasses the trimming macro.
    claim = _block(nsi, "Function AssertTransactionClaim", "FunctionEnd")
    assert "FileRead" not in claim
    assert (
        claim.count("!insertmacro ClaimLine $0 $1") == 8
    ), "claim reader must consume exactly eight fields"


def test_helper_writes_the_crlf_the_reader_strips() -> None:
    """Producer and consumer agree on CRLF, including after the last field."""

    producer = (ROOT / "src" / "clipper" / "update.py").read_text(encoding="utf-8")
    assert '($lines -join \\"`r`n\\") + \\"`r`n\\"' in producer
    assert "$encoding = New-Object -TypeName System.Text.UnicodeEncoding" in producer
    assert "-ArgumentList $false, $false" in producer
    # No BOM, and the eight field names remain in the documented order.
    for field in (
        "'clipper-setup-claim/1',",
        "$OwnClaimId,",
        "$expectedBaseVersion,",
        "$expectedTargetVersion,",
        "$expectedSha256,",
        "$expectedEnvelopeSha256,",
        "$installDir,",
        "$markerRoot",
    ):
        assert field in producer, field


def test_lock_matches_the_python_owner_byte_for_byte() -> None:
    nsi = _nsi()
    # Same file, access and sharing as update_activate.transaction_lock.
    assert r'"$TxLockRoot\${TX_LOCK_NAME}"' in nsi
    assert "i 0xC0000000, i 0x3, p 0, i 4, i 0x80" in nsi
    # One existing byte at offset 0, exclusive, non-blocking. LockFile (not
    # LockFileEx) can wait, so it is never used.
    assert "kernel32::LockFileEx(p R2, i 0x3, i 0, i 1, i 0, p R1)" in nsi
    assert "kernel32::LockFile(" not in nsi
    # A zero-length lock file is grown before locking, like the Python owner.
    assert "kernel32::SetFilePointer(p R2, i 0, p 0, i 2)" in nsi
    assert "kernel32::WriteFile(p R2, p R1, i 1, p R1, p 0)" in nsi
    # Every acquisition path frees the handle and the OVERLAPPED block.
    assert "kernel32::UnlockFileEx(p $TxLockHandle, i 0, i 1, i 0, p $TxLockOverlapped)" in nsi
    assert "kernel32::CloseHandle" in nsi
    assert "kernel32::LocalFree" in nsi
    # The root is a build-time per-user path, never a command-line path, and it
    # is refused when relative, UNC or a reparse point.
    assert 'StrCpy $TxLockRoot "${TRANSACTION_ROOT}"' in nsi
    assert "GetOptions $R0 \"/CLIPPERROOT\"" not in nsi
    assert "TestReparsePoint \"$TxLockRoot\"" in nsi


def test_claim_is_asserted_before_any_mutation() -> None:
    nsi = _nsi()
    claim_at = nsi.index("Call AssertTransactionClaim")
    close_at = nsi.index("Call CloseClipper")
    payload_at = nsi.index('File /r "desktop-dist\\Clipper\\*.*"')
    assert claim_at < close_at < payload_at
    # Claim mode requires the durable marker, the claim, the exact installed
    # folder and this Setup's version; a mismatch is a refusal, not a manual run.
    assert "StrCmp $TxClaimId \"\" txclaim_refused" in nsi
    assert "StrCmp $OldInstallDir \"\" txclaim_refused" in nsi
    assert "StrCmp $1 \"${VERSION}\" 0 txclaim_close_refused" in nsi
    assert "StrCmp $1 \"$3\" 0 txclaim_close_refused" in nsi
    assert "StrCmp $1 \"$TxLockRoot\" 0 txclaim_close_refused" in nsi
    assert "clipper-setup-claim/1" in nsi
    # A claim run treats any journal appearing late as residue, never as repair.
    assert "StrCmp $TxClaimMode \"1\" txfin_residue" in nsi


def test_no_record_is_deleted_and_repair_is_post_success_only() -> None:
    nsi = _nsi()
    # Records leave the blocking path by rename into a quarantine folder; they
    # are never deleted, and the marker is moved last.
    assert 'Rename "$R1" "$3"' in nsi
    assert "Delete \"$TxLockRoot" not in nsi
    assert '"quarantine"' in nsi
    assert nsi.index(r'StrCpy $R1 "$TxLockRoot\${TX_JOURNAL_NAME}"') < nsi.index(
        r'StrCpy $R1 "$TxLockRoot\${TX_MARKER_NAME}"'
    )
    # Repair runs only after the install is proven complete and only while the
    # lock is held.
    complete = nsi.index("Function CompleteTransactionInterlock")
    assert nsi.index("Call VerifyInstallComplete", complete) < nsi.index(
        "Call QuarantineTransactionResidue", complete
    )
    assert 'StrCmp $TxLockState "ok" 0 txfin_done' in nsi
    # A failed verification or cleanup keeps the marker and reports the late
    # exit, never the pre-write split.
    assert "SetErrorLevel 8" in nsi
    assert "StrCmp $TxInterlockState \"residue\" interlock_residue" in nsi
    assert "Abort" in nsi


def test_refusals_are_pre_write_and_release_the_lock() -> None:
    nsi = _nsi()
    assert "SetErrorLevel 6" in nsi
    assert "SetErrorLevel 7" in nsi
    # Each early refusal and the late launcher refusal releases before aborting.
    for label in (
        "interlock_lock_failed:",
        "interlock_claim_refused:",
        "target_refused:",
        "launcher_link_refused:",
    ):
        block = nsi[nsi.index(label) : nsi.index(label) + 500]
        assert "Call ReleaseTransactionLock" in block, label
    # Normal flow skips the refusal blocks after the completion step, so a
    # refusal can never fall through into quarantine/repair.
    assert nsi.index("Call CompleteTransactionInterlock") < nsi.index(
        "Goto interlock_done"
    )
    assert nsi.index("Goto interlock_done") < nsi.index("interlock_claim_refused:")
    # The 4/5 split is untouched.
    assert "SetErrorLevel 4" in nsi
    assert "SetErrorLevel 5" in nsi


@pytest.mark.skipif(
    not (Path.home() / "tools" / "nsis" / "nsis-3.11" / "makensis.exe").is_file(),
    reason="NSIS toolchain not present",
)
def test_installer_compiles_with_the_interlock(tmp_path: Path) -> None:
    """Real compile of this checkout's script with the interlock enabled."""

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
    write("bin/ffmpeg.exe", b"MZ" + b"\0" * 32)
    write("bin/ffprobe.exe", b"MZ" + b"\0" * 32)
    write("_internal/clipper/__init__.py", b"# pkg\n")

    pkg = work / "packaging"
    pkg.mkdir(parents=True, exist_ok=True)
    for name in ("clipper.nsi", "icon.ico", "close_clipper.ps1"):
        shutil.copy2(PACKAGING / name, pkg / name)
    (pkg / "release").mkdir(parents=True, exist_ok=True)

    stable = work / "launcher" / "ClipperLauncher"
    (stable / "_internal").mkdir(parents=True)
    (stable / "ClipperLauncher.exe").write_bytes(b"MZ" + b"\0" * 64)
    (stable / "_internal" / "python313.dll").write_bytes(b"MZ" + b"\0" * 64)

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
        "/DCLIPPER_SETUP_INTERLOCK",
        "clipper.nsi",
    ]
    proc = subprocess.run(args, cwd=str(pkg), capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout[-2000:], proc.stderr[-2000:])
    setup = pkg / "release" / "ClipperSetup-0.0.0.exe"
    assert setup.is_file()
    # Release tooling only advertises the capability when this exact marker is
    # present in the installer bytes; prove the define really emits it.
    marker = "ClipperSetupInterlockProtocol1".encode("utf-16-le")
    assert marker in setup.read_bytes()
