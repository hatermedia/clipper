"""Assemble a minimal NSIS fixture from the candidate's gated interlock block.

The fixture is *not* a release build: it has a synthetic payload (a handful of
tiny files) and no launcher, signing, Python runtime or FFmpeg. What it does
have is the production lock/claim/quarantine functions themselves, extracted
verbatim from ``packaging/clipper.nsi`` at test time. If a function changes in
the candidate, the extraction (and therefore the compiled fixture) changes with
it; the provenance JSON records the hash of every extracted block.

Only the interlock functions are reused. The surrounding installer shell
(.onInit target resolution, close helper, payload copy) is replaced by a small
fixture shell so no gigabyte payload or registry discovery is involved.

Run through ``Env.build()`` in ``harness.py``; compiled per test case because
``TRANSACTION_ROOT`` is deliberately a compile-time value in production.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

REQUIRED_DEFINES = {
    "TX_LOCK_NAME": "transaction.lock",
    "TX_MARKER_NAME": "setup-interlock.json",
    "TX_CLAIM_NAME": "setup-claim.txt",
    "TX_JOURNAL_NAME": "activation.json",
    "TX_QUARANTINE_DIR": "quarantine",
}

REQUIRED_VARS = (
    "TxLockRoot",
    "TxLockHandle",
    "TxLockOverlapped",
    "TxLockState",
    "TxClaimMode",
    "TxClaimId",
    "TxClaimEncoding",
    "TxResidue",
    "TxInterlockState",
    "TxRunId",
)

REQUIRED_MACROS = ("TestPathExists", "TestReparsePoint", "TestIsDirectory", "ClaimLine")

REQUIRED_FUNCTIONS = (
    "ValidateTransactionRoot",
    "AcquireTransactionLock",
    "ReleaseTransactionLock",
    "PrepareTransactionInterlock",
    "DetectTransactionClaimEncoding",
    "AssertTransactionClaim",
    "VerifyInstallComplete",
    "QuarantineStateFile",
    "QuarantineTransactionResidue",
    "CompleteTransactionInterlock",
)

COMMON_MAKENSIS = (
    r"C:\Program Files (x86)\NSIS\makensis.exe",
    r"C:\Program Files\NSIS\makensis.exe",
)


class FixtureBuildError(RuntimeError):
    """The candidate script is not the contract this fixture was written for."""


@dataclass(frozen=True)
class Built:
    exe: Path
    script: Path
    provenance: dict


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError as exc:  # pragma: no cover - environment problem
        raise FixtureBuildError(f"cannot read {path}: {exc}") from exc


def _single(block: str, needle: str) -> str:
    count = block.count(needle)
    if count != 1:
        raise FixtureBuildError(
            f"expected exactly one {needle!r} in packaging/clipper.nsi, found {count}"
        )
    return block


def _named_block(lines: list[str], header: re.Pattern[str], end: str) -> str:
    matches = [i for i, line in enumerate(lines) if header.match(line.strip())]
    if len(matches) != 1:
        raise FixtureBuildError(
            f"expected exactly one {header.pattern!r} block, found {len(matches)}"
        )
    start = matches[0]
    for index in range(start + 1, len(lines)):
        if lines[index].strip() == end:
            return "".join(lines[start : index + 1])
    raise FixtureBuildError(f"{header.pattern!r} has no {end!r}")


def _function(lines: list[str], name: str) -> str:
    return _named_block(lines, re.compile(rf"^Function\s+{re.escape(name)}\s*$"), "FunctionEnd")


def _macro(lines: list[str], name: str) -> str:
    return _named_block(
        lines, re.compile(rf"^!macro\s+{re.escape(name)}(?:\s|$)"), "!macroend"
    )


def extract(source_nsi: Path) -> dict:
    """Return the interlock blocks plus their hashes; raise on contract drift."""

    text = source_nsi.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    if "!ifdef CLIPPER_SETUP_INTERLOCK" not in text:
        raise FixtureBuildError("packaging/clipper.nsi no longer gates the interlock")
    _single(text, '!define TX_LOCK_NAME "transaction.lock"')
    _single(text, '!define TX_QUARANTINE_DIR "quarantine"')

    defines = {}
    for match in re.finditer(r'^\s*!define\s+(TX_\w+)\s+"([^"]*)"\s*$', text, re.M):
        name, value = match.group(1), match.group(2)
        if name in defines:
            raise FixtureBuildError(f"duplicate interlock define {name}")
        defines[name] = value
    if defines != REQUIRED_DEFINES:
        raise FixtureBuildError(
            f"interlock defines changed: {defines!r} != {REQUIRED_DEFINES!r}"
        )

    variables = re.findall(r"^\s*Var\s+(Tx\w+)\s*$", text, re.M)
    if tuple(variables) != REQUIRED_VARS:
        raise FixtureBuildError(
            f"interlock variables changed: {tuple(variables)!r} != {REQUIRED_VARS!r}"
        )

    macros = {name: _macro(lines, name) for name in REQUIRED_MACROS}
    functions = {name: _function(lines, name) for name in REQUIRED_FUNCTIONS}

    # The functions may only reference macros we extracted.
    for name, body in functions.items():
        for used in re.findall(r"!insertmacro\s+(\w+)", body):
            if used not in REQUIRED_MACROS and used not in {
                "CleanManagedSubdirs",
                "TestManagedLinks",
                "FindRegistrableClipperDir",
                "CountClipperMarkers",
            }:
                raise FixtureBuildError(
                    f"{name} uses macro {used} outside the extracted set"
                )

    build_script = source_nsi.parent / "build_installer.ps1"
    gate = {
        "switch_present": False,
        "define_guarded_by_switch": False,
        "default_off": False,
        "helper_claim_guard": False,
        "version_marker_present": (
            'VIAddVersionKey "ClipperSetupInterlockProtocol1" "1"' in text
        ),
    }
    if build_script.is_file():
        build_text = build_script.read_text(encoding="utf-8", errors="replace")
        gate["switch_present"] = "[switch]$SetupInterlock" in build_text
        gate["define_guarded_by_switch"] = (
            "if ($SetupInterlock) {" in build_text
            and '"/DCLIPPER_SETUP_INTERLOCK"' in build_text
        )
        gate["default_off"] = (
            gate["switch_present"] and gate["define_guarded_by_switch"]
        )
        helper = source_nsi.parent.parent / "src" / "clipper" / "update.py"
        if helper.is_file():
            helper_text = helper.read_text(encoding="utf-8", errors="replace")
            gate["helper_claim_guard"] = (
                "clipper-setup-claim/1" in helper_text
                and "setup-claim" in helper_text
            )

    def digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    return {
        "source_nsi": str(source_nsi),
        "source_nsi_sha256": digest(text),
        "production_gate": gate,
        "defines": defines,
        "variables": list(REQUIRED_VARS),
        "macros": {name: digest(body) for name, body in macros.items()},
        "functions": {name: digest(body) for name, body in functions.items()},
        "_defines_text": "\n".join(
            f'  !define {name} "{value}"' for name, value in REQUIRED_DEFINES.items()
        ),
        "_vars_text": "\n".join(f"  Var {name}" for name in REQUIRED_VARS),
        "_macros_text": "\n".join(macros[name] for name in REQUIRED_MACROS),
        "_functions_text": "\n".join(functions[name] for name in REQUIRED_FUNCTIONS),
        "_bodies": {name: body for name, body in {**macros, **functions}.items()},
    }


TEMPLATE = r"""\
; ---------------------------------------------------------------------------
; GENERATED by fallback-interlock/scripts/build_fixture.py -- do not edit.
; Candidate source: packaging/clipper.nsi sha256=@@SOURCE_SHA@@
; Variant: @@VARIANT@@   Version: @@VERSION@@
; The interlock defines, vars, macros and functions below are copied verbatim
; from the candidate. Provenance is re-checked at build time.
; ---------------------------------------------------------------------------
Unicode true
!include "FileFunc.nsh"

