"""`kairos security-events` lê, investiga e retém pelo mesmo caminho das funções."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import mock

from kairos_cli.main import main
from kairos_security.events import SecurityContext, emit_security_event, security_context


def _run(*argv: str) -> tuple[int, str]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = main(list(argv))
    return code, output.getvalue()


class SecurityEventsCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        patcher = mock.patch.dict(os.environ, {"KAIROS_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def deny(self, when: datetime):
        context = SecurityContext(
            home=self.home,
            session_id="s1",
            project_id="proj-a",
            task_id="t1",
            policy_revision="pol",
            config_revision="cfg",
        )
        with security_context(context):
            emit_security_event(
                "workspace.denied",
                result="denied",
                reason="outside_root",
                target_ref="workspace",
                clock=lambda: when,
            )

    def test_reading_commands_report_absence_without_creating_state(self):
        for argv in (
            ("security-events", "list", "--json"),
            ("security-events", "timeline", "--project", "proj-a", "--json"),
            ("security-events", "investigate", "--json"),
            ("security-events", "retention", "--json"),
        ):
            with self.subTest(argv=argv):
                code, out = _run(*argv)
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(out)["state"], "unavailable")
        self.assertFalse((self.home / "logs").exists())

    def test_list_timeline_and_investigate_read_real_events(self):
        now = datetime.now(UTC)
        for seconds in range(6):
            self.deny(now - timedelta(minutes=5, seconds=seconds))
        code, out = _run("security-events", "list", "--project", "proj-a", "--json")
        self.assertEqual((code, len(json.loads(out)["events"])), (0, 6))
        code, out = _run("security-events", "timeline", "--project", "proj-a")
        self.assertEqual(code, 0)
        self.assertIn("workspace.denied", out)
        code, out = _run("security-events", "investigate", "--json")
        rules = {item["rule"] for item in json.loads(out)["hypotheses"]}
        self.assertEqual(code, 0)
        self.assertIn("denial_burst", rules)

    def test_hold_retention_and_release_round_trip(self):
        old = datetime.now(UTC) - timedelta(days=45)
        self.deny(old)
        day = old.date().isoformat()
        code, _ = _run("security-events", "hold", "--id", "inc-9", "--start", day, "--end", day)
        self.assertEqual(code, 0)
        code, out = _run("security-events", "retention", "--apply", "--json")
        segments = {item["day"]: item["state"] for item in json.loads(out)["segments"]}
        self.assertEqual((code, segments[day]), (0, "held"))
        self.assertEqual(_run("security-events", "release", "--id", "inc-9")[0], 0)
        self.assertEqual(_run("security-events", "release", "--id", "inc-9")[0], 1)
        code, out = _run("security-events", "retention", "--apply", "--json")
        self.assertIn(date.fromisoformat(day).isoformat(), json.loads(out)["scheduled"])

    def test_status_reports_persisted_degradation_and_ceiling_from_another_process(self):
        import subprocess
        import sys

        (self.home / "config.yaml").write_text("security_events:\n  max_bytes: 65536\n")
        outcome = emit_security_event(
            "workspace.denied",
            result="denied",
            reason="outside_root",
            target_ref="workspace",
            home=self.home,
        )
        self.assertEqual(outcome.status, "unbound")
        now = datetime.now(UTC)
        while (self.home / "logs" / "security").exists() and sum(
            path.stat().st_size for path in (self.home / "logs" / "security").glob("events-*")
        ) < 0.85 * 65536:
            self.deny(now)
        script = (
            "import sys\n"
            "from kairos_cli.main import main\n"
            "sys.exit(main(['security-events', 'status', '--json']))\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "KAIROS_HOME": str(self.home)},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        status = json.loads(completed.stdout)
        self.assertEqual(status["state"], "ready")
        self.assertGreaterEqual(status["degradation"]["counts"]["unbound"], 1)
        self.assertTrue(status["journal"]["near_ceiling"])
        self.assertEqual(status["journal"]["max_bytes"], 65536)

    def test_degradation_reset_is_explicit_and_recorded(self):
        emit_security_event(
            "workspace.denied",
            result="denied",
            reason="outside_root",
            target_ref="workspace",
            home=self.home,
        )
        code, out = _run("security-events", "status", "--json")
        self.assertGreaterEqual(json.loads(out)["degradation"]["counts"]["unbound"], 1)
        code, out = _run("security-events", "status", "--reset-degradation", "--json")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(set(payload["degradation"]["counts"].values()), {0})
        self.assertGreaterEqual(payload["reset_from"]["counts"]["unbound"], 1)
        code, out = _run("security-events", "list", "--json")
        codes = [event["code"] for event in json.loads(out)["events"]]
        self.assertIn("security_journal.degradation_reset", codes)

    def test_status_without_journal_is_unavailable(self):
        code, out = _run("security-events", "status", "--json")
        self.assertEqual((code, json.loads(out)["state"]), (1, "unavailable"))
        self.assertFalse((self.home / "logs").exists())

    def test_invalid_hold_is_refused(self):
        code, out = _run(
            "security-events",
            "hold",
            "--id",
            "../x",
            "--start",
            "2026-01-02",
            "--end",
            "2026-01-01",
        )
        self.assertEqual(code, 2)
        self.assertIn("Erro", out)


if __name__ == "__main__":
    unittest.main()
