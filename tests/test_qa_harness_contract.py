"""Harness-only contract tests (no product behaviour asserted here).

Covers three regressions found by hosted QA:

1. ``verify_live_evidence.py`` must read a BOM-prefixed ``uia-report.json``.
   Windows PowerShell 5.1's ``Set-Content -Encoding utf8`` adds a BOM, and a
   strict ``utf-8`` read aborted the cross-check before reporting the UIA
   result (run 48472847026).
2. The UIA probe must write its JSON as BOM-less UTF-8.
3. The workflow must run the source test lanes in a job that contains no
   capture/visual step, so an image-gate failure can never hide targeted or
   full-suite results.
"""

from __future__ import annotations

import codecs
import importlib.util
import json
import os
import re
import struct
import sys
import zlib
from pathlib import Path

import pytest


def _harness_root() -> Path:
    configured = os.environ.get("QA_HARNESS_ROOT", "").strip()
    if configured:
        return Path(configured)
    # Default: this file lives at <harness>/tests/test_qa_harness_contract.py.
    return Path(__file__).resolve().parents[1]


HARNESS_ROOT = _harness_root()
SCRIPTS = HARNESS_ROOT / "scripts" / "qa"
WORKFLOW = HARNESS_ROOT / ".github" / "workflows" / "updater-ui-qa.yml"

pytestmark = pytest.mark.skipif(
    not (SCRIPTS / "verify_live_evidence.py").is_file(),
    reason="QA harness scripts are not available at QA_HARNESS_ROOT",
)


def _load_module(name: str, filename: str):
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# --- minimal independent PNG writer (filter 0, 8-bit RGBA) ------------------ #

