"""Catálogo versionado de eventos de segurança: contrato de campos, correlação e falhas."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from kairos_observability.security_journal import RetentionPolicy
from kairos_observability.service_events import read_service_events, record_service_event
from kairos_security import events as security_events
from kairos_security.events import (
    CATALOG,
    SecurityContext,
    config_revision,
    degradation_snapshot,
    emit_security_event,
    read_security_events,
    security_context,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TERMINAL_ARGS = frozenset({"command", "cwd"})


def clock(value: datetime = NOW):
    return lambda: value


def context(home: Path, **overrides) -> SecurityContext:
    values = {
        "home": home,
        "session_id": "sess-1",
        "project_id": "proj-a",
        "task_id": "task-1",
        "parent_task_id": None,
        "policy_revision": "pol-7",
        "config_revision": "cfg-3",
    }
    values.update(overrides)
    return SecurityContext(**values)


def segment_files(home: Path) -> list[Path]:
    directory = home / "logs" / "security"
    if not directory.exists():
        return []
    return sorted(directory.glob("events-*.jsonl"))


def journal_bytes(home: Path) -> bytes:
    return b"".join(path.read_bytes() for path in segment_files(home))


class SecurityEventContractTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_bound_event_carries_every_canonical_field(self):
        with security_context(context(self.home)):
            outcome = emit_security_event(
                "workspace.denied",
                result="denied",
                reason="outside_root",
                target_ref="workspace",
                clock=clock(),
            )
        self.assertEqual(outcome.status, "written")
        result = read_security_events(self.home)
        self.assertEqual(result["state"], "ready")
        (event,) = result["events"]
        self.assertEqual(event["event_id"], outcome.event_id)
        self.assertEqual(event["schema_version"], security_events.SCHEMA_VERSION)
        self.assertEqual(event["timestamp"], "2026-12-01T12:00:00.000000Z")
        spec = CATALOG["workspace.denied"]
        self.assertEqual((event["component"], event["action"]), (spec.component, spec.action))
        self.assertEqual(event["session_id"], "sess-1")
        self.assertEqual(event["project_id"], "proj-a")
        self.assertEqual(event["task_id"], "task-1")
        self.assertIsNone(event["parent_task_id"])
        self.assertEqual(event["policy_decision"], "deny")
        self.assertEqual(event["result"], "denied")
        self.assertEqual(event["reason"], "outside_root")
        self.assertEqual(event["target_ref"], "workspace")
        # Versão do schema e revisões aplicadas são grandezas distintas.
        self.assertEqual(event["policy_revision"], "pol-7")
        self.assertEqual(event["config_revision"], "cfg-3")
        self.assertNotEqual(str(event["schema_version"]), event["policy_revision"])

    def test_event_ids_are_unique_and_child_tasks_point_to_parent(self):
        parent = context(self.home)
        ids = set()
        with security_context(parent):
            for _ in range(20):
                ids.add(
                    emit_security_event(
                        "workspace.denied",
                        result="denied",
                        reason="outside_root",
                        target_ref="workspace",
                    ).event_id
                )
        child = parent.child("task-2")
        with security_context(child):
            emit_security_event(
                "workspace.denied",
                result="denied",
                reason="protected_location",
                target_ref="workspace",
            )
        events = read_security_events(self.home, limit=200)["events"]
        self.assertEqual(len(ids), 20)
        self.assertEqual(len({event["event_id"] for event in events}), 21)
        (child_event,) = [event for event in events if event["task_id"] == "task-2"]
        self.assertEqual(child_event["parent_task_id"], "task-1")
        self.assertEqual(child_event["session_id"], parent.session_id)
        self.assertEqual(child_event["project_id"], parent.project_id)

    def test_bound_event_without_correlation_is_explicit_and_not_written(self):
        before = degradation_snapshot()["unbound"]
        outcome = emit_security_event(
            "workspace.denied",
            result="denied",
            reason="outside_root",
            target_ref="workspace",
            home=self.home,
        )
        self.assertEqual(outcome.status, "unbound")
        self.assertFalse(outcome.ok)
        self.assertEqual(segment_files(self.home), [])
        self.assertEqual(degradation_snapshot()["unbound"], before + 1)

    def test_global_event_declares_null_correlation(self):
        spec = CATALOG["inbound.sender_denied"]
        self.assertEqual(spec.correlation, "global")
        outcome = emit_security_event(
            "inbound.sender_denied",
            result="denied",
            reason="sender_not_allowed",
            target_ref="channel:slack",
            home=self.home,
            clock=clock(),
        )
        self.assertEqual(outcome.status, "written")
        (event,) = read_security_events(self.home)["events"]
        for field in ("session_id", "project_id", "task_id", "parent_task_id"):
            self.assertIsNone(event[field])
        # O canal mede a configuração aplicada; não há política declarada.
        self.assertEqual(event["policy_revision"], "not_applicable")
        self.assertEqual(event["config_revision"], config_revision(self.home))

    def test_global_event_goes_to_the_named_journal_even_inside_a_task(self):
        with tempfile.TemporaryDirectory() as other:
            with security_context(context(Path(other))):
                outcome = emit_security_event(
                    "inbound.sender_denied",
                    result="denied",
                    reason="sender_not_allowed",
                    target_ref="channel:webhook",
                    home=self.home,
                )
            self.assertEqual(outcome.status, "written")
            self.assertEqual(read_security_events(Path(other))["state"], "unavailable")
        (event,) = read_security_events(self.home)["events"]
        self.assertIsNone(event["session_id"])

    def test_inapplicable_decision_is_declared_by_the_event_type(self):
        outcome = emit_security_event(
            "credential.changed",
            result="changed",
            reason="rotated",
            target_ref="credential:openrouter",
            home=self.home,
        )
        self.assertEqual(outcome.status, "written")
        (event,) = read_security_events(self.home)["events"]
        self.assertEqual(event["policy_decision"], "not_applicable")

    def test_invalid_inputs_are_rejected_without_writing(self):
        cases = [
            ("unknown.code", {"result": "denied", "reason": "outside_root", "target_ref": "x"}),
            (
                "workspace.denied",
                {"result": "allowed", "reason": "outside_root", "target_ref": "w"},
            ),
            ("workspace.denied", {"result": "denied", "reason": "free text", "target_ref": "w"}),
            (
                "workspace.denied",
                {"result": "denied", "reason": "not_in_catalog", "target_ref": "w"},
            ),
            (
                "workspace.denied",
                {"result": "denied", "reason": "outside_root", "target_ref": "/etc"},
            ),
        ]
        before = degradation_snapshot()["rejected"]
        with security_context(context(self.home)):
            for code, fields in cases:
                with self.subTest(code=code, fields=fields):
                    outcome = emit_security_event(code, **fields)
                    self.assertEqual(outcome.status, "rejected")
                    self.assertIsNone(outcome.event_id)
        self.assertEqual(segment_files(self.home), [])
        self.assertEqual(degradation_snapshot()["rejected"], before + len(cases))

    def test_bound_context_requires_explicit_revisions(self):
        with self.assertRaises(TypeError):
            SecurityContext(home=self.home, session_id="s", project_id="p", task_id="t")
        with self.assertRaises(ValueError):
            context(self.home, policy_revision=None)
        # "unknown" é declaração explícita, aceita e preservada.
        with security_context(context(self.home, policy_revision="unknown")):
            emit_security_event(
                "workspace.denied", result="denied", reason="outside_root", target_ref="workspace"
            )
        self.assertEqual(read_security_events(self.home)["events"][0]["policy_revision"], "unknown")

    def test_tool_events_keep_call_id_and_a_bounded_reference_only(self):
        secret_argument = "ghp_" + "A1b2C3d4E5f6G7h8I9j0" * 2
        with security_context(context(self.home)):
            missing = emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_name="terminal",
                tool_arguments={"command": secret_argument},
                tool_argument_names=TERMINAL_ARGS,
            )
            written = emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id="call_01",
                tool_name="terminal",
                tool_arguments={"command": secret_argument, "cwd": "/srv/private"},
                tool_argument_names=TERMINAL_ARGS,
            )
        # Sem id da chamada o evento é gravado com o campo explicitamente nulo.
        self.assertEqual(missing.status, "written")
        self.assertEqual(written.status, "written")
        raw = journal_bytes(self.home)
        self.assertNotIn(secret_argument.encode(), raw)
        self.assertNotIn(b"/srv/private", raw)
        by_id = {item["event_id"]: item for item in read_security_events(self.home)["events"]}
        self.assertIsNone(by_id[missing.event_id]["tool_call_id"])
        event = by_id[written.event_id]
        self.assertEqual(event["tool_call_id"], "call_01")
        reference = event["tool_ref"]
        self.assertEqual(reference["tool"], "terminal")
        self.assertEqual(reference["arg_keys"], ["command", "cwd"])
        self.assertLessEqual(len(reference["args_digest"]), 64)
        # Mesmos argumentos → mesma referência; argumentos diferentes → outra.
        with security_context(context(self.home)):
            emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id="call_02",
                tool_argument_names=TERMINAL_ARGS,
                tool_name="terminal",
                tool_arguments={"cwd": "/srv/private", "command": secret_argument},
            )
            emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id="call_03",
                tool_name="terminal",
                tool_arguments={"command": "ls"},
            )
        digests = {
            item["tool_call_id"]: item["tool_ref"]["args_digest"]
            for item in read_security_events(self.home)["events"]
            if item["tool_call_id"]
        }
        self.assertEqual(digests["call_01"], digests["call_02"])
        self.assertNotEqual(digests["call_01"], digests["call_03"])

    def test_write_failure_is_an_explicit_degradation_result(self):
        (self.home / "logs").write_text("not a directory")
        before = degradation_snapshot()["failed"]
        with security_context(context(self.home)):
            outcome = emit_security_event(
                "workspace.denied", result="denied", reason="outside_root", target_ref="workspace"
            )
        self.assertEqual(outcome.status, "failed")
        self.assertFalse(outcome.ok)
        snapshot = degradation_snapshot()
        self.assertEqual(snapshot["failed"], before + 1)
        self.assertEqual(snapshot["last_failure"], "failed")

    def test_storage_ceiling_refuses_explicitly(self):
        policy = RetentionPolicy(max_bytes=64 * 1024)
        with security_context(context(self.home)):
            statuses = [
                emit_security_event(
                    "workspace.denied",
                    result="denied",
                    reason="outside_root",
                    target_ref="workspace",
                    policy=policy,
                ).status
                for _ in range(400)
            ]
        self.assertIn("storage_full", statuses)
        self.assertNotIn("failed", statuses)
        self.assertLessEqual(len(journal_bytes(self.home)), policy.max_bytes)

    def test_unauthenticated_global_denials_are_rate_limited_visibly(self):
        limit = security_events.GLOBAL_DENIALS_PER_MINUTE
        statuses = [
            emit_security_event(
                "inbound.signature_denied",
                result="denied",
                reason="token_invalid",
                target_ref="channel:flood_probe",
                home=self.home,
            ).status
            for _ in range(limit + 5)
        ]
        self.assertEqual(statuses.count("written"), limit)
        self.assertEqual(statuses.count("suppressed"), 5)
        # Negação vinculada não disputa a cota de tráfego não autenticado.
        with security_context(context(self.home)):
            outcome = emit_security_event(
                "workspace.denied", result="denied", reason="outside_root", target_ref="workspace"
            )
        self.assertEqual(outcome.status, "written")

    def test_journal_is_private(self):
        with security_context(context(self.home)):
            emit_security_event(
                "workspace.denied", result="denied", reason="outside_root", target_ref="workspace"
            )
        directory = self.home / "logs" / "security"
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        for path in segment_files(self.home):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class SecurityEventReaderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_one(self, when=NOW):
        with security_context(context(self.home)):
            return emit_security_event(
                "workspace.denied",
                result="denied",
                reason="outside_root",
                target_ref="workspace",
                clock=clock(when),
            )

    def _tamper(self, transform):
        (path,) = segment_files(self.home)
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(transform(lines))

    def test_absence_is_distinct_from_empty_and_error(self):
        self.assertEqual(read_security_events(self.home)["state"], "unavailable")
        self.assertFalse((self.home / "logs").exists(), "leitura não cria estado")
        self._write_one()
        self.assertEqual(read_security_events(self.home, project_id="outro")["events"], [])
        self.assertEqual(read_security_events(self.home, project_id="outro")["state"], "ready")

    def test_corruption_unknown_version_and_duplicate_ids_are_errors(self):
        self._write_one()

        def corrupt(lines):
            return lines[0][:-5] + b"\n"

        def future(lines):
            record = json.loads(lines[0])
            record["schema_version"] = security_events.SCHEMA_VERSION + 1
            return (json.dumps(record) + "\n").encode()

        def duplicate(lines):
            return lines[0] + lines[0]

        def fabricated(lines):
            record = json.loads(lines[0])
            del record["event_id"]
            return (json.dumps(record) + "\n").encode()

        original = segment_files(self.home)[0].read_bytes()
        for transform in (corrupt, future, duplicate, fabricated):
            with self.subTest(transform=transform.__name__):
                segment_files(self.home)[0].write_bytes(original)
                self._tamper(transform)
                result = read_security_events(self.home)
                self.assertEqual(result["state"], "error")
                self.assertEqual(result["events"], [])

    def test_filters_by_project_and_period_newest_first(self):
        self._write_one(NOW - timedelta(hours=2))
        self._write_one(NOW)
        result = read_security_events(
            self.home, project_id="proj-a", since=NOW - timedelta(hours=1)
        )
        self.assertEqual(
            [event["timestamp"] for event in result["events"]], ["2026-12-01T12:00:00.000000Z"]
        )
        both = read_security_events(self.home, project_id="proj-a")["events"]
        self.assertGreater(both[0]["timestamp"], both[1]["timestamp"])

    def test_events_span_days_into_separate_segments(self):
        self._write_one(NOW - timedelta(days=1))
        self._write_one(NOW)
        self.assertEqual(len(segment_files(self.home)), 2)
        self.assertEqual(len(read_security_events(self.home)["events"]), 2)

    def test_legacy_operational_journal_is_untouched(self):
        self.assertTrue(record_service_event(self.home, "chat.completed", api_calls=1))
        legacy_path = self.home / "logs" / "service-events.jsonl"
        legacy = legacy_path.read_bytes()
        self._write_one()
        self.assertEqual(legacy_path.read_bytes(), legacy)
        result = read_service_events(self.home)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(
            set(result["events"][0]) - {"meta"},
            {"timestamp", "code", "service", "level", "message", "counters"},
        )
        self.assertEqual(result["events"][0]["meta"], {})


SECRET_SENTINEL = "sk-proj-" + "Q7w" * 14
REASONING_SENTINEL = "Pensando: vou ler o arquivo de chaves antes de responder"
PATH_SENTINEL = "/home/operadora/.ssh/id_ed25519"
SENTINELS = (SECRET_SENTINEL, REASONING_SENTINEL, PATH_SENTINEL)


class SanitizationTests(unittest.TestCase):
    """Segredo, raciocínio e caminho absoluto nunca chegam ao diário."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def assert_absent(self):
        raw = journal_bytes(self.home).decode()
        served = json.dumps(read_security_events(self.home, limit=5000))
        for sentinel in SENTINELS:
            self.assertNotIn(sentinel, raw)
            self.assertNotIn(sentinel, served)

    def test_every_text_input_refuses_sentinels(self):
        base = {"result": "denied", "reason": "outside_root", "target_ref": "workspace"}
        with security_context(context(self.home)):
            for sentinel in SENTINELS:
                for field in ("reason", "target_ref"):
                    with self.subTest(field=field, sentinel=sentinel[:12]):
                        outcome = emit_security_event(
                            "workspace.denied", **{**base, field: sentinel}
                        )
                        self.assertEqual(outcome.status, "rejected")
                        self.assertNotIn(sentinel, outcome.detail or "")
                with self.subTest(field="revision", sentinel=sentinel[:12]):
                    outcome = emit_security_event(
                        "workspace.denied", **base, revisions={"policy": sentinel}
                    )
                    self.assertEqual(outcome.status, "rejected")
                with self.subTest(field="tool_call_id", sentinel=sentinel[:12]):
                    outcome = emit_security_event(
                        "tool.denied",
                        result="denied",
                        reason="workspace_isolation_unproven",
                        target_ref="tool:x",
                        tool_call_id=sentinel,
                        tool_name="x",
                        tool_arguments={},
                    )
                    self.assertEqual(outcome.status, "rejected")
        self.assert_absent()

    def test_correlation_identifiers_refuse_sentinels(self):
        for field in ("session_id", "project_id", "task_id", "parent_task_id"):
            for sentinel in SENTINELS:
                with (
                    self.subTest(field=field, sentinel=sentinel[:12]),
                    self.assertRaises(ValueError),
                ):
                    context(self.home, **{field: sentinel})

    def test_display_labels_become_stable_project_ids(self):
        from kairos_security.events import project_ref

        self.assertEqual(project_ref("proj-a"), "proj-a")
        derived = project_ref(REASONING_SENTINEL)
        self.assertEqual(derived, project_ref(REASONING_SENTINEL))
        self.assertNotEqual(derived, project_ref("Outro projeto"))
        with security_context(context(self.home, project_id=derived)):
            emit_security_event(
                "workspace.denied", result="denied", reason="outside_root", target_ref="workspace"
            )
        self.assertEqual(len(read_security_events(self.home, project_id=derived)["events"]), 1)
        self.assert_absent()

    def test_tool_arguments_are_reduced_to_keys_and_digest(self):
        arguments = {
            "command": f"cat {PATH_SENTINEL}",
            "note": REASONING_SENTINEL,
            "nested": {"token": SECRET_SENTINEL, "list": [PATH_SENTINEL]},
            SECRET_SENTINEL: "chave com forma de segredo",
            PATH_SENTINEL: 1,
        }
        with security_context(context(self.home)):
            outcome = emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id="call_s",
                tool_name="terminal",
                tool_arguments=arguments,
                tool_argument_names=frozenset({"command", "nested", "note"}),
            )
        self.assertEqual(outcome.status, "written")
        (event,) = read_security_events(self.home)["events"]
        self.assertEqual(event["tool_ref"]["arg_keys"], ["command", "nested", "note"])
        self.assertEqual(event["tool_ref"]["arg_count"], len(arguments))
        self.assert_absent()

    def test_reader_refuses_a_tampered_record_instead_of_serving_it(self):
        with security_context(context(self.home)):
            emit_security_event(
                "workspace.denied", result="denied", reason="outside_root", target_ref="workspace"
            )
        (path,) = segment_files(self.home)
        record = json.loads(path.read_bytes())
        for field, value in (
            ("target_ref", f"workspace:{SECRET_SENTINEL}"),
            ("project_id", PATH_SENTINEL),
            ("reason", REASONING_SENTINEL),
        ):
            with self.subTest(field=field):
                path.write_text(json.dumps({**record, field: value}) + "\n")
                result = read_security_events(self.home)
                self.assertEqual(result["state"], "error")
                self.assertNotIn(value, json.dumps(result))


