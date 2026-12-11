"""Pure data-shape regressions for the compact stage -> consent boundary.

This test imports only lane_driver (stdlib at module scope). It never imports
product code, never starts an installer/app/launcher, and reads no host state.
"""

from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LANE = HERE.parent
DRIVER_PATH = LANE / "py" / "lane_driver.py"
COMPACT_PATH = LANE / "lib" / "compact.ps1"
VERIFY_ASSETS_PATH = LANE / "tools" / "verify-assets.ps1"

spec = importlib.util.spec_from_file_location("lane_driver", DRIVER_PATH)
lane_driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lane_driver)

PINS = {
    "stage_b": {
        "version": "0.9.13",
        "base_version": "0.9.12",
        "envelope": {
            "sha256": (
                "1871850a79a0174fea3a2302c35b849340328bb687b8d699e401ed5c4043065f"
            )
        },
    }
}

STAGED = {
    "staging_root": "C:\\txn\\staged",
    "verified_files": 19,
    "complete": True,
    "version": "0.9.13",
    "base_version": "0.9.12",
    "base_manifest_name": "ClipperManifest-0.9.12.json",
    "envelope_name": "ClipperPayload-0.9.13.json",
    "envelope_digest": (
        "1871850a79a0174fea3a2302c35b849340328bb687b8d699e401ed5c4043065f"
    ),
    "base_manifest_digest": (
        "0b44cdb7fb2bcd5a4e068f1e32e934ccb057210a3d9f00fa96611a6daa4e1419"
    ),
    "install_root": "C:\\Clipper",
    "transaction_root": "C:\\Clipper\\txn",
}


class StrictStagedProjectionTests(unittest.TestCase):
    def test_product_staged_shape_is_accepted(self):
        projection, problem = lane_driver.strict_staged_projection(STAGED, PINS)
        self.assertEqual(problem, "")
        self.assertEqual(projection["version"], "0.9.13")
        self.assertEqual(projection["base_version"], "0.9.12")
        self.assertEqual(projection["envelope_digest"], STAGED["envelope_digest"])

    def test_written_projection_shape_is_accepted(self):
        projection_file = {
            "schema": 1,
            "kind": "compact-stage-projection",
            **STAGED,
        }
        projection, problem = lane_driver.strict_staged_projection(
            projection_file, PINS
        )
        self.assertEqual(problem, "")
        self.assertEqual(projection["envelope_digest"], STAGED["envelope_digest"])

    def test_outer_driver_response_is_rejected(self):
        # The original bug wrote this whole envelope to the evidence file; the
        # product stage identity lives only under ``staged``.
        outer = {
            "ok": True,
            "mode": "compact-stage",
            "release": {"version": "0.9.13"},
            "staged": STAGED,
            "contract": {"complete": True, "verified_files": 19},
        }
        projection, problem = lane_driver.strict_staged_projection(outer, PINS)
        self.assertIsNone(projection)
        self.assertIn("outer stage response", problem)

    def test_missing_digest_is_rejected_without_pin_fallback(self):
        staged = dict(STAGED)
        staged.pop("envelope_digest")
        projection, problem = lane_driver.strict_staged_projection(staged, PINS)
        self.assertIsNone(projection)
        self.assertIn("envelope_digest", problem)

    def test_empty_digest_is_rejected_without_pin_fallback(self):
        staged = dict(STAGED, envelope_digest="")
        projection, problem = lane_driver.strict_staged_projection(staged, PINS)
        self.assertIsNone(projection)
        self.assertIn("envelope_digest", problem)

    def test_wrong_version_is_rejected(self):
        staged = dict(STAGED, version="0.9.12")
        projection, problem = lane_driver.strict_staged_projection(staged, PINS)
        self.assertIsNone(projection)
        self.assertIn("version", problem)

    def test_wrong_base_version_is_rejected(self):
        staged = dict(STAGED, base_version="0.9.11")
        projection, problem = lane_driver.strict_staged_projection(staged, PINS)
        self.assertIsNone(projection)
        self.assertIn("base_version", problem)

    def test_wrong_digest_is_rejected(self):
        staged = dict(STAGED, envelope_digest="0" * 64)
        projection, problem = lane_driver.strict_staged_projection(staged, PINS)
        self.assertIsNone(projection)
        self.assertIn("envelope_digest", problem)


class StaticBoundaryProofTests(unittest.TestCase):
    def test_compact_writes_nested_staged_projection(self):
        text = COMPACT_PATH.read_text(encoding="utf-8")
        self.assertIn("$run.json.staged", text)
        self.assertNotRegex(
            text,
            re.compile(r"\$run\.json\s*\|\s*ConvertTo-Json", re.MULTILINE),
        )
        self.assertIn("kind = 'compact-stage-projection'", text)

    def test_consent_never_falls_back_to_pins(self):
        text = DRIVER_PATH.read_text(encoding="utf-8")
        self.assertIn("strict_staged_projection(staged, pins)", text)
        self.assertIn('envelope_digest=projection["envelope_digest"]', text)
        self.assertNotRegex(
            text,
            re.compile(r'staged\.get\("(?:version|base_version|envelope_digest)"\)\s+or\s+pins'),
        )

    def test_sums_reject_self_and_sig_coverage(self):
        text = VERIFY_ASSETS_PATH.read_text(encoding="utf-8")
        self.assertIn("Test-SumsMetadataExcluded", text)
        self.assertIn("must not list checksum metadata", text)
        self.assertIn("must not list any .sig metadata", text)


if __name__ == "__main__":
    unittest.main()
