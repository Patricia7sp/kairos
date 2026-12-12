"""Investigação somente leitura: hipóteses com confiança e linha do tempo por projeto."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kairos_security.events import SecurityContext, emit_security_event, security_context
from kairos_security.investigation import investigate, project_timeline

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
SECRET = "ghp_" + "Xy7" * 12
PATH = "/home/operadora/projetos/cliente/.env"


class _Investigation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def context(self, project="proj-a", task="t1"):
        return SecurityContext(
            home=self.home,
            session_id=f"s-{project}",
            project_id=project,
            task_id=task,
            policy_revision="pol-1",
            config_revision="cfg-1",
        )

    def deny(self, when, *, project="proj-a", reason="outside_root"):
        with security_context(self.context(project)):
            outcome = emit_security_event(
                "workspace.denied",
                result="denied",
                reason=reason,
                target_ref="workspace",
                clock=lambda: when,
            )
        self.assertEqual(outcome.status, "written")

    def tool_denial(self, when, *, project="proj-a"):
        with security_context(self.context(project)):
            outcome = emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id="call_1",
                tool_name="terminal",
                tool_arguments={"command": f"cat {PATH} {SECRET}"},
                clock=lambda: when,
            )
        self.assertEqual(outcome.status, "written")

    def change(self, when, code="credential.changed", reason="rotated"):
        target = "credential:openrouter" if code == "credential.changed" else "policy"
        revisions = {"policy": "pol-2"} if code == "policy.changed" else None
        outcome = emit_security_event(
            code,
            result="changed",
            reason=reason,
            target_ref=target,
            home=self.home,
            revisions=revisions,
            clock=lambda: when,
        )
        self.assertEqual(outcome.status, "written")

    def rules(self, report):
        return {hypothesis.rule: hypothesis for hypothesis in report.hypotheses}


class SuspicionRuleTests(_Investigation):
    def test_denial_burst_confidence_grows_with_density(self):
        for index in range(4):
            self.tool_denial(NOW - timedelta(minutes=30, seconds=-index))
        self.assertNotIn("denial_burst", self.rules(investigate(self.home, now=NOW)))

        self.tool_denial(NOW - timedelta(minutes=29))
        self.tool_denial(NOW - timedelta(minutes=28))
        medium = self.rules(investigate(self.home, now=NOW))["denial_burst"]
        for index in range(12):
            self.tool_denial(NOW - timedelta(minutes=27, seconds=index))
        high = self.rules(investigate(self.home, now=NOW))["denial_burst"]
        self.assertLess(medium.confidence, high.confidence)
        self.assertEqual(medium.project_id, "proj-a")
        self.assertGreaterEqual(len(high.event_ids), 15)

    def test_spread_out_denials_are_not_a_burst(self):
        for index in range(8):
            self.tool_denial(NOW - timedelta(hours=8) + timedelta(minutes=45 * index))
        self.assertNotIn("denial_burst", self.rules(investigate(self.home, now=NOW)))

    def test_scope_escapes_raise_confidence_with_repetition(self):
        self.deny(NOW - timedelta(hours=1))
        single = self.rules(investigate(self.home, now=NOW))["out_of_scope"]
        self.deny(NOW - timedelta(minutes=40), reason="protected_location")
        self.deny(NOW - timedelta(minutes=20), reason="link_or_special_file")
        repeated = self.rules(investigate(self.home, now=NOW))["out_of_scope"]
        self.assertLess(single.confidence, repeated.confidence)
        self.assertEqual(len(repeated.event_ids), 3)

    def test_change_followed_by_denials_is_more_suspicious_than_change_alone(self):
        self.change(NOW - timedelta(hours=5))
        alone = self.rules(investigate(self.home, now=NOW))["change_then_denial"]
        self.change(NOW - timedelta(hours=2), code="policy.changed", reason="policy_updated")
        for minutes in (10, 20, 30):
            self.tool_denial(NOW - timedelta(hours=2) + timedelta(minutes=minutes))
        followed = [
            hypothesis
            for hypothesis in investigate(self.home, now=NOW).hypotheses
            if hypothesis.rule == "change_then_denial"
        ]
        self.assertEqual(len(followed), 2)
        self.assertLess(alone.confidence, max(item.confidence for item in followed))

    def test_events_outside_the_window_are_ignored(self):
        for index in range(10):
            self.tool_denial(NOW - timedelta(days=3, seconds=index))
        report = investigate(self.home, now=NOW, window=timedelta(hours=24))
        self.assertEqual(report.hypotheses, ())
        self.assertEqual(report.events_considered, 0)

    def test_project_scope_does_not_leak_other_projects(self):
        for index in range(6):
            self.tool_denial(NOW - timedelta(minutes=5, seconds=index), project="proj-b")
        self.assertEqual(investigate(self.home, project_id="proj-a", now=NOW).hypotheses, ())
        self.assertIn(
            "denial_burst", self.rules(investigate(self.home, project_id="proj-b", now=NOW))
        )


class HonestReportingTests(_Investigation):
    def test_hypotheses_are_never_confirmations(self):
        for index in range(20):
            self.tool_denial(NOW - timedelta(minutes=3, seconds=index))
        self.deny(NOW - timedelta(minutes=1))
        self.change(NOW - timedelta(minutes=10))
        report = investigate(self.home, now=NOW)
        self.assertTrue(report.hypotheses)
        for hypothesis in report.hypotheses:
            self.assertEqual(hypothesis.status, "hypothesis")
            self.assertGreater(hypothesis.confidence, 0)
            self.assertLess(hypothesis.confidence, 1)
            self.assertIn(hypothesis.level, {"low", "medium", "high"})
        payload = report.as_dict()
        self.assertEqual({item["status"] for item in payload["hypotheses"]}, {"hypothesis"})

    def test_missing_or_corrupt_journal_is_unknown_not_clean(self):
        missing = investigate(self.home, now=NOW)
        self.assertEqual(missing.state, "unavailable")
        self.assertEqual(missing.hypotheses, ())
        self.assertTrue(missing.limitations)
        self.deny(NOW)
        (segment,) = (self.home / "logs" / "security").glob("events-*.jsonl")
        segment.write_text("{corrompido\n")
        broken = investigate(self.home, now=NOW)
        self.assertEqual((broken.state, broken.hypotheses), ("error", ()))
        self.assertEqual(project_timeline(self.home, "proj-a")["state"], "error")

    def test_report_and_timeline_carry_no_secret_or_path(self):
        for index in range(6):
            self.tool_denial(NOW - timedelta(minutes=2, seconds=index))
        report = json.dumps(investigate(self.home, now=NOW).as_dict())
        timeline = json.dumps(project_timeline(self.home, "proj-a"))
        for text in (report, timeline):
            self.assertNotIn(SECRET, text)
            self.assertNotIn(PATH, text)
            self.assertNotIn(str(self.home), text)


class ReadOnlyTests(_Investigation):
    def snapshot(self):
        return {
            path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in sorted((self.home / "logs" / "security").iterdir())
        }

    def test_investigation_never_writes_or_discards(self):
        self.assertEqual(project_timeline(self.home, "proj-a")["state"], "unavailable")
        investigate(self.home, now=NOW)
        self.assertFalse((self.home / "logs").exists())
        self.deny(NOW - timedelta(days=90))
        self.deny(NOW - timedelta(minutes=1))
        before = self.snapshot()
        investigate(self.home, now=NOW, window=timedelta(days=120))
        project_timeline(self.home, "proj-a")
        self.assertEqual(self.snapshot(), before)


class TimelineTests(_Investigation):
    def test_timeline_merges_project_and_declared_global_events(self):
        self.deny(NOW - timedelta(hours=3))
        self.change(NOW - timedelta(hours=2))
        self.deny(NOW - timedelta(hours=1), project="proj-b")
        emit_security_event(
            "inbound.sender_denied",
            result="denied",
            reason="sender_not_allowed",
            target_ref="channel:slack",
            home=self.home,
            clock=lambda: NOW - timedelta(minutes=30),
        )
        self.tool_denial(NOW - timedelta(minutes=10))
        result = project_timeline(self.home, "proj-a")
        self.assertEqual(result["state"], "ready")
        codes = [entry["code"] for entry in result["entries"]]
        self.assertEqual(codes, ["workspace.denied", "credential.changed", "tool.denied"])
        stamps = [entry["timestamp"] for entry in result["entries"]]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(
            [entry["scope"] for entry in result["entries"]], ["project", "global", "project"]
        )
        windowed = project_timeline(
            self.home, "proj-a", since=NOW - timedelta(hours=2, minutes=30), until=NOW
        )
        self.assertEqual(len(windowed["entries"]), 2)

    def test_invalid_project_is_refused(self):
        self.assertEqual(project_timeline(self.home, "../x")["state"], "error")


if __name__ == "__main__":
    unittest.main()
