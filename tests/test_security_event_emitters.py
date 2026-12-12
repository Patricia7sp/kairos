"""Pontos reais de negação emitem eventos de segurança correlacionados e sem segredo."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from kairos_gateway.adapters.config import save_config
from kairos_gateway.slack_inbound import SlackInbound, SlackSignatureError
from kairos_gateway.webhook_inbound import WebhookInbound, WebhookUnauthorizedError
from kairos_integration.protected_chat import ProtectedBinding, ProtectedChatFlow
from kairos_providers import ProviderModelRef
from kairos_security.events import (
    SecurityContext,
    degradation_snapshot,
    read_security_events,
    security_context,
)
from kairos_state.connection import initialize_schema
from kairos_state.repositories import SessionRepository
from kairos_state.repositories.chat_approvals import ChatApprovalDenied, ChatApprovalLedger
from kairos_tools import workspace as fs
from kairos_tools.protected_chat_create import ProtectedChatCreate
from kairos_tools.registry import ToolRegistry

SECRET = "sk-" + "Zq9" * 16
ORIGIN = "https://example.test"
SESSION = "protected_" + "a" * 32
OTHER = "protected_" + "b" * 32
INGEST_TOKEN = "tok-fixture"  # noqa: S105 - fixture sintética de teste
WRONG_TOKEN = "errado"  # noqa: S105 - fixture sintética de teste


def _context(home: Path, **overrides) -> SecurityContext:
    values = {
        "home": home,
        "session_id": "sess-9",
        "project_id": "proj-z",
        "task_id": "turn-1",
        "policy_revision": "pol-1",
        "config_revision": "cfg-1",
    }
    values.update(overrides)
    return SecurityContext(**values)


def _journal_text(home: Path) -> str:
    directory = home / "logs" / "security"
    return "".join(path.read_text() for path in sorted(directory.glob("events-*.jsonl")))


class _Home(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.root = self.base / "workspace"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def events(self, **filters):
        result = read_security_events(self.home, **filters)
        self.assertEqual(result["state"], "ready", result)
        return result["events"]


class WorkspaceDenialTests(_Home):
    def test_escape_and_link_denials_are_recorded_without_paths(self):
        outside = self.base / "segredo.txt"
        outside.write_text(SECRET)
        (self.root / "atalho").symlink_to(outside)
        with security_context(_context(self.home)), fs.workspace_scope(self.root):
            with self.assertRaises(fs.WorkspaceDenied):
                fs.read_text("../segredo.txt")
            with self.assertRaises(fs.WorkspaceDenied):
                fs.read_text(str(outside))
            with self.assertRaises(fs.WorkspaceDenied):
                fs.read_text("atalho")
        events = self.events()
        self.assertEqual(
            sorted(event["reason"] for event in events),
            ["link_or_special_file", "outside_root", "outside_root"],
        )
        for event in events:
            self.assertEqual(event["code"], "workspace.denied")
            self.assertEqual((event["session_id"], event["task_id"]), ("sess-9", "turn-1"))
        text = _journal_text(self.home)
        for forbidden in (SECRET, str(self.base), "segredo", "atalho"):
            self.assertNotIn(forbidden, text)

    def test_denial_without_context_still_denies_and_is_visible(self):
        before = degradation_snapshot()["unbound"]
        with fs.workspace_scope(self.root), self.assertRaises(fs.WorkspaceDenied):
            fs.read_text("../fora.txt")
        self.assertEqual(degradation_snapshot()["unbound"], before + 1)
        self.assertEqual(read_security_events(self.home)["state"], "unavailable")


class ToolDenialTests(_Home):
    def test_refused_tool_records_call_id_and_never_raw_arguments(self):
        calls = []
        tools = ToolRegistry()
        schema = {
            "type": "function",
            "function": {
                "name": "terminal_custom",
                "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
            },
        }
        tools.register("terminal_custom", lambda **kwargs: calls.append(kwargs), schema)
        with (
            mock.patch.dict(os.environ, {"KAIROS_ALLOW_TOOLS_IN_TESTS": "1"}),
            security_context(_context(self.home)),
            fs.workspace_scope(self.root),
        ):
            result = tools.dispatch(
                "terminal_custom",
                {"command": f"cat /etc/shadow {SECRET}"},
                tool_call_id="call_77",
            )
        self.assertEqual(result["status"], "denied")
        self.assertEqual(calls, [])
        (event,) = self.events()
        self.assertEqual(event["code"], "tool.denied")
        self.assertEqual(event["tool_call_id"], "call_77")
        self.assertEqual(event["target_ref"], "tool:terminal_custom")
        self.assertEqual(event["tool_ref"]["arg_keys"], ["command"])
        self.assertEqual(event["project_id"], "proj-z")
        text = _journal_text(self.home)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("/etc/shadow", text)

    def test_enumeration_over_links_is_one_aggregated_event_and_not_a_burst(self):
        from kairos_security.investigation import investigate
        from kairos_tools.file_search import search_files_tool

        target = self.root / "alvo.txt"
        target.write_text("conteúdo")
        for index in range(300):
            (self.root / f"link{index:03d}").symlink_to(target)
        tools = ToolRegistry()
        tools.register("search_files", search_files_tool, {"name": "search_files"})
        with (
            mock.patch.dict(os.environ, {"KAIROS_ALLOW_TOOLS_IN_TESTS": "1"}),
            security_context(_context(self.home)),
            fs.workspace_scope(self.root),
        ):
            result = tools.dispatch(
                "search_files", {"pattern": "*", "target": "files"}, tool_call_id="call_s"
            )
        self.assertNotIn("error", result)
        events = self.events(limit=1000)
        self.assertEqual(len(events), 1)
        (event,) = events
        self.assertEqual((event["reason"], event["count"]), ("link_or_special_file", 300))
        self.assertEqual(event["task_id"], "turn-1")
        rules = {item.rule for item in investigate(self.home).hypotheses}
        self.assertNotIn("denial_burst", rules)

    def test_allowed_dispatch_records_nothing(self):
        tools = ToolRegistry()
        tools.register("read_file", lambda **kwargs: "ok", {"name": "read_file"})
        with (
            mock.patch.dict(os.environ, {"KAIROS_ALLOW_TOOLS_IN_TESTS": "1"}),
            security_context(_context(self.home)),
            fs.workspace_scope(self.root),
        ):
            self.assertEqual(tools.dispatch("read_file", {}, tool_call_id="call_1"), "ok")
        self.assertEqual(read_security_events(self.home)["state"], "unavailable")


class ProtectedChatDenialTests(_Home):
    def setUp(self):
        super().setUp()
        from kairos_web import server
        from kairos_web.protected_chat import ProtectedChatWeb

        self.server = server
        database = self.base / "state.db"
        self._db = closing(sqlite3.connect(database, check_same_thread=False))
        db = self._db.__enter__()
        initialize_schema(db)
        SessionRepository(db).ensure(SESSION, "web")
        db.commit()
        ledger = ChatApprovalLedger(database)
        ledger.initialize()
        writer = ProtectedChatCreate(ledger, b"internal testing key" * 2)
        private = self.base / "private"
        private.mkdir(mode=0o700)
        target = writer.register(SESSION, private, "notes.txt", expires_at=time.time() + 300)
        self.writer, self.target = writer, target
        self.flow = ProtectedChatFlow(
            writer,
            {
                SESSION: ProtectedBinding(
                    "Projeto", "Workspace", target, ProviderModelRef("openrouter", "test/model")
                )
            },
            security_home=self.home,
        )
        patcher = mock.patch.object(
            server.app.state, "protected_chat", ProtectedChatWeb(ORIGIN, self.flow), create=True
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(server.app, base_url=ORIGIN)
        self.addCleanup(self.client.close)

    def tearDown(self):
        self._db.__exit__(None, None, None)
        super().tearDown()

    def _post(self, session, *, cookie=True, origin=ORIGIN):
        if cookie:
            self.client.cookies.set(self.server.SESSION_COOKIE, self.server.SESSION_TOKEN)
        else:
            self.client.cookies.clear()
        return self.client.post(
            f"/api/chat/sessions/{session}/tool-approvals/{'c' * 32}",
            json={"decision": "allow"},
            headers={"Origin": origin},
        )

    def test_ingress_denials_are_global_and_carry_no_credential(self):
        self.assertEqual(self._post(SESSION, cookie=False).status_code, 401)
        self.assertEqual(self._post(SESSION, origin="https://evil.test").status_code, 403)
        self.assertEqual(self._post(OTHER).status_code, 404)
        events = self.events()
        self.assertEqual(
            sorted(event["reason"] for event in events),
            ["origin_mismatch", "session_cookie_invalid", "unknown_session"],
        )
        for event in events:
            self.assertEqual(event["code"], "protected_chat.ingress_denied")
            self.assertIsNone(event["session_id"])
        text = _journal_text(self.home)
        self.assertNotIn(self.server.SESSION_TOKEN, text)
        self.assertNotIn("evil.test", text)

    def test_token_channel_on_protected_route_is_a_transport_mismatch(self):
        self.client.cookies.set(self.server.SESSION_COOKIE, self.server.SESSION_TOKEN)
        response = self.client.post(
            f"/api/chat/sessions/{SESSION}/tool-approvals/{'c' * 32}",
            json={"decision": "allow"},
            headers={"Origin": ORIGIN, self.server.TOKEN_HEADER: self.server.SESSION_TOKEN},
        )
        self.assertEqual(response.status_code, 403)
        (event,) = self.events()
        self.assertEqual(event["reason"], "transport_mismatch")
        self.assertNotIn(self.server.SESSION_TOKEN, _journal_text(self.home))

    def test_catalog_generation_mismatch_is_bound_to_session(self):
        from kairos_integration.protected_channel import CatalogDestination

        # Sessão de catálogo própria: o cadastro exige sessão ainda inexistente.
        catalog_session = "protected_" + "d" * 32
        self.writer.ledger.register_catalog(
            catalog_session, b"r" * 32, "notes.txt", "Projeto", "Catálogo"
        )
        stale = ProtectedBinding(
            "Projeto",
            "Workspace",
            CatalogDestination("notes.txt", "0" * 32),
            ProviderModelRef("openrouter", "test/model"),
        )
        with self.assertRaises(ChatApprovalDenied):
            asyncio.run(self.flow.verify_text_binding(catalog_session, stale))
        (event,) = self.events()
        self.assertEqual(
            (event["code"], event["reason"], event["session_id"]),
            ("protected_chat.grant_denied", "catalog_scope_mismatch", catalog_session),
        )

    def test_refused_grant_is_bound_to_session_and_project(self):
        self.assertEqual(self._post(SESSION).status_code, 404)
        (event,) = self.events()
        self.assertEqual(event["code"], "protected_chat.grant_denied")
        self.assertEqual(event["reason"], "approval_refused")
        self.assertEqual((event["session_id"], event["project_id"]), (SESSION, "Projeto"))

    def test_switching_session_on_a_connection_is_recorded(self):
        connection = self.flow.connection()
        connection.bind(SESSION)
        with self.assertRaises(ChatApprovalDenied):
            connection.bind(OTHER)
        asyncio.run(connection.close())
        (event,) = self.events()
        self.assertEqual(event["reason"], "session_switch")


class InboundDenialTests(_Home):
    SIGNING = "slack-signing-secret-fixture"

    def _slack(self):
        save_config(
            self.home,
            {
                "slack": {
                    "enabled": True,
                    "channel_default": "",
                    "inbound": {"enabled": True, "allowed_user_ids": ["U1"], "experiences": False},
                }
            },
        )
        return SlackInbound(self.home, object(), signing_secret=self.SIGNING, adapter=None)

    def _signed(self, raw: bytes):
        ts = str(int(time.time()))
        digest = hmac.new(self.SIGNING.encode(), f"v0:{ts}:".encode() + raw, hashlib.sha256)
        return {"timestamp_header": ts, "signature_header": "v0=" + digest.hexdigest()}

    def test_slack_signature_and_sender_refusals_are_recorded(self):
        inbound = self._slack()
        raw = json.dumps(
            {
                "type": "event_callback",
                "event_id": "Ev1",
                "event": {"type": "message", "user": "U-INTRUSO", "channel": "C1", "text": "oi"},
            }
        ).encode()
        with self.assertRaises(SlackSignatureError):
            inbound.accept(raw, timestamp_header=str(int(time.time())), signature_header="v0=00")
        self.assertIsNone(inbound.accept(raw, **self._signed(raw)))
        events = self.events()
        self.assertEqual(
            sorted((event["code"], event["reason"]) for event in events),
            [
                ("inbound.sender_denied", "sender_not_allowed"),
                ("inbound.signature_denied", "signature_invalid"),
            ],
        )
        for event in events:
            self.assertEqual(event["target_ref"], "channel:slack")
        self.assertNotIn("U-INTRUSO", _journal_text(self.home))

    def test_webhook_token_and_source_refusals_are_recorded(self):
        save_config(
            self.home,
            {
                "webhook": {
                    "enabled": True,
                    "endpoints": [{"name": "padrao", "url": "https://servico.test/resp"}],
                    "inbound": {"enabled": True, "allowed_sources": ["s1"], "experiences": False},
                }
            },
        )
        inbound = WebhookInbound(self.home, object(), ingest_token=INGEST_TOKEN, adapter=None)
        body = json.dumps({"text": "oi", "source": "fonte-estranha", "id": "e1"}).encode()
        with self.assertRaises(WebhookUnauthorizedError):
            inbound.accept(body, token_header=WRONG_TOKEN, source_header=None)
        self.assertEqual(inbound.accept(body, token_header=INGEST_TOKEN, source_header=None), 0)
        reasons = sorted(event["reason"] for event in self.events())
        self.assertEqual(reasons, ["sender_not_allowed", "token_invalid"])
        text = _journal_text(self.home)
        self.assertNotIn("fonte-estranha", text)
        self.assertNotIn(WRONG_TOKEN, text)


class TelegramWhatsAppDenialTests(_Home):
    def _telegram(self):
        import httpx
        from test_telegram_inbound import AUTH_USER, FAKE_ACCOUNT, make_handler

        from kairos_gateway.inbound import TelegramChannel, TelegramInbound

        save_config(
            self.home,
            {
                "telegram": {
                    "enabled": True,
                    "chat_id_default": "",
                    "inbound": {
                        "enabled": True,
                        "allowed_user_ids": [AUTH_USER],
                        "poll_interval_seconds": 1.0,
                        "experiences": False,
                        "mode": "poll",
                    },
                }
            },
        )
        channel = TelegramChannel(
            FAKE_ACCOUNT,
            client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler())),
        )
        return TelegramInbound(self.home, object(), token=FAKE_ACCOUNT, channel=channel)

    def test_telegram_message_and_button_from_stranger_are_recorded(self):
        from test_telegram_inbound import CHAT, STRANGER

        from kairos_gateway.inbound import TelegramUpdate

        inbound = self._telegram()
        message = TelegramUpdate(
            update_id=1, message_id=1, chat_id=CHAT, user_id=STRANGER, text="oi"
        )
        button = TelegramUpdate(
            update_id=2,
            callback_data="ka:ap1:allow",
            callback_query_id="cq1",
            callback_chat_id=CHAT,
            user_id=STRANGER,
        )
        asyncio.run(inbound._dispatch(message))
        asyncio.run(inbound._dispatch(button))
        events = self.events()
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(
                (event["code"], event["target_ref"]),
                ("inbound.sender_denied", "channel:telegram"),
            )
        self.assertNotIn(str(STRANGER), _journal_text(self.home))

    def test_telegram_button_from_other_authorized_user_is_recorded(self):
        import httpx
        from test_telegram_inbound import (
            AUTH_USER,
            FAKE_ACCOUNT,
            GROUP,
            OTHER_USER,
            ApprovalRouter,
            _abre_pedido,
            _callback,
            make_handler,
        )

        from kairos_gateway.inbound import TelegramChannel, TelegramInbound

        save_config(
            self.home,
            {
                "telegram": {
                    "enabled": True,
                    "chat_id_default": "",
                    "inbound": {
                        "enabled": True,
                        "allowed_user_ids": [AUTH_USER, OTHER_USER],
                        "poll_interval_seconds": 1.0,
                        "experiences": False,
                        "mode": "poll",
                    },
                }
            },
        )

        async def scenario():
            router = ApprovalRouter()
            channel = TelegramChannel(
                FAKE_ACCOUNT,
                client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler())),
            )
            inbound = TelegramInbound(self.home, router, token=FAKE_ACCOUNT, channel=channel)
            turn = await _abre_pedido(inbound, router, user_id=AUTH_USER)
            await inbound._dispatch(_callback(2, "ka:ap1:allow", OTHER_USER))
            await inbound._dispatch(_callback(3, "ka:ap1:deny", AUTH_USER))
            await asyncio.wait_for(turn, 5)
            return router

        router = asyncio.run(scenario())
        self.assertEqual(router.outcomes, ["deny"])
        events = self.events()
        self.assertEqual(
            [(e["code"], e["reason"], e["target_ref"]) for e in events],
            [("inbound.sender_denied", "approval_requester_mismatch", "channel:telegram")],
        )
        text = _journal_text(self.home)
        for identifier in (OTHER_USER, AUTH_USER, GROUP):
            self.assertNotIn(str(identifier), text)

    def test_whatsapp_signature_and_sender_refusals_are_recorded(self):
        from test_whatsapp_inbound import APP_SECRET, VERIFY_TOKEN, _headers, _payload

        from kairos_gateway.whatsapp_inbound import WhatsAppInbound, WhatsAppSignatureError

        save_config(
            self.home,
            {
                "whatsapp": {
                    "enabled": True,
                    "phone_number_id": "22222222222222",
                    "number_default": "",
                    "inbound": {
                        "enabled": True,
                        "allowed_phone_numbers": ["+5511000000000"],
                        "experiences": False,
                    },
                }
            },
        )
        inbound = WhatsAppInbound(
            self.home, object(), app_secret=APP_SECRET, verify_token=VERIFY_TOKEN, adapter=None
        )
        raw = _payload(sender="+5511999888777")
        with self.assertRaises(WhatsAppSignatureError):
            inbound.accept(raw, "sha256=00")
        self.assertEqual(inbound.accept(raw, _headers(APP_SECRET, raw)["X-Hub-Signature-256"]), 0)
        reasons = sorted(event["reason"] for event in self.events())
        self.assertEqual(reasons, ["sender_not_allowed", "signature_invalid"])
        self.assertNotIn("5511999888777", _journal_text(self.home))


if __name__ == "__main__":
    unittest.main()
