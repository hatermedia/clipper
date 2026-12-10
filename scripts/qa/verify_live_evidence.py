#!/usr/bin/env python3
"""Cross-check the live Win32 capture report and the UI Automation report.

QA-only. It does not create a window; it validates the artifacts produced by
updater_ui_live_probe.py and updater_ui_uia_probe.ps1, then writes
live-summary.json for the manager.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

from clipper import updater_ui as ui
from verify_card_captures import _read_png, _unique_colors

MIN_LIVE_UNIQUE_COLORS = 16
HARD_UIA_CHECKS = (
    "window_found",
    "buttons_present",
    "button_count_matches",
    "button_names_match",
    "buttons_enabled",
    "invoke_pattern_available",
    "text_elements_present",
    "text_names_match",
)


def _load(path: Path) -> dict:
    # The UIA report is written by Windows PowerShell 5.1, whose
    # ``Set-Content -Encoding utf8`` prepends a BOM. The producer now writes
    # BOM-less UTF-8, but readers must stay tolerant: a BOM is an encoding
    # detail, not a contract failure, and must never hide the UIA result.
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True)
    parser.add_argument("--capture-report", default="")
    parser.add_argument("--uia-report", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--allow-unavailable", action="store_true")
    args = parser.parse_args(argv)

    folder = Path(args.dir).resolve()
    capture_path = (
        Path(args.capture_report) if args.capture_report else folder / "capture-report.json"
    )
    uia_path = Path(args.uia_report) if args.uia_report else folder / "uia-report.json"
    out = Path(args.out) if args.out else folder / "live-summary.json"

    summary: dict = {
        "status": "starting",
        "capture_report": str(capture_path),
        "uia_report": str(uia_path),
        "checks": {},
        "warnings": [],
        "error": None,
    }

    try:
        if not capture_path.is_file():
            raise FileNotFoundError(f"capture report missing: {capture_path}")
        capture = _load(capture_path)
        summary["capture_status"] = capture.get("status")
        summary["environment"] = capture.get("environment")
        if capture.get("status") != "ok":
            raise AssertionError(
                f"live capture status is {capture.get('status')!r}: {capture.get('error')}"
            )

        environment = capture.get("environment") or {}
        if environment.get("runner_environment") != "github-hosted":
            raise AssertionError(
                "live capture did not record RUNNER_ENVIRONMENT=github-hosted"
            )

        version = capture.get("version") or "0.9.13"
        scales = [float(value) for value in capture.get("scales") or [1.0, 1.5]]
        scenarios = ui.capture_scenarios(version)
        expected = {
            f"live-{name}@{int(round(scale * 100))}.png": (name, scale)
            for scale in scales
            for name in scenarios
        }
        expected["live-failure-safe-focus@100.png"] = ("failure-safe-focus", 1.0)
        expected["live-failure-safe-hover@100.png"] = ("failure-safe-hover", 1.0)

        captures = {entry["path"]: entry for entry in capture.get("captures") or []}
        missing = sorted(set(expected) - set(captures))
        if missing:
            raise AssertionError(f"live captures missing: {missing}")

        verified = []
        for filename, (state, scale) in sorted(expected.items()):
            entry = captures[filename]
            path = folder / filename
            if not path.is_file():
                raise AssertionError(f"live capture file missing: {filename}")
            width, height, pixels = _read_png(path)
            wanted = ui.card_size(scale)
            if (width, height) != wanted:
                raise AssertionError(
                    f"{filename}: {width}x{height} != {wanted[0]}x{wanted[1]}"
                )
            unique = _unique_colors(pixels)
            if unique < MIN_LIVE_UNIQUE_COLORS:
                raise AssertionError(
                    f"{filename}: only {unique} unique colours; live capture is flat"
                )
            if entry.get("unique_colors") != unique:
                summary["warnings"].append(
                    f"{filename}: report unique_colors={entry.get('unique_colors')} "
                    f"but PNG has {unique}"
                )
            if entry.get("method") not in ("print", "screen"):
                raise AssertionError(f"{filename}: unknown capture method {entry.get('method')!r}")
            if not entry.get("window_visible", False):
                summary["warnings"].append(f"{filename}: window was not reported visible")
            verified.append(
                {
                    "file": filename,
                    "state": state,
                    "scale": scale,
                    "width": width,
                    "height": height,
                    "unique_colors": unique,
                    "method": entry.get("method"),
                    "window_visible": entry.get("window_visible"),
                    "monitor_dpi": entry.get("monitor_dpi"),
                    "sha256": entry.get("sha256"),
                }
            )

        checks = capture.get("checks") or {}
        summary["checks"]["busy_close_ignored"] = checks.get("busy_close_ignored")
        summary["checks"]["terminal_close_destroys"] = checks.get("terminal_close_destroys")
        summary["checks"]["focus_before"] = checks.get("focus_before")
        summary["checks"]["tab_focus_after"] = checks.get("tab_focus_after")
        summary["checks"]["hover_state"] = checks.get("hover_state")
        if checks.get("busy_close_ignored") is not True:
            raise AssertionError("busy WM_CLOSE was not observed as ignored")
        if checks.get("terminal_close_destroys") is not True:
            raise AssertionError("terminal WM_CLOSE did not destroy the card")

        if not uia_path.is_file():
            if args.allow_unavailable:
                summary["status"] = "unavailable"
                summary["warnings"].append("UIA report missing; allowed by --allow-unavailable")
                out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
                print("live summary: unavailable (UIA report missing)")
                return 0
            raise FileNotFoundError(f"UIA report missing: {uia_path}")

        uia = _load(uia_path)
        summary["uia_status"] = uia.get("status")
        summary["uia_window"] = uia.get("window")
        summary["uia_buttons"] = uia.get("buttons")
        summary["uia_focus"] = uia.get("focus")
        summary["uia_text_elements"] = uia.get("text_elements")
        summary["uia_expected_text"] = uia.get("expected_text")
        summary["uia_missing_text"] = uia.get("missing_text")
        summary["uia_checks"] = uia.get("checks")
        summary["uia_diagnosis"] = uia.get("diagnosis")
        summary["uia_native_children"] = uia.get("native_children")
        summary["uia_positive_control"] = uia.get("positive_control")
        summary["uia_accessible_crosscheck"] = uia.get("accessible_crosscheck")
        positive = uia.get("positive_control")
        if isinstance(positive, dict):
            positive_summary = positive.get("summary") or {}
            summary["checks"]["positive_control_available"] = bool(
                positive.get("available")
            )
            summary["checks"]["positive_control_uia_buttons_ok"] = bool(
                positive_summary.get("stock_dialog_button_uia_ok")
                or positive_summary.get("custom_parent_button_uia_ok")
            )
            summary["checks"]["positive_control_uia_text_ok"] = bool(
                positive_summary.get("stock_dialog_static_uia_ok")
                or positive_summary.get("custom_parent_static_uia_ok")
            )
        else:
            summary["warnings"].append("UIA positive control was not recorded.")
        summary["checks"]["focus_observed"] = (uia.get("checks") or {}).get("focus_observed")
        summary["checks"]["buttons_onscreen"] = (uia.get("checks") or {}).get("buttons_onscreen")
        summary["checks"]["text_elements_exposed"] = bool(uia.get("text_elements"))

        if uia.get("status") == "unavailable" and args.allow_unavailable:
            summary["status"] = "unavailable"
            summary["warnings"].append("UIA reported unavailable; allowed by --allow-unavailable")
            out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
            print("live summary: unavailable")
            return 0

        if uia.get("status") != "ok":
            raise AssertionError(
                f"UIA status is {uia.get('status')!r}: {uia.get('error')}"
            )
        uia_checks = uia.get("checks") or {}
        failed = [name for name in HARD_UIA_CHECKS if not uia_checks.get(name)]
        if failed:
            raise AssertionError(f"hard UIA checks failed: {failed}")
        if not uia_checks.get("focus_observed"):
            summary["warnings"].append(
                "No button reported keyboard focus; focus evidence is unavailable."
            )
        if not uia.get("text_elements"):
            summary["warnings"].append(
                "No UIA text elements were observed; record the remaining drawn-text gap."
            )
        if not uia_checks.get("buttons_onscreen"):
            summary["warnings"].append(
                "UIA reported one or more buttons off-screen."
            )

        summary["status"] = "ok"
        summary["captures"] = verified
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(
            f"live summary: {len(verified)} captures, UIA ok, "
            f"{len(summary['warnings'])} warning(s)"
        )
        return 0
    except Exception:
        summary["status"] = "error"
        summary["error"] = traceback.format_exc()
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        finally:
            print(summary["error"], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
