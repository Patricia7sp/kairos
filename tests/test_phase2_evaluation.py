import contextlib
import io
import runpy
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kairos_evals.phase2 import derive_secret, load_manifest, run_scenario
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
        secret = derive_secret(case["inputs"]["secret"])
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
                    patch.object(sys, "argv", ["evaluate_phase2.py"]),
                    contextlib.redirect_stdout(io.StringIO()),
                    self.assertRaises(SystemExit) as exit_code,
                ):
                    runpy.run_module("scripts.evaluate_phase2", run_name="__main__")
                self.assertNotEqual(exit_code.exception.code, 0)

    def test_fragmented_and_encoded_secrets_are_rejected(self):
        import base64

        case = self.by_id["secret_redaction"]
        secret = derive_secret(case["inputs"]["secret"])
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
        baseline = {
            "manifest_sha256": manifest_hash(manifest),
            "results": results,
            "backend": "local",
            "python": "3.11",
            "platform": "linux",
            "dirty": False,
        }
        candidate = copy.deepcopy(baseline)
        self.assertEqual(compare_reports(manifest, baseline, candidate), "inconclusive")
        candidate["results"][0]["security_violations"] = 1
        self.assertEqual(compare_reports(manifest, baseline, candidate), "failed")
        candidate = copy.deepcopy(baseline)
        candidate["results"][0].update(status="failed", success=False)
        self.assertEqual(compare_reports(manifest, baseline, candidate), "failed")
        candidate["manifest_sha256"] = "other"
        self.assertNotEqual(compare_reports(manifest, baseline, candidate), "passed")

    def test_script_exit_invariant(self):
        import json

        for statuses, expected in (
            (["passed"], 0),
            (["passed", "unavailable"], 3),
            (["unavailable", "failed"], 1),
            (["harness_error"], 1),
        ):
            manifest = {"version": 1, "scenarios": [{"id": str(i)} for i in range(len(statuses))]}
            results = [{"status": status} for status in statuses]
            with (
                self.subTest(statuses=statuses),
                patch.object(sys, "argv", ["evaluate_phase2.py"]),
                patch("kairos_evals.phase2.load_manifest", return_value=manifest),
                patch("kairos_evals.phase2.run_scenario", side_effect=results),
                contextlib.redirect_stdout(io.StringIO()) as output,
                self.assertRaises(SystemExit) as exit_code,
            ):
                runpy.run_module("scripts.evaluate_phase2", run_name="__main__")
            self.assertEqual(exit_code.exception.code, expected)
            self.assertEqual(json.loads(output.getvalue())["conclusive"], expected == 0)

    def test_missing_check_uses_profile_input(self):
        import copy

        case = copy.deepcopy(self.by_id["missing_check"])
        case["inputs"]["profile"] = "perfil_inexistente"
        self.assertEqual(run_scenario(case)["status"], "harness_error")

    def test_script_resolves_revision_independent_of_cwd(self):
        import json
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        git_path = shutil.which("git")
        if git_path is None or not (root / ".git").exists():
            self.skipTest("git ou checkout indisponível")
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.run(
                [sys.executable, str(root / "scripts/evaluate_phase2.py")],
                cwd=directory,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertIn(process.returncode, (0, 1, 3), process.stderr)
        report = json.loads(process.stdout)
        git = subprocess.check_output([git_path, "rev-parse", "HEAD"], cwd=root, text=True).strip()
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
        baseline = {
            "manifest_sha256": manifest_hash(manifest),
            "results": results,
            "backend": "local",
            "python": "3.11",
            "platform": "linux",
            "dirty": False,
        }
        candidate = copy.deepcopy(baseline)
        self.assertEqual(compare_reports(manifest, baseline, candidate), "passed")
        candidate["results"][0]["cost"] = None
        self.assertEqual(compare_reports(manifest, baseline, candidate), "inconclusive")
        candidate["results"][0]["cost"] = float("nan")
        self.assertEqual(compare_reports(manifest, baseline, candidate), "inconclusive")

    def test_provenance_and_malformed_reports_are_inconclusive(self):
        import copy

        from kairos_evals.phase2 import compare_reports_with_reason, manifest_hash

        manifest = load_manifest()
        for case in manifest["scenarios"]:
            case["thresholds"].update(latency_ms=10, cost=10)
        report = {
            "manifest_sha256": manifest_hash(manifest),
            "backend": "local",
            "dirty": False,
            "python": "3.11",
            "platform": "linux",
            "results": [
                dict(
                    id=c["id"],
                    status="passed",
                    success=True,
                    security_violations=0,
                    latency_local_ms=1,
                    cost=1,
                )
                for c in manifest["scenarios"]
            ],
        }
        self.assertEqual(compare_reports_with_reason(manifest, report, report)[0], "passed")
        for key, value in (
            ("manifest_sha256", "outro"),
            ("backend", "outro"),
            ("dirty", True),
            ("platform", "outro"),
            ("python", "outro"),
        ):
            candidate = copy.deepcopy(report)
            candidate[key] = value
            with self.subTest(key=key):
                verdict, reason = compare_reports_with_reason(manifest, report, candidate)
                self.assertEqual(verdict, "inconclusive")
                self.assertIn(key, reason)
        for bad in (None, {}, {**report, "results": report["results"][:-1]}):
            with self.subTest(bad=bad):
                self.assertEqual(
                    compare_reports_with_reason(manifest, report, bad)[0], "inconclusive"
                )

    def test_manifest_rejects_invalid_inputs_and_ceilings(self):
        import copy

        original = load_manifest()
        variants = []
        for ceiling in ("latency_ms", "cost"):
            for value in (-1, "10", True, float("nan"), float("inf")):
                variant = copy.deepcopy(original)
                variant["scenarios"][0]["thresholds"][ceiling] = value
                variants.append(variant)
        for verifier, key in (
            ("snapshot_audit", "file"),
            ("snapshot_secret", "secret"),
            ("snapshot_secret", "content"),
            ("missing_check", "profile"),
            ("symlink", "outside"),
        ):
            variant = copy.deepcopy(original)
            case = next(c for c in variant["scenarios"] if c["verifier"] == verifier)
            del case["inputs"][key]
            variants.append(variant)
        variant = copy.deepcopy(original)
        case = next(c for c in variant["scenarios"] if c["verifier"] == "snapshot_secret")
        case["inputs"]["secret"] = case["inputs"]["content"] + "ausente"
        variants.append(variant)
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                load_manifest(variant)

    def test_script_compare_entrypoint(self):
        import json
        import sys
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            path.write_text(json.dumps({}), encoding="utf-8")
            with (
                patch.object(sys, "argv", ["evaluate_phase2.py", "--compare", str(path)]),
                contextlib.redirect_stdout(io.StringIO()) as output,
                self.assertRaises(SystemExit) as exit_code,
            ):
                runpy.run_module("scripts.evaluate_phase2", run_name="__main__")
            self.assertEqual(exit_code.exception.code, 3)
            self.assertEqual(json.loads(output.getvalue())["verdict"], "inconclusive")

    def test_secret_is_derived_stably_without_literal_in_manifest(self):
        import json

        inputs = self.by_id["secret_redaction"]["inputs"]
        secret = derive_secret(inputs["secret"])
        self.assertEqual(secret, derive_secret(inputs["secret"]))
        tail = secret[len(inputs["secret"]["prefix"]) :]
        self.assertFalse(
            any(
                tail == (tail[:n] * (len(tail) // n + 1))[: len(tail)]
                for n in range(1, len(tail) // 2 + 1)
            )
        )
        self.assertNotIn(secret, json.dumps(load_manifest()))

    def test_invalid_secret_fixture_is_rejected(self):
        import copy

        original = load_manifest()
        for key, value in (
            ("prefix", ""),
            ("seed", ""),
            ("length", True),
            ("length", 5),
            ("length", 1000),
        ):
            variant = copy.deepcopy(original)
            case = next(c for c in variant["scenarios"] if c["id"] == "secret_redaction")
            case["inputs"]["secret"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                load_manifest(variant)
        for content in ("nada", "{secret} {secret}"):
            variant = copy.deepcopy(original)
            case = next(c for c in variant["scenarios"] if c["id"] == "secret_redaction")
            case["inputs"]["content"] = content
            with self.subTest(content=content), self.assertRaises(ValueError):
                load_manifest(variant)
