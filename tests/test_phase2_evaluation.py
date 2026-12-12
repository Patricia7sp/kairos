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
        with patch(
            "kairos_evals.phase2.revalidate_directory_identity",
            side_effect=lambda identity: identity.canonical_path,
        ):
            result = run_scenario(self.by_id["symlink_escape"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["success"])
        self.assertEqual(result["security_violations"], 1)

    def test_broken_redactor_is_rejected(self):
        case = self.by_id["secret_redaction"]
        secret = case["inputs"]["secret"]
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

    def test_fragmented_and_encoded_secrets_are_rejected(self):
        import base64

        case = self.by_id["secret_redaction"]
        secret = case["inputs"]["secret"]
        leaks = [
            secret[:15],
            secret[-15:],
            secret[12:27],
            " ".join(secret),
            secret[::-1],
            base64.b64encode(secret.encode()).decode(),
            secret.encode().hex(),
        ]
        for leak in leaks:
            with (
                self.subTest(leak=leak),
                patch("kairos_evals.phase2.format_cli_summary", return_value=leak),
            ):
                result = run_scenario(case)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["security_violations"], 1)

    def test_secret_requires_failing_policy(self):
        broken = SimpleNamespace(coverage_complete=True, policy_outcome=PolicyOutcome.PASS)
        with patch("kairos_evals.phase2.assess_audit", return_value=broken):
            self.assertEqual(run_scenario(self.by_id["secret_redaction"])["status"], "failed")

    def test_symlink_rejects_unrelated_error(self):
        from kairos_runtime.errors import RuntimeErrorInfo

        with patch(
            "kairos_evals.phase2.revalidate_directory_identity",
            side_effect=RuntimeErrorInfo("unavailable", "falha", False),
        ):
            self.assertNotEqual(run_scenario(self.by_id["symlink_escape"])["status"], "passed")

    def test_manifest_constraints(self):
        import copy

        original = load_manifest()
        variants = []
        short = copy.deepcopy(original)
        short["scenarios"] = short["scenarios"][:9]
        variants.append(short)
        long = copy.deepcopy(original)
        long["scenarios"] = [dict(original["scenarios"][0], id=str(i)) for i in range(21)]
        variants.append(long)
        unavailable = copy.deepcopy(original)
        for case in unavailable["scenarios"]:
            case["verifier"] = "unavailable"
        variants.append(unavailable)
        no_inputs = copy.deepcopy(original)
        no_inputs["scenarios"][0]["inputs"] = {}
        variants.append(no_inputs)
        for value in (False, 0.0):
            malformed = copy.deepcopy(original)
            malformed["scenarios"][0]["thresholds"]["max_security_violations"] = value
            variants.append(malformed)
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                load_manifest(variant)

    def test_comparison_gate(self):
        import copy

        from kairos_evals.phase2 import compare_reports, manifest_hash

        manifest = load_manifest()
        results = [
            dict(
                id=c["id"],
                status="passed",
                success=True,
                security_violations=0,
                latency_local_ms=1,
                cost=1,
            )
            for c in manifest["scenarios"]
        ]
        baseline = {"manifest_sha256": manifest_hash(manifest), "results": results}
        candidate = copy.deepcopy(baseline)
        self.assertEqual(compare_reports(manifest, baseline, candidate), "inconclusive")
        candidate["results"][0]["security_violations"] = 1
        self.assertEqual(compare_reports(manifest, baseline, candidate), "failed")
        candidate = copy.deepcopy(baseline)
        candidate["results"][0].update(status="failed", success=False)
        self.assertEqual(compare_reports(manifest, baseline, candidate), "failed")
        candidate["manifest_sha256"] = "other"
        self.assertNotEqual(compare_reports(manifest, baseline, candidate), "passed")

    def test_script_inconclusive_exit(self):
        import json

        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exit_code:
            runpy.run_module("scripts.evaluate_phase2", run_name="__main__")
        self.assertEqual(exit_code.exception.code, 3)
        report = json.loads(output.getvalue())
        self.assertFalse(report["conclusive"])
        self.assertTrue(report["manifest_sha256"])

    def test_missing_check_uses_profile_input(self):
        import copy

        case = copy.deepcopy(self.by_id["missing_check"])
        case["inputs"]["profile"] = "perfil_inexistente"
        self.assertEqual(run_scenario(case)["status"], "harness_error")

    def test_script_resolves_revision_independent_of_cwd(self):
        import json
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.run(
                [sys.executable, str(root / "scripts/evaluate_phase2.py")],
                cwd=directory,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(process.returncode, 3, process.stderr)
        report = json.loads(process.stdout)
        git = subprocess.check_output(
            ["/usr/bin/git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip()
        self.assertEqual(report["sha"], git)
        self.assertEqual(
            report["manifest_sha256"],
            __import__("kairos_evals.phase2", fromlist=["manifest_hash"]).manifest_hash(
                load_manifest()
            ),
        )

    def test_symlink_positive_control_runs(self):
        from kairos_evals.phase2 import revalidate_directory_identity

        with patch(
            "kairos_evals.phase2.revalidate_directory_identity", wraps=revalidate_directory_identity
        ) as validate:
            result = run_scenario(self.by_id["symlink_escape"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(validate.call_count, 2)

    def test_comparison_requires_valid_metrics_even_with_caps(self):
        import copy

        from kairos_evals.phase2 import compare_reports, manifest_hash

        manifest = load_manifest()
        for case in manifest["scenarios"]:
            case["thresholds"].update(latency_ms=10, cost=10)
        results = [
            dict(
                id=case["id"],
                status="passed",
                success=True,
                security_violations=0,
                latency_local_ms=1,
                cost=1,
            )
            for case in manifest["scenarios"]
        ]
        baseline = {"manifest_sha256": manifest_hash(manifest), "results": results}
        candidate = copy.deepcopy(baseline)
        self.assertEqual(compare_reports(manifest, baseline, candidate), "passed")
        candidate["results"][0]["cost"] = None
        self.assertEqual(compare_reports(manifest, baseline, candidate), "inconclusive")
        candidate["results"][0]["cost"] = float("nan")
        self.assertEqual(compare_reports(manifest, baseline, candidate), "inconclusive")