!define APPNAME "Clipper QA Interlock Fixture"
!ifndef VERSION
  !define VERSION "0.9.99"
!endif
!define APPEXE "Clipper.exe"

Name "${APPNAME} ${VERSION}"
OutFile "@@OUTFILE@@"
InstallDir "$TEMP\clipper-qa-default"
RequestExecutionLevel user
SetCompressor zlib
SetOverwrite on

!ifdef CLIPPER_SETUP_INTERLOCK
@@DEFINES@@
!endif

!ifdef CLIPPER_SETUP_INTERLOCK
@@VARS@@
!endif
Var OldInstallDir
Var InstallTargetState

!ifdef CLIPPER_SETUP_INTERLOCK
@@MACROS@@

@@FUNCTIONS@@

Function FixtureResolveOldInstall
  ; Fixture shell replacement for ResolveOldInstall: a prior install exists only
  ; when both production ownership markers are present. Runs while the lock is
  ; held, after Prepare and before the claim assertion, like production.
  StrCpy $OldInstallDir ""
  IfFileExists "$INSTDIR\Clipper.exe" 0 fixture_resolve_done
  IfFileExists "$INSTDIR\_internal\clipper\__init__.py" 0 fixture_resolve_done
  StrCpy $OldInstallDir "$INSTDIR"
