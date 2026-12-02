from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import author_and_check as app


def model_response(threshold):
    draft = {
        "population_scope": {
            "diseases": ["T2D", "CKD"],
            "medication_context": "currently_taking_metformin",
        },
        "condition": {
            "kind": "numeric",
            "field": "egfr",
            "operator": "<",
            "value": threshold,
            "unit": "mL/min/1.73m2",
        },
        "action": "discontinue_metformin",
        "drug_name": "metformin",
    }
    return SimpleNamespace(
        id=f"controlled-response-{threshold}",
        model="controlled-test-double",
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=json.dumps(draft)),
            )
        ],
    )


def rxnorm_responses():
    # One terminology verification uses two HTTP responses:
    # exact name lookup, then concept properties.
    return [
        {"idGroup": {"rxnormId": ["6809"]}},
        {"properties": {"rxcui": "6809", "name": "metformin", "tty": "IN"}},
    ]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class AuthoringLoopTests(unittest.TestCase):
    def run_scenario(self, thresholds, rx_effect):
        # The real checker reads its registry relative to checker.py.
        # Copy both into a temporary workspace so all artifacts stay isolated.
        with TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            shutil.copy2(REPO / "checker.py", workspace / "checker.py")
            shutil.copytree(REPO / "data", workspace / "data")

            log = io.StringIO()
            with (
                patch.object(app, "ROOT", workspace),
                patch.dict(
                    app.os.environ,
                    {
                        "DEEPSEEK_API_KEY": "test-key-not-sent",
                        "DEEPSEEK_MODEL": "controlled-test-double",
                    },
                ),
                patch.object(app, "OpenAI") as sdk,
                patch.object(app, "get_rx_json", side_effect=rx_effect) as rx,
                patch.object(
                    app, "urlopen",
                    side_effect=AssertionError("Unexpected live RxNorm request"),
                ),
                redirect_stdout(log),
            ):
                client = sdk.return_value.__enter__.return_value
                generate = client.chat.completions.create
                generate.side_effect = [
                    model_response(threshold) for threshold in thresholds
                ]

                exit_code = app.main()

                # Read what was actually sent to the mock SDK on each call.
                messages = [
                    call.kwargs["messages"][-1]["content"]
                    for call in generate.call_args_list
                ]
                rx_urls = [call.args[0] for call in rx.call_args_list]

            runs = list((workspace / "output" / "iteration3").iterdir())
            self.assertEqual(len(runs), 1, log.getvalue())
            run_dir = runs[0]
            trace = read_json(run_dir / "trace.json")
            reports = {
                path.name: read_json(path)
                for path in run_dir.glob("attempt-*.check.json")
            }
            artifacts = {path.name for path in run_dir.iterdir()}

        self.assertEqual(trace["exit_code"], exit_code)
        self.assertEqual(trace["clinical_validation"], "not_performed")
        self.assertEqual(trace["runtime_export"], "not_performed")
        return trace, reports, artifacts, messages, rx_urls

    def assert_threshold_mismatch(self, report):
        item = report["results"][0]
        self.assertEqual(item["reference_id"], "RM_REF_001")
        self.assertEqual(item["status"], "rejected")
        self.assertEqual(len(item["diagnostics"]), 1)
        diagnostic = item["diagnostics"][0]
        self.assertEqual(diagnostic["code"], "FIELD_MISMATCH")
        self.assertEqual(diagnostic["field"], "condition")
        self.assertEqual(diagnostic["expected"]["value"], 30)
        self.assertEqual(diagnostic["actual"]["value"], 45)

    def test_corrected_second_draft_reaches_review_pending(self):
        trace, reports, files, messages, rx_urls = self.run_scenario(
            [45, 30], rxnorm_responses()
        )
        self.assertEqual(len(messages), 2)
        self.assertEqual(len(trace["attempts"]), 2)
        self.assertEqual(trace["final_status"], "review_pending")
        self.assertEqual(trace["exit_code"], 0)

        self.assert_threshold_mismatch(reports["attempt-1.check.json"])
        self.assertIn("FIELD_MISMATCH: condition", messages[1])
        self.assertIn(
            "FIELD_MISMATCH: condition",
            trace["attempts"][0]["repair_feedback"],
        )
        second = reports["attempt-2.check.json"]
        self.assertEqual(second["diagnostic_count"], 0)
        self.assertEqual(second["results"][0]["status"], "review_pending")

        first_drug, second_drug = [
            item["drug_check"] for item in trace["attempts"]
        ]
        self.assertEqual(first_drug["status"], "verified")
        self.assertEqual(second_drug["status"], "verified")
        self.assertIs(first_drug["cached"], False)
        self.assertIs(second_drug["cached"], True)
        self.assertEqual(len(rx_urls), 2)
        self.assertIn("name=metformin", rx_urls[0])
        self.assertIn("/rxcui/6809/properties.json", rx_urls[1])
        self.assertIn("attempt-2.raw.txt", files)

    def test_second_mismatch_stops_without_a_third_attempt(self):
        trace, reports, files, messages, rx_urls = self.run_scenario(
            [45, 45], rxnorm_responses()
        )
        self.assertEqual(len(messages), 2)
        self.assertEqual(len(trace["attempts"]), 2)
        self.assertEqual(trace["final_status"], "rejected")
        self.assertEqual(trace["exit_code"], 1)
        self.assert_threshold_mismatch(reports["attempt-1.check.json"])
        self.assert_threshold_mismatch(reports["attempt-2.check.json"])
        self.assertNotIn("repair_feedback", trace["attempts"][1])
        self.assertFalse(any(name.startswith("attempt-3") for name in files))
        self.assertEqual(len(rx_urls), 2)

    def test_rxnorm_timeout_does_not_trigger_repair(self):
        trace, reports, files, messages, rx_urls = self.run_scenario(
            [30], TimeoutError("controlled timeout")
        )
        self.assertEqual(len(messages), 1)
        self.assertEqual(len(rx_urls), 1)
        self.assertEqual(len(trace["attempts"]), 1)
        self.assertEqual(trace["final_status"], "external_check_unavailable")
        self.assertEqual(trace["exit_code"], 2)

        first = trace["attempts"][0]
        self.assertEqual(first["local_status"], "review_pending")
        self.assertEqual(first["drug_check"]["status"],
                         "external_check_unavailable")
        self.assertEqual(first["drug_check"]["error_type"], "TimeoutError")
        self.assertNotIn("repair_feedback", first)
        self.assertEqual(reports["attempt-1.check.json"]["diagnostic_count"], 0)
        self.assertFalse(any(name.startswith("attempt-2") for name in files))


if __name__ == "__main__":
    unittest.main(verbosity=2)