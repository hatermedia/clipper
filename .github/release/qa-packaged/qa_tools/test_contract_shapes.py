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
import ps51_preflight  # noqa: E402


class PowerShellPreflightContractTests(unittest.TestCase):
    """Pure shapes for the QA-only Windows PowerShell 5.1 preflight."""

    def test_pwsh_module_path_detection(self) -> None:
        self.assertTrue(
            ps51_preflight._pwsh_module_path(
                r"C:\Program Files\PowerShell\7\Modules"
            )
        )
        self.assertTrue(
            ps51_preflight._pwsh_module_path(
                r"C:\Windows\System32\WindowsPowerShell\v1.0\Modules;C:\Program Files\PowerShell\Modules"
            )
        )
        self.assertFalse(
            ps51_preflight._pwsh_module_path(
                r"C:\Windows\System32\WindowsPowerShell\v1.0\Modules"
            )
        )
        self.assertFalse(ps51_preflight._pwsh_module_path(""))

    def test_clean_module_path_requires_the_builtin_utility_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "powershell.exe"
            exe.write_text("", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ps51_preflight.clean_module_path(exe)
            manifest = (
                Path(folder)
                / "Modules"
                / "Microsoft.PowerShell.Utility"
                / "Microsoft.PowerShell.Utility.psd1"
            )
            manifest.parent.mkdir(parents=True)
            manifest.write_text("", encoding="utf-8")
            self.assertEqual(
                ps51_preflight.clean_module_path(exe),
                str(Path(folder) / "Modules"),
            )

    def test_evaluate_binds_the_expected_envelope_digest(self) -> None:
        digest = "a" * 64
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "powershell.exe"
            target = str(Path(folder) / "ClipperPayload-9.8.7.json")
            info = {
                "ps_version": "5.1.19041.1",
                "ps_edition": "Desktop",
                "pshome": folder,
                "process_path": str(exe),
                "module_path": str(Path(folder) / "Modules"),
                "command_present": True,
                "command_type": "Function",
                "command_module": "Microsoft.PowerShell.Utility",
                "command_version": "3.1.0.0",
                "utility_manifest_exists": True,
                "hash_paths": [
                    {"path": target, "exists": True, "bytes": 1, "sha256": digest}
                ],
            }
            probe = {"exit": 0, "info": info}
            accepted = ps51_preflight._evaluate(exe, probe, digest, [target])
            self.assertTrue(accepted["ok"])
            self.assertEqual(accepted["hash_identity"][target]["sha256"], digest)

            wrong = ps51_preflight._evaluate(exe, probe, "b" * 64, [target])
            self.assertFalse(wrong["ok"])
            self.assertFalse(wrong["hash_identity"][target]["ok"])

            contaminated = dict(info)
            contaminated["module_path"] = (
                r"C:\Program Files\PowerShell\7\Modules"
            )
            refused = ps51_preflight._evaluate(
                exe, {"exit": 0, "info": contaminated}, digest, [target]
            )
            self.assertFalse(refused["ok"])

    def test_non_digest_expected_sha_is_refused_before_any_probe(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "preflight.json"
            code = ps51_preflight.main(
                ["--out", str(out), "--expected-sha256", "not-a-digest"]
            )
            self.assertEqual(code, 3)
            self.assertFalse(out.exists())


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
