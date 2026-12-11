"""Executable data-shape contract tests for the packaged compact QA.

Synthetic temp JSON and stubs only. No product import, app, UI, installer,
activation or host-profile test is performed. No third-party dependency is used.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lane_driver  # noqa: E402


class StagedSummaryContractTests(unittest.TestCase):
    def _raw(self, payload: object) -> object:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "staged.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            return lane_driver.read_json(path)

    def test_projected_summary_is_accepted(self) -> None:
        digest = "a" * 64
        summary, reason = lane_driver.validate_staged_summary(
            self._raw(
                {
                    "version": "9.8.7",
                    "base_version": "9.8.6",
                    "envelope_digest": digest,
                }
            ),
            target_version="9.8.7",
            base_version="9.8.6",
            envelope_sha256=digest,
        )
        self.assertEqual(reason, "")
        self.assertEqual(summary["envelope_digest"], digest)

    def test_wrapped_stage_response_is_extracted(self) -> None:
        digest = "b" * 64
        summary, reason = lane_driver.validate_staged_summary(
            self._raw(
                {
                    "ok": True,
                    "staged": {
                        "version": "9.8.7",
                        "base_version": "9.8.6",
                        "envelope_digest": digest,
                    },
                }
            ),
            target_version="9.8.7",
            base_version="9.8.6",
            envelope_sha256=digest,
        )
        self.assertEqual(reason, "")
        self.assertEqual(summary["version"], "9.8.7")

    def test_empty_digest_is_refused(self) -> None:
        summary, reason = lane_driver.validate_staged_summary(
            self._raw(
                {"version": "9.8.7", "base_version": "9.8.6", "envelope_digest": ""}
            ),
            target_version="9.8.7",
            base_version="9.8.6",
            envelope_sha256="c" * 64,
        )
        self.assertIsNone(summary)
        self.assertIn("digest", reason)

    def test_wrong_version_is_refused(self) -> None:
        summary, reason = lane_driver.validate_staged_summary(
            self._raw(
                {
                    "version": "9.8.9",
                    "base_version": "9.8.6",
                    "envelope_digest": "d" * 64,
                }
            ),
            target_version="9.8.7",
            base_version="9.8.6",
            envelope_sha256="d" * 64,
        )
        self.assertIsNone(summary)
        self.assertIn("version", reason)

    def test_wrong_envelope_digest_is_refused(self) -> None:
        summary, reason = lane_driver.validate_staged_summary(
            self._raw(
                {
                    "version": "9.8.7",
                    "base_version": "9.8.6",
                    "envelope_digest": "e" * 64,
                }
            ),
            target_version="9.8.7",
            base_version="9.8.6",
            envelope_sha256="f" * 64,
        )
        self.assertIsNone(summary)
        self.assertIn("envelope", reason)


class PowerShellShapeContractTests(unittest.TestCase):
    def test_powershell_data_shape_contracts(self) -> None:
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("PowerShell is not available")
        script = HERE / "Test-CompactContract.ps1"
        completed = subprocess.run(
            [
                shell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(
            completed.returncode,
            0,
            msg=(completed.stdout or "") + "\n" + (completed.stderr or ""),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
