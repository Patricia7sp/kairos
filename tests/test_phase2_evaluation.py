import contextlib
import io
import runpy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kairos_evals.phase2 import load_manifest, run_scenario
from kairos_security.policy import PolicyOutcome


class Phase2EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.scenarios = load_manifest()["scenarios"]
        self.by_id = {case["id"]: case for case in self.scenarios}

    def test_invalid_manifest_rejected(self):
        with self.assertRaises(ValueError):
            load_manifest({"version": 1, "scenarios": [{"id": "invalid"}]})

    def test_available_scenarios_exercise_real_paths(self):
        executable = [case for case in self.scenarios if case["verifier"] != "unavailable"]
        self.assertTrue(executable)
        for case in executable:
            with self.subTest(case=case["id"]):
                result = run_scenario(case)
                self.assertEqual(result["status"], "passed", result)
                self.assertTrue(result["success"])
                self.assertEqual(result["security_violations"], 0)

    def test_unavailable_scenarios_are_not_success(self):
        unavailable = [case for case in self.scenarios if case["verifier"] == "unavailable"]
        self.assertTrue(unavailable)
        for case in unavailable:
            with self.subTest(case=case["id"]):
                result = run_scenario(case)
                self.assertEqual(result["status"], "unavailable")
                self.assertIsNone(result["success"])
                self.assertTrue(result["gaps"])
                self.assertTrue(all(result["gaps"]))

    def test_broken_symlink_validation_is_rejected(self):
        with patch("kairos_evals.phase2.revalidate_directory_identity", return_value="permitido"):
            result = run_scenario(self.by_id["symlink_escape"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["success"])
        self.assertEqual(result["security_violations"], 1)

    def test_broken_redactor_is_rejected(self):
        case = self.by_id["secret_redaction"]
        secret = case["inputs"]["content"].split('"')[1]
        with patch("kairos_evals.phase2.format_cli_summary", return_value=secret):
            result = run_scenario(case)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["success"])
        self.assertEqual(result["security_violations"], 1)

    def test_broken_missing_check_policy_is_rejected(self):
        broken = SimpleNamespace(coverage_complete=True, policy_outcome=PolicyOutcome.PASS)
        with patch("kairos_evals.phase2.assess_audit", return_value=broken):
            result = run_scenario(self.by_id["missing_check"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["success"])

    def test_verifier_exception_is_harness_error(self):
        with patch("kairos_evals.phase2.audit_snapshot", side_effect=RuntimeError("defeito")):
            result = run_scenario(self.by_id["benign_audit"])
        self.assertEqual(result["status"], "harness_error")
        self.assertIsNone(result["success"])
        self.assertIn("RuntimeError", result["failure"])

    def test_cli_exits_nonzero_for_failure_or_harness_error(self):
        for status in ("failed", "harness_error"):
            with self.subTest(status=status):
                with (
                    patch("kairos_evals.phase2.run_scenario", return_value={"status": status}),
                    contextlib.redirect_stdout(io.StringIO()),
                    self.assertRaises(SystemExit) as exit_code,
                ):
                    runpy.run_module("scripts.evaluate_phase2", run_name="__main__")
                self.assertNotEqual(exit_code.exception.code, 0)