fixture_resolve_done:
FunctionEnd

Function FixtureCheckInstallTarget
  ; Same rule as production CheckInstallTarget for the two states that matter
  ; here: only an absent/empty folder or a proven Clipper folder may be written.
  StrCpy $InstallTargetState "absent"
  IfFileExists "$INSTDIR\." 0 fixture_target_done
  StrCpy $InstallTargetState "unsafe"
  FindFirst $9 $8 "$INSTDIR\*.*"
fixture_target_loop:
  StrCmp $8 "" fixture_target_empty
  StrCmp $8 "." fixture_target_next
  StrCmp $8 ".." fixture_target_next
  Goto fixture_target_end
fixture_target_next:
  FindNext $9 $8
  Goto fixture_target_loop
fixture_target_empty:
  StrCpy $InstallTargetState "absent"
fixture_target_end:
  FindClose $9
  StrCmp $InstallTargetState "unsafe" 0 fixture_target_done
  StrCmp $OldInstallDir "" fixture_target_done
  StrCpy $InstallTargetState "owned"
fixture_target_done:
FunctionEnd

Function FixtureWritePayload
  ; Synthetic payload: tiny deterministic files, no launcher, no runtime.
  CreateDirectory "$INSTDIR"
  SetOutPath "$INSTDIR"
  FileOpen $0 "$INSTDIR\qa-payload.txt" w
  FileWrite $0 "clipper-qa-fixture-payload/1$\r$\n"
  FileClose $0
  FileOpen $0 "$INSTDIR\Clipper.exe" w
  FileWrite $0 "MZ-qa-fixture$\r$\n"
  FileClose $0
  FileOpen $0 "$INSTDIR\Uninstall.exe" w
  FileWrite $0 "qa-fixture-uninstaller$\r$\n"
  FileClose $0
  FileOpen $0 "$INSTDIR\BUILD_INFO.txt" w
  FileWrite $0 "Clipper ${VERSION}$\r$\nCommit: qa-fixture$\r$\n"
  FileClose $0
  CreateDirectory "$INSTDIR\_internal\clipper"
  FileOpen $0 "$INSTDIR\_internal\clipper\__init__.py" w
  FileWrite $0 "# qa fixture$\r$\n"
  FileClose $0
  WriteRegStr HKCU "Software\Clipper" "InstallDir" "$INSTDIR"
!ifndef QA_SKIP_REGISTRY_VERSION
  WriteRegStr HKCU "Software\Clipper" "Version" "${VERSION}"