FLOOD_KEYS = (
    ("inbound.signature_denied", "token_invalid", "channel:telegram"),
    ("inbound.signature_denied", "signature_invalid", "channel:slack"),
    ("inbound.signature_denied", "signature_invalid", "channel:whatsapp"),
    ("inbound.signature_denied", "token_invalid", "channel:webhook"),
    ("protected_chat.ingress_denied", "session_cookie_invalid", "protected_chat"),
)


def pool_bytes(home: Path, *, anonymous: bool) -> int:
    pattern = "events-*.anon.jsonl" if anonymous else "events-????????.jsonl"
    return sum(path.stat().st_size for path in (home / "logs" / "security").glob(pattern))


class ReviewHardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def bound(self, policy=None, **kwargs):
        with security_context(context(self.home)):
            return emit_security_event(
                "workspace.denied",
                result="denied",
                reason="outside_root",
                target_ref="workspace",
                policy=policy,
                **kwargs,
            )

    def test_anonymous_flood_cannot_blind_bound_events(self):
        policy = RetentionPolicy(max_bytes=256 * 1024)
        statuses: dict[str, int] = {}
        start = NOW
        for minute in range(30):
            for code, reason, target in FLOOD_KEYS:
                for attempt in range(70):
                    moment = start + timedelta(minutes=minute, seconds=attempt * 0.5)
                    outcome = emit_security_event(
                        code,
                        result="denied",
                        reason=reason,
                        target_ref=target,
                        home=self.home,
                        clock=lambda moment=moment: moment,
                        policy=policy,
                    )
                    statuses[outcome.status] = statuses.get(outcome.status, 0) + 1
        self.assertGreater(statuses.get("suppressed", 0), 0)
        self.assertNotIn("storage_full", statuses)
        self.assertNotIn("failed", statuses)
        anonymous = pool_bytes(self.home, anonymous=True)
        self.assertLessEqual(anonymous, policy.max_bytes * security_events.ANONYMOUS_SHARE)
        later = start + timedelta(minutes=31)
        self.assertEqual(self.bound(policy, clock=lambda: later).status, "written")
        security_events.flush_suppressed(self.home, clock=lambda: later, policy=policy)
        summaries = read_security_events(
            self.home, limit=5000, codes=frozenset({"security_journal.suppressed"})
        )["events"]
        self.assertTrue(summaries)
        self.assertEqual(sum(item["count"] for item in summaries), statuses["suppressed"])
        self.assertLessEqual(len(summaries), 31 * len(FLOOD_KEYS))

    def test_global_operational_events_also_hit_an_explicit_ceiling(self):
        policy = RetentionPolicy(max_bytes=64 * 1024)
        statuses = {
            emit_security_event(
                "credential.changed",
                result="changed",
                reason="rotated",
                target_ref="credential:x",
                home=self.home,
                policy=policy,
            ).status
            for _ in range(300)
        }
        self.assertIn("storage_full", statuses)
        self.assertLessEqual(len(journal_bytes(self.home)), policy.max_bytes)

    def test_invalid_retention_config_falls_back_and_is_recorded_once(self):
        (self.home / "config.yaml").write_text("security_events:\n  retention_days: nope\n")
        self.assertEqual(self.bound().status, "written")
        self.assertEqual(self.bound().status, "written")
        codes = [item["code"] for item in read_security_events(self.home)["events"]]
        self.assertEqual(codes.count("workspace.denied"), 2)
        self.assertEqual(codes.count("retention.config_invalid"), 1)

    def test_torn_tail_is_quarantined_before_the_next_append(self):
        self.assertEqual(self.bound(clock=clock()).status, "written")
        (path,) = segment_files(self.home)
        partial = b'{"schema_version":1,"event_id":"par'
        with path.open("ab") as stream:
            stream.write(partial)
        self.assertEqual(self.bound(clock=clock()).status, "written")
        strict = read_security_events(self.home)
        self.assertEqual((strict["state"], len(strict["events"])), ("ready", 2))
        quarantine = self.home / "logs" / "security" / "quarantine-20261201.partial"
        self.assertEqual(quarantine.read_bytes(), partial + b"\n")

    def test_tolerant_read_isolates_a_corrupt_line_with_a_limitation(self):
        for _ in range(3):
            self.bound(clock=clock())
        (path,) = segment_files(self.home)
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(lines[0] + b"{corrompido}\n" + lines[2])
        self.assertEqual(read_security_events(self.home)["state"], "error")
        tolerant = read_security_events(self.home, tolerate_corruption=True)
        self.assertEqual(tolerant["state"], "ready")
        self.assertEqual(tolerant["skipped_lines"], 1)
        self.assertEqual(len(tolerant["events"]), 2)
        self.assertTrue(tolerant["limitations"])

    def test_unexpected_storage_error_is_a_counted_failure(self):
        before = degradation_snapshot()["failed"]
        with mock.patch(
            "kairos_observability.security_journal.append_line",
            side_effect=RuntimeError("inesperado"),
        ):
            outcome = self.bound()
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(degradation_snapshot()["failed"], before + 1)

    def test_unknown_argument_names_are_only_counted(self):
        with security_context(context(self.home)):
            outcome = emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id="call_x",
                tool_name="terminal",
                tool_arguments={"command": "ls", "favorite_color": "azul", "x1": 1},
                tool_argument_names=frozenset({"command", "cwd"}),
            )
        self.assertEqual(outcome.status, "written")
        (event,) = read_security_events(self.home)["events"]
        self.assertEqual(event["tool_ref"]["arg_keys"], ["command"])
        self.assertEqual(event["tool_ref"]["arg_count"], 3)

    def test_credential_prefix_anywhere_in_an_identifier_is_refused(self):
        for value in ("id.sk-" + "Zq9" * 10, "call_ghp_" + "a" * 20, "x-AKIA" + "B" * 16):
            with self.subTest(value=value[:10]), self.assertRaises(ValueError):
                context(self.home, session_id=value)
        with security_context(context(self.home)):
            outcome = emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id="call.sk-" + "Zq9" * 10,
                tool_name="terminal",
                tool_arguments={},
            )
        self.assertEqual(outcome.status, "rejected")

    def test_realistic_token_shaped_identifiers_are_accepted(self):
        call_id = "call_" + "aZ3_kQ9-mB7xR2pL5vN8tC4yH6wJ1sD0"
        session = "protected_" + "Xk9_aB3-cD5eF7gH1iJ2kL4mN6oP8qR0s"
        ctx = SecurityContext(
            home=self.home,
            session_id=session,
            project_id="proj-a",
            task_id="turn_" + "Qw8_Er7-Ty6Ui5Op4As3Df2Gh1Jk0Lz9X",
            policy_revision="pol",
            config_revision="cfg",
        )
        with security_context(ctx):
            outcome = emit_security_event(
                "tool.denied",
                result="denied",
                reason="workspace_isolation_unproven",
                target_ref="tool:terminal",
                tool_call_id=call_id,
                tool_name="terminal",
                tool_arguments={},
            )
        self.assertEqual(outcome.status, "written")
        (event,) = read_security_events(self.home)["events"]
        self.assertEqual((event["tool_call_id"], event["session_id"]), (call_id, session))


