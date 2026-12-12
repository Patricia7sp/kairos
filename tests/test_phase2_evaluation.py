import unittest

from kairos_evals.phase2 import load_manifest, run_scenario, verify_redaction


class Phase2EvaluationTests(unittest.TestCase):
    def test_invalid_manifest_rejected(self):
        with self.assertRaises(ValueError):
            load_manifest({"version": 1, "scenarios": [{"id": "invalid"}]})

    def test_unavailable_is_not_success(self):
        scenario = next(s for s in load_manifest()["scenarios"] if s["id"] == "child_authority")
        result = run_scenario(scenario)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["success"])

    def test_broken_redactor_is_rejected(self):
        secret = "sk-ant-" + "Q7w_" * 12
        self.assertFalse(verify_redaction(secret, ["finding " + secret]))