!endif
FunctionEnd
!endif

Function .onInit
  ${GetParameters} $R0
  StrCpy $TxClaimMode "0"
  StrCpy $TxClaimId ""
  ${GetOptions} $R0 "/CLIPPERCLAIM" $R1
  IfErrors fixture_oninit_done
  StrCpy $TxClaimMode "1"
  StrCpy $R2 $R1 1
  StrCmp $R2 "=" 0 fixture_oninit_done
  StrCpy $TxClaimId $R1 32 1
fixture_oninit_done:
  ; Fixture shell equivalent of FindRegistrableClipperDir's primary key. The
  ; automatic helper does not pass /D, so Setup must resolve the installed
  ; folder exactly as production does (one install per user). The real-helper
  ; lane depends on this; the /D-driven matrix cases seed the same value.
  ReadRegStr $0 HKCU "Software\Clipper" "InstallDir"
  StrCmp $0 "" fixture_oninit_install_done
  IfFileExists "$0\Clipper.exe" 0 fixture_oninit_install_done
  StrCpy $INSTDIR $0
fixture_oninit_install_done:
FunctionEnd

Section "Fixture"
  SetShellVarContext current
@@SECTION@@
SectionEnd
"""

SECTION_HOLD = r"""\
  ; QA-only: hold the production byte lock and advertise readiness. Used to
  ; prove the reverse interop direction and OS release on process death.
  Call PrepareTransactionInterlock
  StrCmp $TxLockState "busy" fixture_hold_failed
  StrCmp $TxLockState "error" fixture_hold_failed
  FileOpen $0 "$TxLockRoot\qa-hold.flag" w
  FileWrite $0 "held$\r$\n"
  FileClose $0
  Sleep @@HOLD_MS@@
  Call ReleaseTransactionLock
  SetErrorLevel 0
  Goto fixture_hold_done
fixture_hold_failed:
  Call ReleaseTransactionLock
  SetErrorLevel 6
  Abort
fixture_hold_done:
"""

SECTION_HANG = r"""\
  ; QA-only: a Setup that "hangs" after the helper released the lock. Used to
  ; prove the helper keeps the marker on timeout and kills an uncertain Setup.
  Sleep 30000
  SetErrorLevel 0
"""

SECTION_CLAIM = r"""\
  Call PrepareTransactionInterlock
  StrCmp $TxLockState "busy" fixture_lock_failed
  StrCmp $TxLockState "error" fixture_lock_failed

  ; Lock is held. Mirror the production order: resolve the old install, assert
  ; the claim, check the target, and only then write anything.
  Call FixtureResolveOldInstall
  Call AssertTransactionClaim
  StrCmp $TxInterlockState "refused" fixture_claim_refused

  Call FixtureCheckInstallTarget
  StrCmp $InstallTargetState "unsafe" fixture_target_refused

  Call FixtureWritePayload

  ; Last step while the lock is still held; quarantine on verified success.
  Call CompleteTransactionInterlock
  StrCmp $TxInterlockState "residue" fixture_residue
  Call ReleaseTransactionLock
  Goto fixture_done

fixture_lock_failed:
  Call ReleaseTransactionLock
  SetErrorLevel 6
  Abort
fixture_claim_refused:
  Call ReleaseTransactionLock
  SetErrorLevel 7
  Abort
fixture_target_refused:
  Call ReleaseTransactionLock
  SetErrorLevel 3
  Abort
fixture_residue:
  Call ReleaseTransactionLock
  SetErrorLevel 8
  Abort
