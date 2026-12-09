"""Static helper-semantics checks for the Clipper 0.9.11 progress handshake.

Runs on the hosted Windows runner against the runtime source checkout and the
real candidate installer file. It does not run Setup and does not fake
capability: the candidate's own versioned filename decides the emitted switches.

Usage:
    python helper_semantics.py --source <checkout> --candidate <setup.exe> \
        [--old <ClipperSetup-0.9.10.exe>] --out <report.json>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from unittest import mock


def _helper_text(update, installer: Path, *, progress: bool) -> str:
    with (
        mock.patch.object(update, "_spawn_helper", lambda command: None),
        mock.patch.object(update, "_wait_for_helper_marker", lambda *a, **k: True),
        mock.patch.object(update, "installed_exe", lambda: Path(sys.executable)),
        mock.patch.object(update, "_update_log", lambda message: None),
    ):
        helper = update.launch_installer(installer, progress=progress, relaunch=False)
    try:
        return helper.read_text(encoding="utf-8-sig")
    finally:
        shutil.rmtree(helper.parent, ignore_errors=True)


def _read(text: str, name: str) -> str:
    match = re.search(rf"^\${re.escape(name)} = '([^']*)'$", text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"{name} not found in the generated helper")
    return match.group(1)


def _split_flag(text: str) -> bool:
    match = re.search(r"^\$launcherExitSplit = \$(true|false)$", text, re.MULTILINE)
    if match is None:
        raise AssertionError("launcherExitSplit not found in the generated helper")
    return match.group(1) == "true"


def _describe(update, installer: Path, *, progress: bool) -> dict:
    text = _helper_text(update, installer, progress=progress)
    return {
        "progress_requested": progress,
        "progress_args": _read(text, "installerArgs"),
        "split": _split_flag(text),
        "attended": _read(text, "installerArgs") == "/CLIPPERPROGRESS",
        "supported_by_name": update.installer_progress_supported(installer),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--old", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    if os.name != "nt":
        print("This check targets Windows installer behaviour.", file=sys.stderr)
        return 2

    source = Path(args.source).resolve()
    sys.path.insert(0, str(source / "src"))
    from clipper import update  # noqa: PLC0415 - after sys.path setup

    candidate = Path(args.candidate).resolve()
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    candidate_version = update._installer_name_version(candidate.name)
    check(
        "candidate_name_version",
        candidate_version is not None,
        f"{candidate.name} -> {candidate_version}",
    )
    if candidate_version is None:
        _write(args.out, {"error": "candidate filename", "checks": checks})
        return 1

    supported = update.installer_progress_supported(candidate)
    check(
        "candidate_supports_attended",
        supported,
        f"{candidate_version} supported={supported}",
    )

    attended = _describe(update, candidate, progress=True)
    silent = _describe(update, candidate, progress=False)
    check(
        "candidate_attended_args",
        attended["progress_args"] == "/CLIPPERPROGRESS",
        attended["progress_args"],
    )
    check(
        "candidate_attended_split",
        attended["split"] is True,
        f"split={attended['split']}",
    )
    check(
        "candidate_cli_stays_silent",
        silent["progress_args"] == "/S",
        silent["progress_args"],
    )

    old_report = None
    if args.old:
        old = Path(args.old).resolve()
        old_version = update._installer_name_version(old.name)
        check(
            "old_name_version",
            old_version is not None and not update.installer_progress_supported(old),
            f"{old.name} -> {old_version}",
        )
        if old_version is not None:
            old_report = _describe(update, old, progress=True)
            check(
                "old_installer_stays_silent",
                old_report["progress_args"] == "/S"
                and old_report["attended"] is False,
                old_report["progress_args"],
            )
            check(
                "old_installer_no_split",
                old_report["split"] is False,
                f"split={old_report['split']}",
            )

    fake_install = Path(r"C:\Users\qa\AppData\Local\Programs\Clipper")
    fake_launcher = fake_install.parent / "ClipperLauncher"
    with mock.patch.object(update, "install_folder", lambda: fake_install):
        exit4 = update.install_failure_message("installer-failed", "installer failed: 4")
        exit5 = update.install_failure_message("installer-failed", "installer failed: 5")
        exit3 = update.install_failure_message("installer-failed", "installer failed: 3")
        closed = update.install_failure_message("installer-failed", "installer failed: 1")
    check(
        "exit4_names_folder_and_retry",
        str(fake_launcher) in exit4
        and "Nothing was written to that folder" in exit4
        and "backup" in exit4,
        exit4,
    )
    check("exit4_has_no_raw_detail", "installer failed" not in exit4, exit4)
    check("exit5_is_distinct", "launcher step" in exit5, exit5)
    check("exit3_is_folder_refusal", "not a confirmed Clipper folder" in exit3, exit3)
    check("exit1_is_cancel_text", "closed before it finished" in closed, closed)

    report = {
        "source": str(source),
        "candidate": {
            "path": str(candidate),
            "version": candidate_version,
            "supported": supported,
            "attended": attended,
            "silent": silent,
        },
        "old": (
            {"path": str(Path(args.old).resolve()), **old_report}
            if old_report is not None
            else None
        ),
        "messages": {"exit4": exit4, "exit5": exit5},
        "checks": checks,
        "ok": all(item["ok"] for item in checks),
    }
    _write(args.out, report)
    return 0 if report["ok"] else 1


def _write(path_text: str, payload: dict) -> None:
    text = json.dumps(payload, indent=2)
    if path_text:
        Path(path_text).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    raise SystemExit(main())