def _png_bytes(width: int, height: int, palette: list[tuple[int, int, int]]) -> bytes:
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0, as the shipped writer must emit
        for x in range(width):
            red, green, blue = palette[(x // 16 + y // 16) % len(palette)]
            raw += bytes((red, green, blue, 255))
    assert len(raw) == height * (stride + 1)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def _palette() -> list[tuple[int, int, int]]:
    return [((index * 37) % 256, (index * 61) % 256, (index * 89) % 256) for index in range(20)]


# --- BOM tolerance ---------------------------------------------------------- #

def test_load_accepts_a_bom_prefixed_json_file(tmp_path: Path) -> None:
    module = _load_module("qa_verify_live_evidence_load", "verify_live_evidence.py")
    payload = {"status": "ok", "note": "Cl\u00edpper"}
    path = tmp_path / "uia-report.json"
    path.write_bytes(codecs.BOM_UTF8 + json.dumps(payload).encode("utf-8"))
    assert module._load(path) == payload

    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps(payload), encoding="utf-8")
    assert module._load(plain) == payload


def test_cross_check_completes_with_a_bom_uia_report(tmp_path: Path) -> None:
    """The exact failure of run 48472847026 must no longer abort the check."""
    module = _load_module("qa_verify_live_evidence_e2e", "verify_live_evidence.py")
    from clipper import updater_ui as ui

    version = "0.9.13"
    scale = 1.0
    percent = int(round(scale * 100))
    expected = {
        f"live-{name}@{percent}.png": name for name in ui.capture_scenarios(version)
    }
    expected[f"live-failure-safe-focus@{percent}.png"] = "failure-safe-focus"
    expected[f"live-failure-safe-hover@{percent}.png"] = "failure-safe-hover"

    width, height = ui.card_size(scale)
    palette = _palette()
    captures = []
    for filename, state in sorted(expected.items()):
        path = tmp_path / filename
        path.write_bytes(_png_bytes(width, height, palette))
        captures.append(
            {
                "path": filename,
                "state": state,
                "scale": scale,
                "method": "screen",
                "window_visible": True,
                "monitor_dpi": 96,
                "unique_colors": len(palette),
                "sha256": "0" * 64,
            }
        )

    capture_report = {
        "status": "ok",
        "version": version,
        "scales": [scale],
        "environment": {"runner_environment": "github-hosted"},
        "captures": captures,
        "checks": {
            "busy_close_ignored": True,
            "terminal_close_destroys": True,
            "focus_before": {"hwnd": 1},
            "tab_focus_after": {"hwnd": 2},
            "hover_state": {"hover": True},
        },
    }
    (tmp_path / "capture-report.json").write_text(
        json.dumps(capture_report), encoding="utf-8"
    )

    uia_checks = {name: True for name in module.HARD_UIA_CHECKS}
    uia_checks.update({"focus_observed": True, "buttons_onscreen": True})
    uia_report = {
        "status": "ok",
        "window": {"hwnd": 1, "name": "Clipper update", "class_name": "ClipperUpdateCard"},
        "buttons": [{"name": "Open Clipper"}, {"name": "Close"}],
        "focus": {"name": "Open Clipper", "control_type": "ControlType.Button"},
        "text_elements": ["Couldn't install the update"],
        "expected_text": ["Couldn't install the update"],
        "missing_text": [],
        "checks": uia_checks,
        "native_children": [{"hwnd": 2, "class_name": "Button"}],
        "diagnosis": {"finding": "uia-descendants-present"},
    }
    uia_path = tmp_path / "uia-report.json"
    uia_path.write_bytes(codecs.BOM_UTF8 + json.dumps(uia_report).encode("utf-8"))

    out = tmp_path / "live-summary.json"
    code = module.main(
        [
            "--dir",
            str(tmp_path),
            "--capture-report",
            str(tmp_path / "capture-report.json"),
            "--uia-report",
            str(uia_path),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    summary = json.loads(out.read_text(encoding="utf-8"))
    assert summary["status"] == "ok"
    assert summary["uia_diagnosis"] == {"finding": "uia-descendants-present"}
    assert summary["uia_native_children"] == [{"hwnd": 2, "class_name": "Button"}]


# --- BOM-free producer ------------------------------------------------------ #

def test_uia_probe_writes_json_without_a_bom() -> None:
    text = (SCRIPTS / "updater_ui_uia_probe.ps1").read_text(encoding="utf-8")
    assert "UTF8Encoding($false)" in text
    assert "WriteAllText" in text
    for number, line in enumerate(text.splitlines(), start=1):
        lowered = line.lower()
        if "set-content" in lowered and "$uiareport" in lowered:
            raise AssertionError(
                f"line {number}: uia-report.json must not be written with Set-Content "
                f"(Windows PowerShell 5.1 adds a BOM): {line.strip()}"
            )


# --- workflow layout -------------------------------------------------------- #

def _job_sections(text: str) -> dict[str, str]:
    lines = text.splitlines()
    start = next(
        index for index, line in enumerate(lines) if line.rstrip() == "jobs:"
    )
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines[start + 1 :]:
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            sections[current] = [line]
        elif current is not None:
            sections[current].append(line)
    return {name: "\n".join(body) for name, body in sections.items()}


def test_source_tests_are_a_separate_job_without_a_visual_gate() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    jobs = _job_sections(text)
    assert {"pin", "source-tests", "source-visual", "live-ui"} <= set(jobs)

    tests = jobs["source-tests"]
    visual = jobs["source-visual"]

    # Tests must not depend on the capture job or contain its steps.
    assert "needs: pin" in tests
    assert "needs: source-visual" not in tests
    assert "Render every card state" not in tests
    assert "Verify capture pixels" not in tests
    assert "Targeted pytest" in tests
    assert "Full pytest suite" in tests

    # The visual job must not carry test lanes.
    assert "Render every card state" in visual
    assert "Verify capture pixels" in visual
    assert "Targeted pytest" not in visual
    assert "Full pytest suite" not in visual

    # Every test lane records its own exit code and a final gate aggregates
    # them, so one red lane cannot stop the later lanes from running.
    assert "continue-on-error: true" in tests
    assert "Enforce source test gate" in tests
    assert tests.index("Targeted pytest") < tests.index("Full pytest suite")
    assert tests.index("Full pytest suite") < tests.index("Enforce source test gate")
    for lane in ("compile", "capabilities", "qa-regression", "harness-contract", "targeted"):
        assert f"{lane}.exit" in tests

    # Artifacts stay distinguishable.
    assert "updater-ui-qa-tests-${{ needs.pin.outputs.candidate_sha }}" in tests
    assert "updater-ui-qa-source-${{ needs.pin.outputs.candidate_sha }}" in visual


def test_source_test_gate_uses_braced_lane_interpolation() -> None:
    """A bare "$lane:" makes pwsh reject the whole gate script before it runs.

    Run 48475906308/48479947764 recorded every lane exit 0 yet still failed the
    job because the aggregating gate was a ParserError. The gate must use
    ``${lane}`` so a missing/failing lane is reported, not a parse failure.
    """

    gate = _job_sections(WORKFLOW.read_text(encoding="utf-8"))["source-tests"]
    # Exact-message assertions: a comment may legitimately discuss the bug.
    assert '"$lane: no result recorded"' not in gate
    assert '"$lane: exit' not in gate
    assert '"${lane}: no result recorded"' in gate
    assert '"${lane}: exit $value"' in gate


# --- runner-vs-product attribution ----------------------------------------- #

def test_live_probe_records_a_positive_control_and_msaa_crosscheck() -> None:
    """The next hosted run must not blame the card without a same-session control.

    The stock BUTTON/STATIC pair lives in the live probe process (same session
    and desktop as the card) and is inspected by the same PowerShell UIA client;
    oleacc's ``AccessibleObjectFromWindow`` independently reads the actual card
    child HWNDs. Both facts must be present in the harness that is pushed.
    """

    probe = (SCRIPTS / "updater_ui_live_probe.py").read_text(encoding="utf-8")
    assert "_create_positive_control" in probe
    assert "_destroy_positive_control" in probe
    assert "positive_control" in probe
    assert "QA control button" in probe
    assert "QA control text" in probe

    uia = (SCRIPTS / "updater_ui_uia_probe.ps1").read_text(encoding="utf-8")
    assert "AccessibleObjectFromWindow" in uia
    assert "Get-MsaaFacts" in uia
    assert "Get-PositiveControlEvidence" in uia
    assert "positive_control" in uia
    assert "accessible_crosscheck" in uia
    assert "ProviderDescriptionProperty" in uia