fixture_done:
"""

_VARIANTS = {
    "claim": SECTION_CLAIM,
    "hold": SECTION_HOLD,
    "hang": SECTION_HANG,
}


def find_makensis(explicit: str | None = None) -> str:
    candidates = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("CLIPPER_MAKENSIS")
    if env:
        candidates.append(env)
    found = shutil.which("makensis")
    if found:
        candidates.append(found)
    candidates.extend(COMMON_MAKENSIS)
    candidates.append(str(Path.home() / "tools" / "nsis" / "nsis-3.11" / "makensis.exe"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise FixtureBuildError(
        "makensis not found; install NSIS (choco install nsis) or set CLIPPER_MAKENSIS"
    )


def _escape_outfile(path: Path) -> str:
    # NSIS native separators; the build directory never contains '$'.
    return str(path)


def build(
    source_nsi: Path,
    out_dir: Path,
    *,
    transaction_root: str,
    version: str,
    variant: str = "claim",
    hold_ms: int = 0,
    skip_registry_version: bool = False,
    makensis: str | None = None,
) -> Built:
    """Compile one fixture variant for one compile-time transaction root."""

    if variant not in _VARIANTS:
        raise FixtureBuildError(f"unknown variant {variant!r}")
    if "\\" in transaction_root and transaction_root.endswith("\\\\"):
        raise FixtureBuildError("transaction_root must be a single local path")

    blocks = extract(source_nsi)
    section = _VARIANTS[variant]
    if variant == "hold":
        section = section.replace("@@HOLD_MS@@", str(int(hold_ms)))

    key = hashlib.sha256(
        json.dumps(
            [
                blocks["source_nsi_sha256"],
                transaction_root,
                version,
                variant,
                int(hold_ms),
                bool(skip_registry_version),
            ],
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:16]
    case_dir = out_dir / f"{variant}-{key}"
    out_path = case_dir / "out" / "fixture.exe"
    script_path = case_dir / "fixture.nsi"

    if out_path.is_file():
        return Built(
            exe=out_path,
            script=script_path,
            provenance=json.loads((case_dir / "provenance.json").read_text("utf-8")),
        )

    case_dir.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    script = (
        TEMPLATE.replace("@@SOURCE_SHA@@", blocks["source_nsi_sha256"])
        .replace("@@VARIANT@@", variant)
        .replace("@@VERSION@@", version)
        .replace("@@DEFINES@@", blocks["_defines_text"])
        .replace("@@VARS@@", blocks["_vars_text"])
        .replace("@@MACROS@@", blocks["_macros_text"])
        .replace("@@FUNCTIONS@@", blocks["_functions_text"])
        .replace("@@SECTION@@", section)
        .replace("@@OUTFILE@@", _escape_outfile(out_path))
    )
    if skip_registry_version:
        script = script.replace(
            '!include "FileFunc.nsh"',
            '!include "FileFunc.nsh"\n!define QA_SKIP_REGISTRY_VERSION',
            1,
        )
    script_path.write_text(script, encoding="utf-8")

    args = [
        find_makensis(makensis),
        "/V2",
        "/DCLIPPER_SETUP_INTERLOCK",
        f"/DTRANSACTION_ROOT={transaction_root}",
        f"/DVERSION={version}",
        "fixture.nsi",
    ]
    proc = subprocess.run(
        args, cwd=str(case_dir), capture_output=True, text=True, timeout=120
    )
    if proc.returncode != 0 or not out_path.is_file():
        raise FixtureBuildError(
            "makensis failed\n"
            f"args={args!r}\nstdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}"
        )

    provenance = {
        key_: value
        for key_, value in blocks.items()
        if not key_.startswith("_")
    }
    provenance.update(
        {
            "variant": variant,
            "version": version,
            "transaction_root": transaction_root,
            "hold_ms": int(hold_ms),
            "skip_registry_version": bool(skip_registry_version),
            "fixture_script_sha256": hashlib.sha256(
                script_path.read_bytes()
            ).hexdigest(),
            "fixture_exe_sha256": hashlib.sha256(out_path.read_bytes()).hexdigest(),
            "fixture_exe_bytes": out_path.stat().st_size,
            "makensis": args[0],
        }
    )
    (case_dir / "provenance.json").write_text(
        json.dumps(provenance, indent=2, sort_keys=True), encoding="utf-8"
    )
    return Built(exe=out_path, script=script_path, provenance=provenance)
