import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from checker import check_candidates, load_json, REFERENCE_PATH


class CheckerTests(unittest.TestCase):
    def setUp(self):
        self.references = load_json(REFERENCE_PATH)
        self.candidates = load_json(
            ROOT / "examples" / "candidates.manual.json"
        )

    def report(self, candidates=None):
        return check_candidates(
            self.candidates if candidates is None else candidates,
            self.references,
        )

    def assert_rejected_field(self, field):
        report = self.report()
        self.assertFalse(report["ok"])
        self.assertEqual(report["results"][0]["status"], "rejected")
        fields = {
            item["field"]
            for item in report["results"][0]["diagnostics"]
        }
        self.assertIn(field, fields)

    def test_01_manual_examples_pass(self):
        report = self.report()
        self.assertTrue(report["ok"])
        self.assertEqual(report["candidate_count"], 3)
        self.assertEqual(report["diagnostic_count"], 0)
        self.assertTrue(all(
            item["status"] == "review_pending"
            for item in report["results"]
        ))

    def test_02_missing_source_rejected(self):
        del self.candidates[0]["source_id"]
        self.assert_rejected_field("source_id")

    def test_03_wrong_unit_rejected(self):
        self.candidates[0]["condition"]["unit"] = "mg/dL"
        self.assert_rejected_field("condition")

    def test_04_wrong_threshold_rejected(self):
        self.candidates[0]["condition"]["value"] = 45
        self.assert_rejected_field("condition")

    def test_05_missing_population_rejected(self):
        del self.candidates[0]["population_scope"]
        self.assert_rejected_field("population_scope")

    def test_06_temporal_simplification_rejected(self):
        self.candidates[2]["condition"] = {
            "kind": "numeric",
            "field": "egfr",
            "operator": "<",
            "value": 60,
            "unit": "mL/min/1.73m2",
        }
        report = self.report()
        self.assertEqual(report["results"][2]["status"], "rejected")
        self.assertTrue(any(
            item["field"] == "condition"
            for item in report["results"][2]["diagnostics"]
        ))

    def test_07_unknown_and_duplicate_ids_rejected(self):
        unknown = copy.deepcopy(self.candidates)
        unknown[0]["reference_id"] = "UNKNOWN"

        duplicate = copy.deepcopy(self.candidates)
        duplicate.append(copy.deepcopy(duplicate[0]))

        for candidates, expected_code in [
            (unknown, "UNKNOWN_REFERENCE_ID"),
            (duplicate, "DUPLICATE_REFERENCE_ID"),
        ]:
            with self.subTest(code=expected_code):
                report = self.report(candidates)
                codes = {
                    diagnostic["code"]
                    for result in report["results"]
                    for diagnostic in result["diagnostics"]
                }
                self.assertIn(expected_code, codes)
                self.assertFalse(report["ok"])

    def test_08_candidate_cannot_promote_approval(self):
        cases = [
            ("runtime_status", "exported"),
            ("clinical_review", "approved"),
            ("status", "approved"),
        ]
        for field, value in cases:
            with self.subTest(field=field):
                candidates = copy.deepcopy(self.candidates)
                candidates[0][field] = value
                report = self.report(candidates)
                self.assertFalse(report["ok"])
                self.assertEqual(
                    report["results"][0]["status"], "rejected"
                )


if __name__ == "__main__":
    unittest.main()