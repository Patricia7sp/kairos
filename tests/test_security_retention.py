"""Retenção do diário de segurança: idade, teto, aviso antes do descarte e hold."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from kairos_observability.security_journal import RetentionPolicy, load_retention_policy
from kairos_observability.security_retention import (
    apply_retention,
    list_holds,
    place_hold,
    release_hold,
    retention_status,
)
from kairos_security.events import (
    SecurityContext,
    emit_security_event,
    read_security_events,
    security_context,
)

T0 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)


class Clock:
    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> datetime:
        self.now += timedelta(**delta)
        return self.now


def _snapshot(home: Path) -> dict[str, tuple[int, int]]:
    directory = home / "logs" / "security"
    return {
        path.name: (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(directory.iterdir())
    }


class _Journal(unittest.TestCase):
    policy = RetentionPolicy(days=30, warn_lead=timedelta(days=1))

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.context = SecurityContext(
            home=self.home,
            session_id="s1",
            project_id="p1",
            task_id="t1",
            policy_revision="pol",
            config_revision="cfg",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def write_at(self, moment: datetime, count: int = 1, policy=None):
        with security_context(self.context):
            for _ in range(count):
                outcome = emit_security_event(
                    "workspace.denied",
                    result="denied",
                    reason="outside_root",
                    target_ref="workspace",
                    clock=lambda: moment,
                    policy=policy or self.policy,
                )
                self.assertEqual(outcome.status, "written")

    def segment(self, day: date) -> Path:
        return self.home / "logs" / "security" / f"events-{day:%Y%m%d}.jsonl"

    def codes(self) -> list[str]:
        return [event["code"] for event in read_security_events(self.home, limit=5000)["events"]]


class AgeRetentionTests(_Journal):
    def test_default_policy_keeps_thirty_days(self):
        self.assertEqual(load_retention_policy(self.home).days, 30)

    def test_expired_segment_is_warned_before_it_is_discarded(self):
        self.write_at(T0)
        clock = Clock(T0 + timedelta(days=31))
        first = apply_retention(self.home, policy=self.policy, now=clock())
        self.assertEqual(first.state, "ready")
        self.assertEqual(first.scheduled, (T0.date(),))
        self.assertEqual(first.discarded, ())
        self.assertTrue(self.segment(T0.date()).exists())
        self.assertIn("retention.discard_scheduled", self.codes())

        clock.advance(hours=23)
        self.assertEqual(apply_retention(self.home, policy=self.policy, now=clock()).discarded, ())
        self.assertTrue(self.segment(T0.date()).exists())

        clock.advance(hours=1)
        done = apply_retention(self.home, policy=self.policy, now=clock())
        self.assertEqual(done.discarded, (T0.date(),))
        self.assertFalse(self.segment(T0.date()).exists())
        self.assertIn("retention.discarded", self.codes())

    def test_warning_ahead_of_expiry_allows_discard_on_time(self):
        self.write_at(T0)
        expiry = datetime.combine(T0.date() + timedelta(days=31), datetime.min.time(), UTC)
        early = apply_retention(self.home, policy=self.policy, now=expiry - timedelta(hours=30))
        self.assertEqual(early.scheduled, ())
        warned = apply_retention(self.home, policy=self.policy, now=expiry - timedelta(hours=24))
        self.assertEqual(warned.scheduled, (T0.date(),))
        before = apply_retention(self.home, policy=self.policy, now=expiry - timedelta(seconds=1))
        self.assertEqual(before.discarded, ())
        on_time = apply_retention(self.home, policy=self.policy, now=expiry)
        self.assertEqual(on_time.discarded, (T0.date(),))

    def test_warning_that_cannot_be_recorded_does_not_schedule(self):
        from unittest import mock

        from kairos_security import events

        self.write_at(T0)
        later = T0 + timedelta(days=31)
        refused = events.EmitOutcome("storage_full")
        with mock.patch.object(events, "emit_security_event", return_value=refused):
            blocked = apply_retention(self.home, policy=self.policy, now=later)
        self.assertEqual(blocked.scheduled, ())
        self.assertEqual(blocked.warning_failed, (T0.date(),))
        # Mesmo bem depois, sem aviso registrado nada é descartado.
        retry = apply_retention(self.home, policy=self.policy, now=later + timedelta(days=3))
        self.assertEqual((retry.scheduled, retry.discarded), ((T0.date(),), ()))
        self.assertTrue(self.segment(T0.date()).exists())

    def test_recent_segments_are_kept(self):
        self.write_at(T0)
        report = apply_retention(self.home, policy=self.policy, now=T0 + timedelta(days=10))
        self.assertEqual((report.scheduled, report.discarded), ((), ()))
        self.assertEqual({segment.state for segment in report.segments}, {"kept"})

    def test_configured_retention_is_applied(self):
        (self.home / "config.yaml").write_text(
            "security_events:\n  retention_days: 7\n  warn_lead_hours: 2\n"
        )
        policy = load_retention_policy(self.home)
        self.assertEqual((policy.days, policy.warn_lead), (7, timedelta(hours=2)))
        self.write_at(T0, policy=policy)
        now = T0 + timedelta(days=9)
        self.assertEqual(apply_retention(self.home, now=now).scheduled, (T0.date(),))
        self.assertEqual(
            apply_retention(self.home, now=now + timedelta(hours=2)).discarded, (T0.date(),)
        )

    def test_invalid_configuration_discards_nothing(self):
        self.write_at(T0)
        (self.home / "config.yaml").write_text("security_events:\n  retention_days: -1\n")
        for _ in range(2):
            report = apply_retention(self.home, now=T0 + timedelta(days=90))
            self.assertEqual((report.state, report.error), ("error", "invalid_policy"))
        self.assertTrue(self.segment(T0.date()).exists())


class IncidentHoldTests(_Journal):
    def test_hold_prevents_discard_and_release_restarts_the_warning(self):
        self.write_at(T0)
        self.write_at(T0 + timedelta(days=1))
        clock = Clock(T0 + timedelta(days=30, hours=12))
        place_hold(self.home, "inc-1", start=T0.date(), end=T0.date(), now=clock())
        self.assertEqual([hold.hold_id for hold in list_holds(self.home)], ["inc-1"])
        clock.advance(days=9, hours=12)
        for _ in range(3):
            report = apply_retention(self.home, policy=self.policy, now=clock())
            clock.advance(days=5)
        self.assertTrue(self.segment(T0.date()).exists(), "segmento sob hold não sai")
        self.assertFalse(self.segment(T0.date() + timedelta(days=1)).exists())
        held = {segment.day: segment.state for segment in report.segments}
        self.assertEqual(held[T0.date()], "held")

        self.assertTrue(release_hold(self.home, "inc-1", now=clock()))
        self.assertFalse(release_hold(self.home, "inc-1", now=clock()))
        after = apply_retention(self.home, policy=self.policy, now=clock())
        self.assertEqual((after.scheduled, after.discarded), ((T0.date(),), ()))
        self.assertTrue(self.segment(T0.date()).exists())
        self.assertIn("retention.hold_placed", self.codes())
        self.assertIn("retention.hold_released", self.codes())

    def test_warning_given_before_a_hold_does_not_survive_it(self):
        self.write_at(T0)
        clock = Clock(T0 + timedelta(days=31))
        self.assertEqual(
            apply_retention(self.home, policy=self.policy, now=clock()).scheduled, (T0.date(),)
        )
        place_hold(self.home, "inc-2", start=T0.date(), end=T0.date(), now=clock())
        clock.advance(days=2)
        apply_retention(self.home, policy=self.policy, now=clock())
        release_hold(self.home, "inc-2", now=clock())
        again = apply_retention(self.home, policy=self.policy, now=clock())
        self.assertEqual((again.scheduled, again.discarded), ((T0.date(),), ()))

    def test_invalid_holds_are_refused(self):
        with self.assertRaises(ValueError):
            place_hold(self.home, "../x", start=T0.date(), end=T0.date(), now=T0)
        with self.assertRaises(ValueError):
            place_hold(self.home, "inc", start=T0.date(), end=T0.date() - timedelta(days=1), now=T0)
        place_hold(self.home, "inc", start=T0.date(), end=T0.date(), now=T0)
        with self.assertRaises(ValueError):
            place_hold(self.home, "inc", start=T0.date(), end=T0.date(), now=T0)


class StorageCeilingTests(_Journal):
    policy = RetentionPolicy(days=30, max_bytes=64 * 1024, warn_lead=timedelta(hours=1))

    def test_pressure_warns_then_discards_oldest_but_never_today(self):
        self.write_at(T0)
        line = self.segment(T0.date()).stat().st_size
        per_day = int(self.policy.max_bytes * 0.85 / (4 * line)) + 1
        self.write_at(T0, count=per_day - 1)
        for offset in range(1, 4):
            self.write_at(T0 + timedelta(days=offset), count=per_day)
        sizes = [self.segment(T0.date() + timedelta(days=d)).stat().st_size for d in range(4)]
        self.assertGreater(sum(sizes), self.policy.max_bytes * self.policy.pressure_ratio)
        today = T0 + timedelta(days=3, hours=1)
        report = apply_retention(self.home, policy=self.policy, now=today)
        self.assertIn(T0.date(), report.scheduled)
        self.assertNotIn(today.date(), report.scheduled)
        for segment in report.segments:
            if segment.state == "scheduled":
                self.assertEqual(segment.cause, "storage_pressure")
        later = apply_retention(self.home, policy=self.policy, now=today + timedelta(hours=1))
        self.assertIn(T0.date(), later.discarded)
        self.assertTrue(self.segment(today.date()).exists())
        self.assertLessEqual(
            later.total_bytes, self.policy.max_bytes * self.policy.pressure_ratio + 4096
        )


FLOOD = (
    ("inbound.signature_denied", "token_invalid", "channel:telegram"),
    ("inbound.signature_denied", "signature_invalid", "channel:slack"),
    ("inbound.signature_denied", "signature_invalid", "channel:whatsapp"),
    ("inbound.signature_denied", "token_invalid", "channel:webhook"),
    ("protected_chat.ingress_denied", "session_cookie_invalid", "protected_chat"),
)


class LongFloodTests(_Journal):
    policy = RetentionPolicy(days=2, max_bytes=64 * 1024, warn_lead=timedelta(hours=1))

    def total_bytes(self) -> int:
        directory = self.home / "logs" / "security"
        return sum(
            path.stat().st_size
            for path in directory.iterdir()
            if path.name.startswith(("events-", "quarantine-"))
        )

    def emit_bound(self, moment):
        with security_context(self.context):
            return emit_security_event(
                "workspace.denied",
                result="denied",
                reason="outside_root",
                target_ref="workspace",
                clock=lambda: moment,
                policy=self.policy,
            ).status

    def test_full_journal_under_continuous_flood_still_warns_discards_and_recovers(self):
        start = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
        expiry = datetime(2026, 11, 4, 0, 0, tzinfo=UTC)
        moment = start
        bound = []
        while moment < expiry - timedelta(hours=1):
            for code, reason, target in FLOOD:
                for _ in range(3):
                    emit_security_event(
                        code,
                        result="denied",
                        reason=reason,
                        target_ref=target,
                        home=self.home,
                        clock=lambda moment=moment: moment,
                        policy=self.policy,
                    )
            bound.extend(self.emit_bound(moment) for _ in range(3))
            moment += timedelta(minutes=10)
        self.assertIn("storage_full", bound, "o cenário precisa encher o diário")
        # Resumos de supressão não invadem a folga reservada à retenção.
        self.assertLessEqual(self.total_bytes(), self.policy.max_bytes)

        warned = apply_retention(self.home, policy=self.policy, now=expiry - timedelta(hours=1))
        self.assertEqual(warned.warning_failed, ())
        self.assertIn(start.date(), warned.scheduled)
        done = apply_retention(self.home, policy=self.policy, now=expiry)
        self.assertIn(start.date(), done.discarded)
        self.assertEqual(self.emit_bound(expiry), "written")


class RetentionAccessTests(_Journal):
    def test_status_is_read_only(self):
        self.assertEqual(retention_status(self.home, now=T0).state, "unavailable")
        self.assertFalse((self.home / "logs").exists())
        self.write_at(T0)
        before = _snapshot(self.home)
        report = retention_status(self.home, policy=self.policy, now=T0 + timedelta(days=45))
        self.assertEqual(report.state, "ready")
        self.assertEqual(report.discarded, ())
        self.assertEqual(_snapshot(self.home), before)

    def test_linked_journal_directory_is_refused(self):
        self.write_at(T0)
        real = self.home / "logs" / "security"
        moved = self.home / "elsewhere"
        real.rename(moved)
        os.symlink(moved, real)
        report = apply_retention(self.home, policy=self.policy, now=T0 + timedelta(days=90))
        self.assertEqual(report.state, "error")
        self.assertTrue((moved / f"events-{T0.date():%Y%m%d}.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
