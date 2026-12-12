"""Canal de entrada Telegram: updates da Bot API viram turnos do agente.

Fecha o laço que o gateway não tinha: mensagens recebidas passam pela mesma
autenticação fail-closed (allowlist) e pelo mesmo ``InteractionRouter`` das
outras superfícies. Tudo via ``httpx.MockTransport`` — nenhuma rede real.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from kairos_gateway.adapters.config import save_config
from kairos_gateway.inbound import (
    TelegramChannel,
    TelegramError,
    TelegramInbound,
    TelegramUnauthorizedError,
    TelegramUpdate,
    _chunk_text,
    _parse_update,
)

FAKE_ACCOUNT = "123456:ABC-DEF"
CHAT = 987654321
AUTH_USER = 111222333
STRANGER = 999000111
WEBHOOK_TOKEN = "segredo-do-webhook"  # noqa: S105 - fixture sintética de teste


class FakeCall:
    def __init__(self, name: str, arguments: str = "") -> None:
        self.name = name
        self.arguments = arguments


class FakeEvent:
    def __init__(self, kind: str, **kwargs: Any) -> None:
        self.kind = kind
        for key, value in kwargs.items():
            setattr(self, key, value)


class FakeRouter:
    def __init__(self, events: list[Any] | None = None) -> None:
        self.events = list(events or [])
        self.envelopes: list[Any] = []
        self.decisions: list[tuple[str, str, str]] = []

    async def stream(self, envelope: Any) -> Any:
        self.envelopes.append(envelope)
        for event in self.events:
            yield event
        yield FakeEvent("turn_end")

    def decide_tool_approval(self, *, approval_id: str, session_id: str, decision: str) -> None:
        self.decisions.append((approval_id, session_id, decision))


class ApprovalRouter(FakeRouter):
    """Router com a mesma semântica de aprovação do ``InteractionService``.

    O turno emite ``tool_approval_request`` e fica bloqueado no Future até a
    decisão; ``decide_tool_approval`` só resolve a aprovação pendente da mesma
    conversa e recusa a desconhecida — o turno, então, segura o lock do chat
    enquanto espera, como no serviço real.
    """

    def __init__(self, approval_id: str = "ap1") -> None:
        super().__init__()
        self.approval_id = approval_id
        self.pending: dict[str, tuple[str, asyncio.Future[str]]] = {}
        self.requested = asyncio.Event()
        self.outcomes: list[str] = []

    async def stream(self, envelope: Any) -> Any:
        self.envelopes.append(envelope)
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.pending[self.approval_id] = (envelope.conversation_id, future)
        try:
            yield FakeEvent(
                "tool_approval_request",
                tool_approval_id=self.approval_id,
                tool_call=FakeCall(name="bash", arguments="rm -rf /tmp/x"),
            )
            self.requested.set()
            decision = await asyncio.wait_for(future, timeout=5)
        finally:
            self.pending.pop(self.approval_id, None)
        self.outcomes.append(decision)
        yield FakeEvent("delta", text=f"decisão: {decision}")
        yield FakeEvent("turn_end")

    def decide_tool_approval(self, *, approval_id: str, session_id: str, decision: str) -> None:
        self.decisions.append((approval_id, session_id, decision))
        pending = self.pending.get(approval_id)
        if pending is None:
            raise RuntimeError("aprovação não encontrada ou já expirada")
        expected, future = pending
        if expected != session_id:
            raise RuntimeError("aprovação pertence a outra conversa")
        future.set_result(decision)


GROUP = -1001234567890
OTHER_USER = 444555666


def _callback(update_id: int, data: str, user_id: int | None, *, chat_id: int = GROUP):
    return TelegramUpdate(
        update_id=update_id,
        callback_data=data,
        callback_query_id=f"cq{update_id}",
        callback_chat_id=chat_id,
        chat_id=chat_id,
        user_id=user_id,
    )


async def _abre_pedido(
    inbound: TelegramInbound,
    router: ApprovalRouter,
    *,
    user_id: int,
    chat_id: int = GROUP,
    user_name: str = "Ana",
) -> asyncio.Task:
    """Inicia o turno de ``user_id`` e espera o teclado de aprovação sair."""
    turno = asyncio.create_task(
        inbound._dispatch(
            TelegramUpdate(
                update_id=1,
                message_id=1,
                chat_id=chat_id,
                chat_type="supergroup",
                user_id=user_id,
                user_name=user_name,
                text="limpe",
            )
        )
    )
    await asyncio.wait_for(router.requested.wait(), 5)
    return turno


def make_handler(log: list[tuple[str, str, dict]] | None = None, *, extra: None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content or b"{}")
        if log is not None:
            log.append((request.method, str(request.url.path), payload))
        if request.url.path.endswith("/getMe"):
            return httpx.Response(200, json={"ok": True, "result": {"username": "kairos_test_bot"}})
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        if request.url.path.endswith("/sendMessage"):
            return httpx.Response(200, json={"ok": True})
        if request.url.path.endswith("/sendChatAction"):
            return httpx.Response(200, json={"ok": True})
        if request.url.path.endswith("/answerCallbackQuery"):
            return httpx.Response(200, json={"ok": True})
        if request.url.path.endswith("/setWebhook"):
            return httpx.Response(200, json={"ok": True, "result": True})
        if request.url.path.endswith("/deleteWebhook"):
            return httpx.Response(200, json={"ok": True, "result": True})
        if request.url.path.endswith("/getWebhookInfo"):
            return httpx.Response(200, json={"ok": True, "result": {"url": ""}})
        return httpx.Response(404, json={"ok": False, "description": "endpoint desconhecido"})

    return handler


def webhook_secret_stub(home, platform: str, *, field: str | None = None):
    if field == "webhook_secret_token":
        return WEBHOOK_TOKEN
    return FAKE_ACCOUNT


def message_update(update_id: int, text: str, *, user_id: int = AUTH_USER) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id * 10,
            "chat": {"id": CHAT, "type": "private"},
            "from": {"id": user_id},
            "text": text,
        },
    }


class ParseTests(unittest.TestCase):
    def test_mensagem_normal(self):
        u = _parse_update(message_update(7, "oi"))
        self.assertIsNotNone(u)
        assert u is not None
        self.assertEqual(u.update_id, 7)
        self.assertEqual(u.chat_id, CHAT)
        self.assertEqual(u.user_id, AUTH_USER)
        self.assertEqual(u.text, "oi")

    def test_callback_query(self):
        raw = {
            "update_id": 8,
            "callback_query": {
                "id": "cq1",
                "from": {"id": AUTH_USER},
                "data": "ka:ap1:allow",
                "message": {"message_id": 3, "chat": {"id": CHAT}},
            },
        }
        u = _parse_update(raw)
        self.assertIsNotNone(u)
        assert u is not None
        self.assertEqual(u.callback_data, "ka:ap1:allow")
        self.assertEqual(u.callback_chat_id, CHAT)
        self.assertEqual(u.chat_id, CHAT)

    def test_callback_em_grupo_identifica_quem_clicou_nao_o_chat(self):
        raw = {
            "update_id": 9,
            "callback_query": {
                "id": "cq9",
                "from": {"id": OTHER_USER, "first_name": "Bia"},
                "data": "ka:ap1:allow",
                "message": {
                    "message_id": 3,
                    "chat": {"id": GROUP, "type": "supergroup"},
                    "from": {"id": 42, "is_bot": True},
                },
            },
        }
        u = _parse_update(raw)
        assert u is not None
        self.assertEqual(u.user_id, OTHER_USER)
        self.assertEqual(u.callback_chat_id, GROUP)

    def test_mensagem_guarda_o_nome_visivel_do_remetente(self):
        raw = message_update(7, "oi")
        raw["message"]["from"]["first_name"] = "Ana"
        u = _parse_update(raw)
        assert u is not None
        self.assertEqual(u.user_name, "Ana")

    def test_update_irrelevante_ignorado(self):
        self.assertIsNone(_parse_update({"update_id": 9}))
        self.assertIsNone(_parse_update({"message": {"message_id": 1}}))
        self.assertIsNone(_parse_update({}))

    def test_chunk_text_segmenta_sem_perder_dados(self):
        self.assertEqual(_chunk_text("oi"), ["oi"])
        frag = _chunk_text("a" * 9000, limit=100)
        self.assertGreater(len(frag), 1)
        self.assertTrue(all(len(p) <= 100 for p in frag))
        self.assertEqual("".join(frag), "a" * 9000)


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_verify_get_me(self):
        channel = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler()))
        )
        info = await channel.verify()
        self.assertTrue(info["ok"])
        self.assertIn("kairos_test_bot", info["bot"])

    async def test_erro_de_api_e_devidamente_classificado(self):
        def failing(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"ok": False, "description": "Bad Request"})

        channel = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(failing))
        )
        with self.assertRaises(TelegramError):
            await channel.verify()

    async def test_falha_de_rede_e_devidamente_classificada(self):
        def offline(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline")

        channel = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(offline))
        )
        with self.assertRaises(TelegramError):
            await channel.verify()

    async def test_set_webhook_envia_url_allowed_updates_e_secret(self):
        log: list[tuple[str, str, dict]] = []
        channel = TelegramChannel(
            FAKE_ACCOUNT,
            client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log))),
        )
        result = await channel.set_webhook(
            "https://exemplo.com/api/inbound/telegram", secret_token=WEBHOOK_TOKEN
        )
        self.assertTrue(result is True)
        chamadas = [p for _, path, p in log if path.endswith("/setWebhook")]
        self.assertEqual(len(chamadas), 1)
        payload = chamadas[0]
        self.assertEqual(payload["url"], "https://exemplo.com/api/inbound/telegram")
        self.assertEqual(payload["secret_token"], WEBHOOK_TOKEN)
        self.assertEqual(payload["allowed_updates"], ["message", "callback_query"])
        self.assertFalse(payload["drop_pending_updates"])

    async def test_delete_webhook_repassa_drop_pending(self):
        log: list[tuple[str, str, dict]] = []
        channel = TelegramChannel(
            FAKE_ACCOUNT,
            client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log))),
        )
        await channel.delete_webhook(drop_pending=True)
        chamadas = [p for _, path, p in log if path.endswith("/deleteWebhook")]
        self.assertEqual(len(chamadas), 1)
        self.assertTrue(chamadas[0]["drop_pending_updates"])

    async def test_set_webhook_erro_vira_TelegramError(self):
        def failing(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"ok": False, "description": "webhook não pode"})

        channel = TelegramChannel(
            FAKE_ACCOUNT,
            client=httpx.AsyncClient(transport=httpx.MockTransport(failing)),
        )
        with self.assertRaises(TelegramError):
            await channel.set_webhook("https://exemplo.com/", secret_token=WEBHOOK_TOKEN)


class InboundTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        os.environ["KAIROS_DISABLE_KEYRING"] = "1"

    async def asyncTearDown(self) -> None:
        os.environ.pop("KAIROS_DISABLE_KEYRING", None)
        self._tmp.cleanup()

    def _write_config(
        self,
        *,
        enabled: bool = True,
        allowed: tuple[int, ...] = (AUTH_USER,),
        experiences: bool = False,
        mode: str = "poll",
    ) -> None:
        save_config(
            self.home,
            {
                "telegram": {
                    "enabled": True,
                    "chat_id_default": "",
                    "inbound": {
                        "enabled": enabled,
                        "allowed_user_ids": list(allowed),
                        "poll_interval_seconds": 1.0,
                        "experiences": experiences,
                        "mode": mode,
                    },
                },
                "whatsapp": {"enabled": False, "phone_number_id": "", "number_default": ""},
                "slack": {"enabled": False, "channel_default": ""},
                "webhook": {"enabled": False, "endpoints": []},
            },
        )

    def _make(
        self,
        router: FakeRouter | None = None,
        channel: TelegramChannel | None = None,
        *,
        enabled: bool = True,
        allowed: tuple[int, ...] = (AUTH_USER,),
        token: str | None = FAKE_ACCOUNT,
        experiences: bool = False,
        mode: str = "poll",
    ) -> tuple[TelegramInbound, FakeRouter]:
        self._write_config(enabled=enabled, allowed=allowed, experiences=experiences, mode=mode)
        fake = router or FakeRouter()
        chan = channel or TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler()))
        )
        inbound = TelegramInbound(self.home, fake, token=token, channel=chan)
        return inbound, fake

    async def test_allowlist_vazia_derruba_turnos(self):
        inbound, fake = self._make(allowed=())
        await inbound._dispatch(
            TelegramUpdate(update_id=10, message_id=1, chat_id=CHAT, user_id=AUTH_USER, text="oi")
        )
        self.assertEqual(fake.envelopes, [])

    async def test_remetente_nao_autorizado_ignorado(self):
        inbound, fake = self._make()
        await inbound._dispatch(
            TelegramUpdate(update_id=11, message_id=2, chat_id=CHAT, user_id=STRANGER, text="oi")
        )
        self.assertEqual(fake.envelopes, [])

    async def test_canal_desabilitado_ignora_apos_config(self):
        inbound, fake = self._make(enabled=False)
        await inbound._dispatch(
            TelegramUpdate(update_id=12, message_id=3, chat_id=CHAT, user_id=AUTH_USER, text="oi")
        )
        self.assertEqual(fake.envelopes, [])

    async def test_turno_envelope_vai_para_o_router(self):
        fake = FakeRouter(
            events=[FakeEvent("delta", text="Olá "), FakeEvent("delta", text="mundo")]
        )
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        inbound, _ = self._make(fake, chan)
        await inbound._dispatch(
            TelegramUpdate(update_id=13, message_id=4, chat_id=CHAT, user_id=AUTH_USER, text="oi")
        )
        self.assertEqual(len(fake.envelopes), 1)
        env = fake.envelopes[0]
        self.assertEqual(env.conversation_id, f"telegram:{CHAT}")
        self.assertEqual(env.source, "telegram")
        self.assertEqual(env.idempotency_key, "telegram:13")
        self.assertEqual(env.content, "oi")
        self.assertTrue(env.tools)
        self.assertTrue(env.web_search)
        envios = [p for _, path, p in log if path.endswith("/sendMessage")]
        self.assertTrue(any(p.get("text") == "Olá mundo" for p in envios))

    async def test_turno_com_erro_entrega_mensagem_de_falha(self):
        fake = FakeRouter(events=[FakeEvent("turn_error", error="provedor fora")])
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        inbound, _ = self._make(fake, chan)
        await inbound._dispatch(
            TelegramUpdate(update_id=14, message_id=5, chat_id=CHAT, user_id=AUTH_USER, text="oi")
        )
        envios = [p for _, path, p in log if path.endswith("/sendMessage")]
        self.assertTrue(any("provedor fora" in p.get("text", "") for p in envios))

    async def test_aprovacao_emite_teclado_inline(self):
        fake = FakeRouter(
            events=[
                FakeEvent(
                    "tool_approval_request",
                    tool_approval_id="ap1",
                    tool_call=FakeCall(name="bash", arguments="rm -rf /tmp/x"),
                )
            ]
        )
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        inbound, _ = self._make(fake, chan)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=15, message_id=6, chat_id=CHAT, user_id=AUTH_USER, text="limpe"
            )
        )
        envios = [p for _, path, p in log if path.endswith("/sendMessage")]
        aprova = [p for p in envios if p.get("reply_markup")]
        self.assertEqual(len(aprova), 1)
        dados = aprova[0]["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([b["callback_data"] for b in dados], ["ka:ap1:allow", "ka:ap1:deny"])

    async def test_callback_allow_decide_e_responde(self):
        router = ApprovalRouter()
        inbound, _ = self._make(router)
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER, chat_id=CHAT)
        await inbound._dispatch(_callback(16, "ka:ap1:allow", AUTH_USER, chat_id=CHAT))
        await asyncio.wait_for(turno, 5)
        self.assertEqual(router.decisions, [("ap1", f"telegram:{CHAT}", "allow")])
        self.assertEqual(router.outcomes, ["allow"])

    async def test_callback_deny_decide_e_responde(self):
        router = ApprovalRouter()
        inbound, _ = self._make(router)
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER, chat_id=CHAT)
        await inbound._dispatch(_callback(17, "ka:ap1:deny", AUTH_USER, chat_id=CHAT))
        await asyncio.wait_for(turno, 5)
        self.assertEqual(router.decisions, [("ap1", f"telegram:{CHAT}", "deny")])
        self.assertEqual(router.outcomes, ["deny"])

    async def test_callback_de_remetente_fora_da_allowlist_nao_decide(self):
        # Em grupo, qualquer membro vê o teclado inline do pedido feito por um
        # usuário autorizado; o botão não pode servir de atalho à allowlist.
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        inbound, fake = self._make(channel=chan)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=19,
                callback_data="ka:ap1:allow",
                callback_query_id="cq4",
                callback_chat_id=CHAT,
                user_id=STRANGER,
            )
        )
        self.assertEqual(fake.decisions, [])
        respostas = [p for _, path, p in log if path.endswith("/answerCallbackQuery")]
        self.assertEqual(len(respostas), 1)
        self.assertEqual(respostas[0]["callback_query_id"], "cq4")
        self.assertNotIn("Aprovado", respostas[0].get("text", ""))

    async def test_callback_sem_remetente_nao_decide(self):
        inbound, fake = self._make()
        await inbound._dispatch(
            TelegramUpdate(
                update_id=20,
                callback_data="ka:ap1:allow",
                callback_query_id="cq5",
                callback_chat_id=CHAT,
                user_id=None,
            )
        )
        self.assertEqual(fake.decisions, [])

    async def test_callback_com_canal_desabilitado_nao_decide(self):
        inbound, fake = self._make(enabled=False)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=21,
                callback_data="ka:ap1:allow",
                callback_query_id="cq6",
                callback_chat_id=CHAT,
                user_id=AUTH_USER,
            )
        )
        self.assertEqual(fake.decisions, [])

    async def test_callback_desconhecida_ignorada(self):
        inbound, fake = self._make()
        await inbound._dispatch(
            TelegramUpdate(
                update_id=18,
                callback_data="lixo",
                callback_query_id="cq3",
                callback_chat_id=CHAT,
                user_id=AUTH_USER,
            )
        )
        self.assertEqual(fake.decisions, [])

    # --- vínculo da aprovação ao usuário que fez o pedido ---

    def _logged(self) -> tuple[TelegramChannel, list[tuple[str, str, dict]]]:
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        return chan, log

    @staticmethod
    def _respostas(log: list[tuple[str, str, dict]], cq: str) -> list[str]:
        return [
            p.get("text", "")
            for _, path, p in log
            if path.endswith("/answerCallbackQuery") and p.get("callback_query_id") == cq
        ]

    async def test_grupo_quem_pediu_aprova_e_decide(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER)
        await inbound._dispatch(_callback(30, "ka:ap1:allow", AUTH_USER))
        await asyncio.wait_for(turno, 5)
        self.assertEqual(router.decisions, [("ap1", f"telegram:{GROUP}", "allow")])
        self.assertEqual(router.outcomes, ["allow"])
        self.assertEqual(self._respostas(log, "cq30"), ["Aprovado"])

    async def test_grupo_outro_autorizado_nao_decide_e_quem_pediu_ainda_pode(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER)
        for update_id, decision in ((31, "allow"), (32, "deny")):
            await inbound._dispatch(_callback(update_id, f"ka:ap1:{decision}", OTHER_USER))
        self.assertEqual(router.decisions, [])
        self.assertFalse(turno.done())
        for cq in ("cq31", "cq32"):
            self.assertEqual(self._respostas(log, cq), ["Somente quem fez o pedido pode decidir."])
        await inbound._dispatch(_callback(33, "ka:ap1:deny", AUTH_USER))
        await asyncio.wait_for(turno, 5)
        self.assertEqual(router.decisions, [("ap1", f"telegram:{GROUP}", "deny")])
        self.assertEqual(router.outcomes, ["deny"])

    async def test_aviso_de_aprovacao_diz_quem_pode_decidir(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER, user_name="Ana")
        avisos = [
            p for _, path, p in log if path.endswith("/sendMessage") and p.get("reply_markup")
        ]
        self.assertEqual(len(avisos), 1)
        self.assertIn("Somente Ana pode decidir", avisos[0]["text"])
        await inbound._dispatch(_callback(34, "ka:ap1:deny", AUTH_USER))
        await asyncio.wait_for(turno, 5)

    async def test_aprovacao_desconhecida_recusa_sem_decidir(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        await inbound._dispatch(_callback(35, "ka:inexistente:allow", AUTH_USER))
        self.assertEqual(router.decisions, [])
        self.assertEqual(self._respostas(log, "cq35"), ["Aprovação expirada ou desconhecida."])

    async def test_processo_reiniciado_nao_conhece_o_vinculo_e_recusa(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        antes, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(antes, router, user_id=AUTH_USER)
        depois = TelegramInbound(self.home, router, token=FAKE_ACCOUNT, channel=chan)
        await depois._dispatch(_callback(36, "ka:ap1:allow", AUTH_USER))
        self.assertEqual(router.decisions, [])
        self.assertFalse(turno.done())
        self.assertEqual(self._respostas(log, "cq36"), ["Aprovação expirada ou desconhecida."])
        await antes._dispatch(_callback(37, "ka:ap1:deny", AUTH_USER))
        await asyncio.wait_for(turno, 5)

    async def test_botao_de_outro_chat_nao_decide(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER)
        await inbound._dispatch(_callback(38, "ka:ap1:allow", AUTH_USER, chat_id=CHAT))
        self.assertEqual(router.decisions, [])
        self.assertEqual(self._respostas(log, "cq38"), ["Aprovação expirada ou desconhecida."])
        await inbound._dispatch(_callback(39, "ka:ap1:deny", AUTH_USER))
        await asyncio.wait_for(turno, 5)

    async def test_apos_decidir_o_vinculo_some_e_segundo_clique_nao_decide(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER)
        await inbound._dispatch(_callback(40, "ka:ap1:allow", AUTH_USER))
        await inbound._dispatch(_callback(41, "ka:ap1:deny", AUTH_USER))
        await asyncio.wait_for(turno, 5)
        self.assertEqual(router.decisions, [("ap1", f"telegram:{GROUP}", "allow")])
        self.assertEqual(self._respostas(log, "cq41"), ["Aprovação expirada ou desconhecida."])

    async def test_fim_do_turno_remove_o_vinculo(self):
        # Pedido que expira no serviço (o turno termina sem decisão pelo botão):
        # o clique tardio é recusado aqui mesmo, sem chegar ao router.
        fake = FakeRouter(
            events=[
                FakeEvent(
                    "tool_approval_request",
                    tool_approval_id="ap9",
                    tool_call=FakeCall(name="bash", arguments="x"),
                )
            ]
        )
        chan, log = self._logged()
        inbound, _ = self._make(fake, chan)
        await inbound._dispatch(
            TelegramUpdate(update_id=42, message_id=1, chat_id=CHAT, user_id=AUTH_USER, text="x")
        )
        await inbound._dispatch(_callback(43, "ka:ap9:allow", AUTH_USER, chat_id=CHAT))
        self.assertEqual(fake.decisions, [])
        self.assertEqual(self._respostas(log, "cq43"), ["Aprovação expirada ou desconhecida."])

    def _pedido_simples(self) -> FakeRouter:
        return FakeRouter(
            events=[
                FakeEvent(
                    "tool_approval_request",
                    tool_approval_id="ap7",
                    tool_call=FakeCall(name="bash", arguments="x"),
                )
            ]
        )

    async def test_falha_no_envio_do_teclado_nao_deixa_vinculo(self):
        log: list[tuple[str, str, dict]] = []
        base = make_handler(log)

        def teclado_falha(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content or b"{}")
            if request.url.path.endswith("/sendMessage") and payload.get("reply_markup"):
                return httpx.Response(500, json={"ok": False, "description": "boom"})
            return base(request)

        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(teclado_falha))
        )
        fake = self._pedido_simples()
        inbound, _ = self._make(fake, chan)
        await inbound._dispatch(
            TelegramUpdate(update_id=44, message_id=1, chat_id=CHAT, user_id=AUTH_USER, text="x")
        )
        self.assertEqual(inbound._approval_owners, {})
        await inbound._dispatch(_callback(45, "ka:ap7:allow", AUTH_USER, chat_id=CHAT))
        self.assertEqual(fake.decisions, [])
        self.assertEqual(self._respostas(log, "cq45"), ["Aprovação expirada ou desconhecida."])

    async def test_cancelamento_durante_o_envio_do_teclado_nao_deixa_vinculo(self):
        enviando = asyncio.Event()

        class Channel:
            async def send_typing(self, chat_id):
                return None

            async def send_text(self, chat_id, text, *, reply_markup=None):
                if reply_markup is not None:
                    enviando.set()
                    await asyncio.Event().wait()

        inbound, _ = self._make(self._pedido_simples())
        inbound._channel = Channel()
        turno = asyncio.create_task(
            inbound._dispatch(
                TelegramUpdate(
                    update_id=46, message_id=1, chat_id=CHAT, user_id=AUTH_USER, text="x"
                )
            )
        )
        await asyncio.wait_for(enviando.wait(), 5)
        turno.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await turno
        self.assertEqual(inbound._approval_owners, {})

    async def test_cliques_simultaneos_resultam_numa_unica_decisao(self):
        router = ApprovalRouter()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER)
        await asyncio.gather(
            inbound._dispatch(_callback(47, "ka:ap1:allow", AUTH_USER)),
            inbound._dispatch(_callback(48, "ka:ap1:deny", AUTH_USER)),
            inbound._dispatch(_callback(49, "ka:ap1:allow", OTHER_USER)),
        )
        await asyncio.wait_for(turno, 5)
        self.assertEqual(len(router.decisions), 1)
        self.assertEqual(router.decisions[0][:2], ("ap1", f"telegram:{GROUP}"))
        self.assertEqual(router.outcomes, [router.decisions[0][2]])
        self.assertEqual(inbound._approval_owners, {})
        # Os perdedores são recusados sem decidir — com o vínculo já consumido
        # ou não, nenhum deles chega ao router.
        recusas = {"Somente quem fez o pedido pode decidir.", "Aprovação expirada ou desconhecida."}
        perdedores = [cq for cq in ("cq47", "cq48") if self._respostas(log, cq)[0] in recusas]
        self.assertEqual(len(perdedores), 1)
        self.assertIn(self._respostas(log, "cq49")[0], recusas)

    async def test_excecao_do_router_na_decisao_remove_o_vinculo(self):
        class FalhaAoDecidir(ApprovalRouter):
            def decide_tool_approval(self, *, approval_id, session_id, decision):
                self.decisions.append((approval_id, session_id, decision))
                raise RuntimeError("serviço indisponível")

        router = FalhaAoDecidir()
        chan, log = self._logged()
        inbound, _ = self._make(router, chan, allowed=(AUTH_USER, OTHER_USER))
        turno = await _abre_pedido(inbound, router, user_id=AUTH_USER)
        try:
            await inbound._dispatch(_callback(50, "ka:ap1:allow", AUTH_USER))
            self.assertEqual(self._respostas(log, "cq50"), ["serviço indisponível"])
            self.assertEqual(inbound._approval_owners, {})
            await inbound._dispatch(_callback(51, "ka:ap1:allow", AUTH_USER))
            self.assertEqual(len(router.decisions), 1)
            self.assertEqual(self._respostas(log, "cq51"), ["Aprovação expirada ou desconhecida."])
        finally:
            turno.cancel()
            await asyncio.gather(turno, return_exceptions=True)

    async def test_webhook_aplica_o_mesmo_vinculo(self):
        router = ApprovalRouter()
        chan, log = self._logged()

        def callback_raw(update_id: int, data: str, user_id: int) -> bytes:
            return json.dumps(
                {
                    "update_id": update_id,
                    "callback_query": {
                        "id": f"cq{update_id}",
                        "from": {"id": user_id, "first_name": "X"},
                        "data": data,
                        "message": {"message_id": 5, "chat": {"id": GROUP, "type": "supergroup"}},
                    },
                }
            ).encode()

        async def espera_resposta(cq: str) -> None:
            for _ in range(500):
                if self._respostas(log, cq):
                    return
                await asyncio.sleep(0.01)
            self.fail(f"sem answerCallbackQuery para {cq}")

        with patch("kairos_gateway.inbound.platform_secret", side_effect=webhook_secret_stub):
            inbound, _ = self._make(router, chan, mode="webhook", allowed=(AUTH_USER, OTHER_USER))
        pedido = {
            "update_id": 60,
            "message": {
                "message_id": 600,
                "chat": {"id": GROUP, "type": "supergroup"},
                "from": {"id": AUTH_USER, "first_name": "Ana"},
                "text": "limpe",
            },
        }
        await inbound.accept_webhook(json.dumps(pedido).encode(), WEBHOOK_TOKEN)
        await asyncio.wait_for(router.requested.wait(), 5)
        await inbound.accept_webhook(callback_raw(61, "ka:ap1:allow", OTHER_USER), WEBHOOK_TOKEN)
        await espera_resposta("cq61")
        self.assertEqual(router.decisions, [])
        self.assertEqual(self._respostas(log, "cq61"), ["Somente quem fez o pedido pode decidir."])
        await inbound.accept_webhook(callback_raw(62, "ka:ap1:allow", AUTH_USER), WEBHOOK_TOKEN)
        await espera_resposta("cq62")
        await asyncio.wait_for(asyncio.gather(*list(inbound._tasks)), 5)
        self.assertEqual(router.decisions, [("ap1", f"telegram:{GROUP}", "allow")])
        self.assertEqual(router.outcomes, ["allow"])

    async def test_slash_start_envia_ajuda_sem_turno(self):
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        inbound, fake = self._make(channel=chan)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=19, message_id=7, chat_id=CHAT, user_id=AUTH_USER, text="/start"
            )
        )
        self.assertEqual(fake.envelopes, [])
        envios = [p for _, path, p in log if path.endswith("/sendMessage")]
        self.assertTrue(any("Kairos Agent" in p.get("text", "") for p in envios))

    async def test_typing_enviado_durante_o_turno(self):
        class SlowRouter(FakeRouter):
            async def stream(self, envelope: Any) -> Any:
                self.envelopes.append(envelope)
                yield FakeEvent("delta", text="processando...")
                await asyncio.sleep(0.01)
                yield FakeEvent("turn_end")

        fake_stream = SlowRouter()
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        inbound, _ = self._make(fake_stream, chan)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=20, message_id=8, chat_id=CHAT, user_id=AUTH_USER, text="relatório"
            )
        )
        acoes = [p for _, path, p in log if path.endswith("/sendChatAction")]
        self.assertTrue(
            any(p.get("chat_id") == CHAT and p.get("action") == "typing" for p in acoes)
        )

    async def test_saida_longa_fica_chunkada(self):
        corpo = "x" * 9000
        fake = FakeRouter(events=[FakeEvent("delta", text=corpo)])
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log)))
        )
        inbound, _ = self._make(fake, chan)
        await inbound._dispatch(
            TelegramUpdate(update_id=21, message_id=9, chat_id=CHAT, user_id=AUTH_USER, text="puxe")
        )
        envios = [p for _, path, p in log if path.endswith("/sendMessage")]
        textos = [p["text"] for p in envios if p.get("text")]
        self.assertGreater(len(textos), 1)
        self.assertTrue(all(len(t) <= 4000 for t in textos))
        self.assertEqual("".join(textos), corpo)

    async def test_drain_marker_encerra_o_loop(self):
        inbound, _ = self._make()
        (self.home / ".drain_request.json").write_text("{}", encoding="utf-8")
        await inbound._poll_loop()  # não deve levantar

    async def test_offset_avanca_e_persiste(self):
        calls: list[int] = []

        def scripted(request: httpx.Request) -> httpx.Response:
            if not request.url.path.endswith("/getUpdates"):
                return make_handler()(request)
            offset = int(request.url.params.get("offset", 1))
            calls.append(offset)
            if offset == 1:
                return httpx.Response(200, json={"ok": True, "result": [message_update(1, "oi")]})
            (self.home / ".drain_request.json").write_text("{}", encoding="utf-8")
            return httpx.Response(200, json={"ok": True, "result": []})

        inbound, _ = self._make(
            channel=TelegramChannel(
                FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(scripted))
            )
        )
        await inbound._poll_loop()
        self.assertEqual(calls, [1, 2])
        estado = json.loads((self.home / "inbound-telegram.json").read_text(encoding="utf-8"))
        self.assertEqual(estado["consumed"], 1)

    async def test_run_recusa_canal_desabilitado(self):
        inbound, _ = self._make(enabled=False)
        with self.assertRaises(TelegramError):
            await inbound.run()

    async def test_run_recusa_no_modo_webhook(self):
        inbound, _ = self._make(mode="webhook")
        with self.assertRaises(TelegramError):
            await inbound.run()

    async def test_authorize_webhook_sem_secret_ou_header_recusa(self):
        inbound, _ = self._make(mode="webhook")
        self.assertFalse(inbound.authorize_webhook(None))
        self.assertFalse(inbound.authorize_webhook(""))
        self.assertFalse(inbound.authorize_webhook(WEBHOOK_TOKEN))

    async def test_authorize_webhook_com_secret_compara_em_tempo_constante(self):
        with patch("kairos_gateway.inbound.platform_secret", side_effect=webhook_secret_stub):
            inbound, _ = self._make(mode="webhook")
        self.assertTrue(inbound.authorize_webhook(WEBHOOK_TOKEN))
        self.assertFalse(inbound.authorize_webhook("segredo-errado"))

    async def test_accept_webhook_no_modo_poll_recusa_fechado(self):
        with patch("kairos_gateway.inbound.platform_secret", side_effect=webhook_secret_stub):
            inbound, _ = self._make()
        with self.assertRaises(TelegramError):
            await inbound.accept_webhook(b"{}", WEBHOOK_TOKEN)

    async def test_accept_webhook_secret_divergente_recusa(self):
        with patch("kairos_gateway.inbound.platform_secret", side_effect=webhook_secret_stub):
            inbound, _ = self._make(mode="webhook")
        with self.assertRaises(TelegramUnauthorizedError):
            await inbound.accept_webhook(b"{}", "segredo-errado")

    async def test_accept_webhook_despacha_turno_para_o_router(self):
        log: list[tuple[str, str, dict]] = []
        chan = TelegramChannel(
            FAKE_ACCOUNT,
            client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler(log))),
        )
        with patch("kairos_gateway.inbound.platform_secret", side_effect=webhook_secret_stub):
            inbound, fake = self._make(mode="webhook", channel=chan)
            await inbound.accept_webhook(
                json.dumps(message_update(50, "oi")).encode(), WEBHOOK_TOKEN
            )
            for _ in range(200):
                if fake.envelopes:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.01)
        self.assertEqual(len(fake.envelopes), 1)
        self.assertEqual(fake.envelopes[0].idempotency_key, "telegram:50")
        envios = [p for _, path, p in log if path.endswith("/sendMessage")]
        self.assertTrue(any("Sem resposta." in p.get("text", "") for p in envios))

    async def test_accept_webhook_payload_irrelevante_descarta_sem_turno(self):
        with patch("kairos_gateway.inbound.platform_secret", side_effect=webhook_secret_stub):
            inbound, fake = self._make(mode="webhook")
            await inbound.accept_webhook(b'{"update_id": 1}', WEBHOOK_TOKEN)
            await inbound.accept_webhook(b"nao-e-json", WEBHOOK_TOKEN)
            await inbound.accept_webhook(b"[1,2]", WEBHOOK_TOKEN)
            await asyncio.sleep(0.05)
        self.assertEqual(fake.envelopes, [])

    async def test_sem_token_no_cofre_erro_fechado(self):
        self._write_config()
        with self.assertRaises(TelegramError):
            TelegramInbound(self.home, FakeRouter(), token=None)

    async def test_erro_no_get_updates_nao_derruba_o_loop(self):
        calls = {"n": 0}

        def failing_then_ok(request: httpx.Request) -> httpx.Response:
            if not request.url.path.endswith("/getUpdates"):
                return make_handler()(request)
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(500, json={"ok": False, "description": "boom"})
            (self.home / ".drain_request.json").write_text("{}", encoding="utf-8")
            return httpx.Response(200, json={"ok": True, "result": []})

        inbound, _ = self._make(
            channel=TelegramChannel(
                FAKE_ACCOUNT,
                client=httpx.AsyncClient(transport=httpx.MockTransport(failing_then_ok)),
            )
        )
        await inbound._poll_loop()  # falha transitória é tolerada no ciclo
        self.assertGreaterEqual(calls["n"], 2)


class InboundExperienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        os.environ["KAIROS_DISABLE_KEYRING"] = "1"

    async def asyncTearDown(self) -> None:
        os.environ.pop("KAIROS_DISABLE_KEYRING", None)
        self._tmp.cleanup()

    def _write_inbound_config(self, *, experiences: bool) -> None:
        from kairos_gateway.adapters.config import save_config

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
                        "experiences": experiences,
                    },
                },
                "whatsapp": {"enabled": False, "phone_number_id": "", "number_default": ""},
                "slack": {"enabled": False, "channel_default": ""},
                "webhook": {"enabled": False, "endpoints": []},
            },
        )

    def _make(self, *, experiences: bool) -> tuple[TelegramInbound, FakeRouter]:
        self._write_inbound_config(experiences=experiences)
        fake = FakeRouter()
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler()))
        )
        inbound = TelegramInbound(self.home, fake, token=FAKE_ACCOUNT, channel=chan)
        return inbound, fake

    async def test_off_nao_injeta_experiencia(self):
        from kairos_memory import ExperienceStatus, ExperienceStore

        store = ExperienceStore(self.home)
        store.add(
            trigger="rede caiu",
            observation="sem internet",
            correction="restart no roteador",
            status=ExperienceStatus.ATIVA,
        )
        inbound, fake = self._make(experiences=False)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=1, message_id=1, chat_id=CHAT, user_id=AUTH_USER, text="rede caiu"
            )
        )
        self.assertEqual(len(fake.envelopes), 1)
        self.assertEqual(fake.envelopes[0].content, "rede caiu")

    async def test_on_injeta_correcao_no_turno(self):
        from kairos_memory import ExperienceStatus, ExperienceStore

        store = ExperienceStore(self.home)
        store.add(
            trigger="rede caiu",
            observation="sem internet",
            correction="restart no roteador",
            status=ExperienceStatus.ATIVA,
        )
        inbound, fake = self._make(experiences=True)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=2, message_id=2, chat_id=CHAT, user_id=AUTH_USER, text="rede caiu"
            )
        )
        self.assertEqual(len(fake.envelopes), 1)
        content = fake.envelopes[0].content
        self.assertIn("restart no roteador", content)
        self.assertTrue(content.rstrip().endswith("rede caiu"))

    async def test_on_sem_correcoes_nao_muda_conteudo(self):
        inbound, fake = self._make(experiences=True)
        await inbound._dispatch(
            TelegramUpdate(update_id=3, message_id=3, chat_id=CHAT, user_id=AUTH_USER, text="oi")
        )
        self.assertEqual(len(fake.envelopes), 1)
        self.assertEqual(fake.envelopes[0].content, "oi")

    async def test_ausencia_da_chave_liga_por_padrao(self):
        import json

        from kairos_memory import ExperienceStatus, ExperienceStore

        ExperienceStore(self.home).add(
            trigger="rede caiu",
            observation="sem internet",
            correction="restart no roteador",
            status=ExperienceStatus.ATIVA,
        )
        (self.home / "messaging.json").write_text(
            json.dumps(
                {
                    "telegram": {
                        "enabled": True,
                        "chat_id_default": "",
                        "inbound": {
                            "enabled": True,
                            "allowed_user_ids": [AUTH_USER],
                            "poll_interval_seconds": 1.0,
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        fake = FakeRouter()
        chan = TelegramChannel(
            FAKE_ACCOUNT, client=httpx.AsyncClient(transport=httpx.MockTransport(make_handler()))
        )
        inbound = TelegramInbound(self.home, fake, token=FAKE_ACCOUNT, channel=chan)
        await inbound._dispatch(
            TelegramUpdate(
                update_id=4, message_id=4, chat_id=CHAT, user_id=AUTH_USER, text="rede caiu"
            )
        )
        self.assertEqual(len(fake.envelopes), 1)
        self.assertIn("restart no roteador", fake.envelopes[0].content)


class TelegramCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_typing_task_retains_external_cancellation(self):
        entered = asyncio.Event()

        class Channel:
            async def send_typing(self, chat_id):
                entered.set()

        inbound = object.__new__(TelegramInbound)
        inbound._channel = Channel()
        typing = asyncio.create_task(inbound._typing_loop(CHAT, asyncio.Event()))
        await entered.wait()
        typing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await typing

    async def _verify_dispatch_cancel(self, *, during_stream):
        entered = asyncio.Event()
        messages = []
        owner = None

        class Channel:
            async def send_typing(self, chat_id):
                if not during_stream:
                    asyncio.current_task().add_done_callback(lambda completed: owner.cancel())
                entered.set()

            async def send_text(self, chat_id, text):
                messages.append(text)

        class Router:
            async def stream(self, envelope):
                await entered.wait()
                if during_stream:
                    await asyncio.Event().wait()
                yield FakeEvent("turn_end")

        inbound = object.__new__(TelegramInbound)
        inbound._channel = Channel()
        inbound._router = Router()
        inbound._experiences = False
        update = TelegramUpdate(update_id=1, message_id=1, chat_id=CHAT, text="cancel probe")
        owner = asyncio.create_task(inbound._dispatch_agent(update))
        try:
            await entered.wait()
            if during_stream:
                owner.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await owner
            self.assertEqual(messages, [])
        finally:
            if not owner.done():
                owner.cancel()
            await asyncio.gather(owner, return_exceptions=True)

    async def test_active_turn_cancel_does_not_send_final_message(self):
        await self._verify_dispatch_cancel(during_stream=True)

    async def test_cancel_at_typing_completion_does_not_send_final_message(self):
        await self._verify_dispatch_cancel(during_stream=False)

    async def test_repeated_cancel_waits_for_typing_cleanup(self):
        entered, draining, release, stopped = (asyncio.Event() for _ in range(4))
        messages = []

        class Channel:
            async def send_typing(self, chat_id):
                try:
                    entered.set()
                    await asyncio.Event().wait()
                finally:
                    draining.set()
                    await release.wait()
                    stopped.set()

            async def send_text(self, chat_id, text):
                messages.append(text)

        class Router:
            async def stream(self, envelope):
                await entered.wait()
                yield FakeEvent("turn_end")

        inbound = object.__new__(TelegramInbound)
        inbound._channel = Channel()
        inbound._router = Router()
        inbound._experiences = False
        update = TelegramUpdate(update_id=2, message_id=2, chat_id=CHAT, text="drain probe")
        owner = asyncio.create_task(inbound._dispatch_agent(update))
        try:
            await draining.wait()
            owner.cancel()
            await asyncio.sleep(0)
            owner.cancel()
            await asyncio.sleep(0)
            self.assertFalse(owner.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await owner
            self.assertTrue(stopped.is_set())
            self.assertEqual(messages, [])
        finally:
            release.set()
            await asyncio.gather(owner, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