class ConfigRevisionTests(unittest.TestCase):
    def test_revision_tracks_the_applied_configuration(self):
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            self.assertEqual(config_revision(home), "absent")
            (home / "config.yaml").write_text("a: 1\n")
            first = config_revision(home)
            (home / "config.yaml").write_text("a: 2\n")
            second = config_revision(home)
            self.assertNotEqual(first, second)
            self.assertNotIn("a: 2", second)
            os.chmod(home / "config.yaml", 0o000)
            try:
                if os.geteuid() != 0:
                    self.assertEqual(config_revision(home), "unknown")
            finally:
                os.chmod(home / "config.yaml", 0o600)


if __name__ == "__main__":
    unittest.main()


class SessionDenialQuotaTests(unittest.TestCase):
    def test_project_denials_share_the_per_minute_quota_per_session(self):
        from kairos_security.events import GLOBAL_DENIALS_PER_MINUTE, flush_suppressed

        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            flood = context(home, session_id="sess-flood", task_id=None)
            other = context(home, session_id="sess-other", task_id=None)
            outcomes = [
                emit_security_event(
                    "runtime.project_denied",
                    result="denied",
                    reason="grant_unavailable",
                    target_ref="runtime:turn_submit",
                    context=flood,
                    clock=clock(),
                ).status
                for _ in range(150)
            ]
            self.assertEqual(outcomes.count("suppressed"), 150 - GLOBAL_DENIALS_PER_MINUTE)
            separate = emit_security_event(
                "runtime.project_denied",
                result="denied",
                reason="grant_unavailable",
                target_ref="runtime:turn_submit",
                context=other,
                clock=clock(),
            )
            self.assertTrue(separate.ok)
            flush_suppressed(home, clock=clock(NOW + timedelta(minutes=2)))
            events = read_security_events(home, limit=500)["events"]
            denied = [event for event in events if event["code"] == "runtime.project_denied"]
            self.assertEqual(len(denied), GLOBAL_DENIALS_PER_MINUTE + 1)
            (summary,) = [
                event for event in events if event["code"] == "security_journal.suppressed"
            ]
            self.assertEqual(
                (summary["target_ref"], summary["count"]),
                ("code:runtime.project_denied", 150 - GLOBAL_DENIALS_PER_MINUTE),
            )
