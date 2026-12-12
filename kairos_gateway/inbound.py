"""Canal de entrada Telegram: mensagens recebidas viram turnos do agente.

O canal de entrada fecha o laço que o gateway hoje não tem: enquanto
``kairos_gateway`` só entrega mensagens para fora, este módulo recebe
``update`` da Bot API (long-polling ``getUpdates``), autentica o remetente
pela lista explícita de usuários autorizados e submete o texto ao mesmo
serviço de interação das interfaces web/terminal — que decide ferramentas e
emite aprovações.

Nenhum canal de origem (NDC) existe no Kairos (``agendamentos.md:261``).
Este módulo é o primeiro NDC.

Princípios (herdados do AGENTS.md):

- **Fail-closed.** Lista de autorizados vazia → ninguém fala com o agente.
  Aprovação que precede a mensagem é recusada por timeout (90 s), nunca
  aprovada.
- **Sem efeito fingido.** Cada resposta Telegram é efeito real; ignorar um
  update aceito sem construir o turno é bug.
- **Cinto estreito.** Só constroem turnos mensagens de usuários
  explicitamente autorizados; tudo o mais é ignorado sem revelar presença.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import dataclass
from hmac import compare_digest
from pathlib import Path
from typing import Any, Protocol

import httpx

from kairos_gateway.adapters.config import load_config, platform_secret
from kairos_gateway.service import DRAIN_MARKER
from kairos_providers._async_cleanup import cancel_owned_task, complete_cleanup

__all__ = [
    "TelegramChannel",
    "TelegramError",
    "TelegramInbound",
    "TelegramUnauthorizedError",
    "build_telegram_inbound",
    "stop_telegram_inbound",
]

logger = logging.getLogger(__name__)

_TELEGRAM_API = "https://api.telegram.org/bot{token}"
_MAX_TEXT = 4000  # margem segura sobre o limite de 4096
_TYPING_INTERVAL = 5.0
_INBOUND_STATE_FILE = "inbound-telegram.json"
_PREFIX = "ka:"


class TelegramError(Exception):
    """Erro de configuração ou autenticação no canal de entrada."""


class TelegramUnauthorizedError(TelegramError):
    """Webhook recusado: secret_token divergente ou ausente (fail-closed)."""


class InteractionRouterProtocol(Protocol):
    """Duck-typing mínima do ``InteractionRouter`` usado neste módulo."""

    async def stream(self, envelope: Any) -> Any: ...

    def decide_tool_approval(self, *, approval_id: str, session_id: str, decision: str) -> None: ...


# ---------------------------------------------------------------------------


def _chunk_text(text: str, limit: int = _MAX_TEXT) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        idx = remaining.rfind("\n", 0, limit)
        if idx <= 0:
            idx = limit
        chunks.append(remaining[:idx])
        remaining = remaining[idx:].lstrip("\n")
    return chunks or [""]


# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TelegramUpdate:
    """Campos relevantes de um ``update`` da Bot API."""

    update_id: int
    message_id: int | None = None
    chat_id: int | None = None
    chat_type: str = ""
    user_id: int | None = None
    user_name: str = ""
    text: str | None = None
    callback_data: str | None = None
    callback_query_id: str | None = None
    callback_chat_id: int | None = None


def _parse_update(raw: dict[str, Any]) -> TelegramUpdate | None:
    """Extrai apenas o que o canal de entrada precisa; ignora updates irrelevantes."""
    update_id = raw.get("update_id")
    if not isinstance(update_id, int):
        return None

    cbq = raw.get("callback_query")
    if isinstance(cbq, dict):
        cb_msg = cbq.get("message")
        # Quem clicou é ``callback_query.from`` — nunca o chat nem o autor da
        # mensagem do teclado (o bot): em grupo, o chat é de todos.
        cb_from = cbq.get("from")
        cb_chat = {}
        if isinstance(cb_msg, dict):
            cb_chat = cb_msg.get("chat")
        if not isinstance(cb_chat, dict):
            cb_chat = {}
        if not isinstance(cb_from, dict):
            cb_from = {}
        return TelegramUpdate(
            update_id=update_id,
            callback_data=cbq.get("data"),
            callback_query_id=cbq.get("id"),
            callback_chat_id=cb_chat.get("id"),
            chat_id=cb_chat.get("id"),
            user_id=cb_from.get("id"),
            user_name=_visible_name(cb_from),
        )

    msg = raw.get("message")
    if not isinstance(msg, dict):
        return None
    chat = msg.get("chat")
    from_user = msg.get("from")
    if not isinstance(chat, dict):
        chat = {}
    if not isinstance(from_user, dict):
        from_user = {}
    return TelegramUpdate(
        update_id=update_id,
        message_id=msg.get("message_id"),
        chat_id=chat.get("id"),
        chat_type=chat.get("type", ""),
        user_id=from_user.get("id"),
        user_name=_visible_name(from_user),
        text=msg.get("text"),
    )


def _visible_name(user: dict[str, Any]) -> str:
    """Nome que o próprio Telegram já exibe no chat (nunca o ID numérico)."""
    for key in ("first_name", "username"):
        value = user.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:64]
    return ""


# ---------------------------------------------------------------------------


class TelegramChannel:
    """Transporte de baixo nível: comunicação com a Bot API."""

    def __init__(
        self,
        token: str,
        *,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token.strip()
        self._client = client or httpx.AsyncClient(timeout=timeout)

    def _url(self, method: str) -> str:
        return f"{_TELEGRAM_API.format(token=self._token)}/{method}"

    async def _post(self, method: str, **payload: Any) -> dict[str, Any]:
        try:
            res = await self._client.post(self._url(method), json=payload)
            data = res.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TelegramError(f"API do Telegram sem resposta: {exc}") from exc
        if not data.get("ok"):
            desc = data.get("description") or f"HTTP {res.status_code}"
            raise TelegramError(f"Bot API {method}: {desc}")
        return data.get("result") or {}

    async def get_updates(self, offset: int, *, poll_seconds: int = 30) -> list[dict[str, Any]]:
        try:
            res = await self._client.get(
                self._url("getUpdates"),
                params={"offset": offset, "timeout": poll_seconds},
            )
            data = res.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TelegramError(f"API do Telegram sem resposta: {exc}") from exc
        if not data.get("ok"):
            desc = data.get("description") or f"HTTP {res.status_code}"
            raise TelegramError(f"Bot API getUpdates: {desc}")
        return data.get("result") or []

    async def verify(self) -> dict[str, Any]:
        result = await self._post("getMe")
        username = result.get("username") or result.get("first_name") or "desconhecido"
        return {"ok": True, "bot": f"@{username}"}

    async def set_webhook(
        self, url: str, *, secret_token: str | None = None, drop_pending: bool = False
    ) -> dict[str, Any]:
        """Registra o endpoint do webhook e desativa o long-polling (getUpdates 409)."""
        payload: dict[str, Any] = {
            "url": url,
            "allowed_updates": ["message", "callback_query"],
            "drop_pending_updates": drop_pending,
        }
        if secret_token:
            payload["secret_token"] = secret_token
        return await self._post("setWebhook", **payload)

    async def delete_webhook(self, drop_pending: bool = False) -> dict[str, Any]:
        return await self._post("deleteWebhook", drop_pending_updates=drop_pending)

    async def webhook_info(self) -> dict[str, Any]:
        return await self._post("getWebhookInfo")

    async def send_text(
        self, chat_id: int, text: str, *, reply_markup: dict | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self._post("sendMessage", **payload)

    async def send_typing(self, chat_id: int) -> None:
        with suppress(TelegramError):
            await self._post("sendChatAction", chat_id=chat_id, action="typing")

    async def answer_callback(self, callback_query_id: str, text: str = "") -> None:
        with suppress(TelegramError):
            await self._post(
                "answerCallbackQuery",
                callback_query_id=callback_query_id,
                text=text,
            )


# ---------------------------------------------------------------------------
# Estado persistente (high-water mark de updates processados)


@dataclass
class _InboundState:
    consumed: int = 0

    @classmethod
    def load(cls, home: Path) -> _InboundState:
        path = home / _INBOUND_STATE_FILE
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            return cls()
        return cls(consumed=int(raw.get("consumed", 0)))

    def persist(self, home: Path) -> None:
        path = home / _INBOUND_STATE_FILE
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"consumed": self.consumed}), encoding="utf-8")
        tmp.replace(path)


# ---------------------------------------------------------------------------
# TelegramInbound — orquestração (auth + despacho + aprovações)


class TelegramInbound:
    """Canal de entrada: long-polling + autenticação + ponte para o agente."""

    _CMD_HELP = (
        "Kairos Agent\n\n"
        "Envie qualquer mensagem para conversar com o agente.\n"
        "Comandos:\n"
        "/start — esta mensagem\n"
        "/status — estado do canal de entrada"
    )

    def __init__(
        self,
        home: Path,
        router: Any,
        *,
        token: str | None = None,
        channel: TelegramChannel | None = None,
    ) -> None:
        self.home = Path(home)
        doc = load_config(self.home)
        inbound = doc["telegram"].get("inbound", {})
        self._inbound_enabled: bool = inbound.get("enabled", False)
        self._allowed: frozenset[int] = frozenset(inbound.get("allowed_user_ids", []))
        self._poll_interval: float = float(inbound.get("poll_interval_seconds", 2.0))
        self._experiences: bool = bool(inbound.get("experiences", True))
        mode = str(inbound.get("mode", "poll"))
        if mode not in ("poll", "webhook"):
            raise TelegramError("inbound.mode deve ser 'poll' ou 'webhook'")
        self._mode: str = mode
        self._router = router
        resolved_token = token or platform_secret(self.home, "telegram")
        if not resolved_token:
            raise TelegramError("token do Telegram não configurado no cofre")
        self._channel = channel or TelegramChannel(resolved_token)
        self._webhook_secret_token: str | None = platform_secret(
            self.home, "telegram", field="webhook_secret_token"
        )
        self._state = _InboundState.load(self.home)
        self._chat_locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()
        # approval_id → (conversa, user_id de quem fez o pedido). Só em memória,
        # com o ciclo de vida do Future no serviço: nasce quando o teclado sai,
        # morre na decisão pelo botão ou no fim do turno (decidido, expirado ou
        # cancelado). Processo novo não herda vínculo — o botão é recusado.
        self._approval_owners: dict[str, tuple[str, int]] = {}

    @property
    def inbound_enabled(self) -> bool:
        return self._inbound_enabled

    @property
    def allowed_user_ids(self) -> frozenset[int]:
        return self._allowed

    @property
    def experiences_enabled(self) -> bool:
        return self._experiences

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def webhook_secret_token(self) -> str | None:
        return self._webhook_secret_token

    # --- shutdown ---

    async def _shutdown_pending_tasks(self) -> None:
        """Dá tempo razoável para tasks em andamento terminarem; cancela as que sobrarem."""
        if not self._tasks:
            return
        _, pending = await asyncio.wait(list(self._tasks), timeout=3.0)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    # --- ciclo principal ---

    async def run(self) -> None:
        if self._mode == "webhook":
            raise TelegramError(
                "inbound.mode é 'webhook' — o servidor web atende /api/inbound/telegram; "
                "não use `kairos telegram run` (ou devolva o modo a 'poll')"
            )
        if not self._inbound_enabled:
            raise TelegramError("canal de entrada desabilitado (inbound.enabled = false)")
        verify = await self._channel.verify()
        logger.info("bot conectado: %s", verify.get("bot"))
        try:
            await self._poll_loop()
        except KeyboardInterrupt:
            logger.info("canal de entrada Telegram encerrado")
        finally:
            await self._shutdown_pending_tasks()

    async def _poll_loop(self) -> None:
        offset = self._state.consumed + 1
        while True:
            if (self.home / DRAIN_MARKER).exists():
                logger.info("canal de entrada: drenagem solicitada, encerrando")
                break
            try:
                raw_updates = await self._channel.get_updates(
                    offset, poll_seconds=int(max(self._poll_interval * 10, 30))
                )
            except TelegramError as exc:
                logger.warning("falha ao buscar updates: %s", exc)
                await asyncio.sleep(self._poll_interval)
                continue
            for raw in raw_updates:
                update = _parse_update(raw)
                if update is None:
                    continue
                if update.update_id >= offset:
                    offset = update.update_id + 1
                task = asyncio.create_task(self._dispatch(update))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            if offset - 1 > self._state.consumed:
                self._state.consumed = offset - 1
                self._state.persist(self.home)

    # --- webhook (transporte alternativo ao long-poll) ---

    def authorize_webhook(self, header_token: str | None) -> bool:
        """Autoriza a entrega comparando o secret em tempo constante.

        Fail-closed: sem segredo salvo no cofre ou header ausente a entrega é
        recusada — o header nunca vaza pelo tempo da comparação.
        """
        expected = self._webhook_secret_token
        if not expected or not header_token:
            return False
        return compare_digest(header_token.strip(), expected)

    async def accept_webhook(self, raw_body: bytes | str, header_token: str | None) -> None:
        """Valida e agenda o processamento de um ``update`` entregue por webhook.

        Só aceita no modo ``webhook`` e com secret_token conferindo. Updates que
        não descrevem mensagem/callback são acusados e descartados (o mesmo
        recorte do long-poll). O processamento é em task: a entrega acusa rápido
        e a idempotência por ``update_id`` segura retransmissão.
        """
        if self._mode != "webhook":
            raise TelegramError(
                "inbound.mode é 'poll' — webhook recusado (defina webhook no servidor "
                "ou troque o modo)"
            )
        if not self.authorize_webhook(header_token):
            _record_inbound_denial(self.home, "inbound.signature_denied", "token_invalid")
            raise TelegramUnauthorizedError(
                "webhook não autorizado: X-Telegram-Bot-Api-Secret-Token ausente ou divergente"
            )
        try:
            raw: dict[str, Any] = json.loads(raw_body)
        except (TypeError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        update = _parse_update(raw)
        if update is None:
            return
        task = asyncio.create_task(self._dispatch(update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- despacho por conversa ---

    async def _dispatch(self, update: TelegramUpdate) -> None:
        chat_id = update.callback_chat_id or update.chat_id
        user_id = update.user_id
        if chat_id is None:
            return
        authorized = self._inbound_enabled and user_id in self._allowed
        if update.callback_data and update.callback_data.startswith(_PREFIX):
            # O botão fica FORA do lock do chat: o turno que pediu a aprovação
            # segura esse lock enquanto espera a decisão, e o clique que esperasse
            # por ele só chegaria depois do timeout (recusa).
            # O teclado inline fica visível a todos no chat (grupos): o botão
            # passa pela mesma allowlist que a mensagem, antes de decidir.
            if not authorized:
                if self._inbound_enabled:
                    _record_inbound_denial(self.home, "inbound.sender_denied", "sender_not_allowed")
                if update.callback_query_id is not None:
                    await self._channel.answer_callback(update.callback_query_id, "Não autorizado.")
                return
            await self._handle_callback(update)
            return
        lock = self._chat_locks.setdefault(str(chat_id), asyncio.Lock())
        async with lock:
            if not authorized:
                if self._inbound_enabled:
                    _record_inbound_denial(self.home, "inbound.sender_denied", "sender_not_allowed")
                return
            text = update.text or ""
            if not text.strip():
                return
            if update.message_id:
                await self._process_message(update)

    # --- comandos ---

    async def _process_message(self, update: TelegramUpdate) -> None:
        chat_id = update.chat_id
        text = (update.text or "").strip()
        if chat_id is None:
            return
        if text == "/start":
            await self._channel.send_text(chat_id, self._CMD_HELP)
            return
        if text == "/status":
            await self._channel.send_text(chat_id, "Canal de entrada ativo.")
            return
        await self._dispatch_agent(update)

    # --- agente ---

    async def _dispatch_agent(self, update: TelegramUpdate) -> None:
        chat_id = update.chat_id
        if chat_id is None or update.update_id is None:
            return
        conversation_id = f"telegram:{chat_id}"
        stop_typing = asyncio.Event()
        typing_task = asyncio.create_task(self._typing_loop(chat_id, stop_typing))
        try:
            envelope = self._build_envelope(conversation_id, update.text or "", update.update_id)
            text, error = await self._stream_turn(
                envelope, chat_id, conversation_id, requester=update
            )
        finally:
            stop_typing.set()
            await complete_cleanup(
                lambda: cancel_owned_task(typing_task), task_name="telegram-typing-close"
            )
        final = text or error or "Sem resposta."
        await self._send_chunked(chat_id, final)

    def _build_envelope(self, conversation_id: str, text: str, update_id: int) -> Any:
        from kairos_integration.interaction_contract import InteractionEnvelope

        content = self._augment(text)
        return InteractionEnvelope(
            conversation_id=conversation_id,
            source="telegram",
            content=content,
            idempotency_key=f"telegram:{update_id}",
            web_search=True,
            tools=True,
        )

    def _augment(self, text: str) -> str:
        """Prefixa o turno atual com experiências ativas (ligado por padrão).

        Desligue com ``telegram.inbound.experiences: false``. A injeção é local
        ao turno que está chegando — nunca altera o system prompt de uma
        conversa já em andamento (Lei 1 de `kairos_integration.surfaces`).
        """
        if not self._experiences or not text.strip():
            return text
        from kairos_memory import build_experience_context

        context = build_experience_context(text, self.home)
        return f"{context}\n\n{text}" if context else text

    @staticmethod
    def _event_kind(event: Any) -> str | None:
        kind = getattr(event, "kind", None)
        if isinstance(kind, str):
            return kind
        value = getattr(kind, "value", None)
        return value if isinstance(value, str) else None

    async def _stream_turn(
        self,
        envelope: Any,
        chat_id: int,
        conversation_id: str,
        *,
        requester: TelegramUpdate,
    ) -> tuple[str | None, str | None]:
        accumulated: list[str] = []
        opened: list[str] = []
        try:
            async for event in self._router.stream(envelope):
                kind = self._event_kind(event)
                if kind == "delta":
                    accumulated.append(getattr(event, "text", "") or "")
                elif kind == "turn_end":
                    break
                elif kind == "tool_approval_request":
                    await self._handle_approval_event(
                        chat_id, conversation_id, event, requester, opened
                    )
                elif kind == "turn_error":
                    return None, getattr(event, "error", "falha desconhecida")
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001
            return None, f"falha ao executar: {exc}"
        finally:
            # O Future do serviço não sobrevive ao turno; o vínculo também não.
            for approval_id in opened:
                self._approval_owners.pop(approval_id, None)
        text = "".join(accumulated).strip()
        return (text or None), None

    async def _handle_approval_event(
        self,
        chat_id: int,
        conversation_id: str,
        event: Any,
        requester: TelegramUpdate,
        opened: list[str],
    ) -> None:
        approval_id = getattr(event, "tool_approval_id", None)
        tool_call = getattr(event, "tool_call", None)
        if not approval_id or tool_call is None or requester.user_id is None:
            return
        # Registra antes de mostrar o teclado (o clique pode chegar antes do
        # retorno do sendMessage) e entra em ``opened`` no mesmo passo: se o envio
        # falhar ou for cancelado, o ``finally`` do turno ainda remove o vínculo.
        self._approval_owners[approval_id] = (conversation_id, requester.user_id)
        opened.append(approval_id)
        tool_name = getattr(tool_call, "name", "?")
        args = getattr(tool_call, "arguments", "")
        preview = args[:200] if isinstance(args, str) else ""
        who = requester.user_name or "quem fez o pedido"
        text = (
            f"Aprovacao necessaria\nFerramenta: {tool_name}\nArgumentos: {preview}\n"
            f"Somente {who} pode decidir."
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "Aprovar", "callback_data": f"{_PREFIX}{approval_id}:allow"},
                    {"text": "Negar", "callback_data": f"{_PREFIX}{approval_id}:deny"},
                ]
            ]
        }
        await self._channel.send_text(chat_id, text, reply_markup=markup)

    async def _handle_callback(self, update: TelegramUpdate) -> None:
        data = update.callback_data or ""
        parts = data.split(":", 2)
        if len(parts) != 3 or update.callback_query_id is None:
            return
        _, approval_id, decision = parts
        if decision not in {"allow", "deny"}:
            return
        conversation_id = f"telegram:{update.callback_chat_id}"
        # Fail closed: sem vínculo conhecido (reinício, outro chat, já decidida,
        # expirada) o botão não decide nada.
        owner = self._approval_owners.get(approval_id)
        if owner is None or owner[0] != conversation_id:
            await self._channel.answer_callback(
                update.callback_query_id, "Aprovação expirada ou desconhecida."
            )
            return
        if owner[1] != update.user_id:
            _record_inbound_denial(
                self.home, "inbound.sender_denied", "approval_requester_mismatch"
            )
            await self._channel.answer_callback(
                update.callback_query_id, "Somente quem fez o pedido pode decidir."
            )
            return
        # Consome o vínculo antes de decidir: um segundo clique não decide de novo.
        del self._approval_owners[approval_id]
        try:
            self._router.decide_tool_approval(
                approval_id=approval_id,
                session_id=conversation_id,
                decision=decision,
            )
        except Exception as exc:  # noqa: BLE001
            await self._channel.answer_callback(update.callback_query_id, str(exc)[:200])
            return
        label = "Aprovado" if decision == "allow" else "Negado"
        await self._channel.answer_callback(update.callback_query_id, label)

    # --- typing indicator ---

    async def _typing_loop(self, chat_id: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self._channel.send_typing(chat_id)
            try:
                await asyncio.wait_for(stop.wait(), timeout=_TYPING_INTERVAL)
            except TimeoutError:
                pass

    # --- envio final ---

    async def _send_chunked(self, chat_id: int, text: str) -> None:
        for i, chunk in enumerate(_chunk_text(text)):
            if i >= 10:
                await self._channel.send_text(
                    chat_id, "Saida longa — consulte o painel para o resultado completo."
                )
                break
            await self._channel.send_text(chat_id, chunk)


# ---------------------------------------------------------------------------
# Helpers públicos (CLI e composição)


def stop_telegram_inbound(home: Path, reason: str = "manual") -> Path:
    """Marca o canal de entrada para drenagem, usando o mesmo marcador do gateway."""
    from kairos_gateway.service import write_drain_request

    return write_drain_request(home, reason)


def build_telegram_inbound(home: Path, *, router: Any = None) -> TelegramInbound:
    """Monta o canal de entrada usando o ``InteractionRouter`` padrão."""
    if router is None:
        from kairos_integration.composition import build_interaction_router

        router = build_interaction_router(home)
    return TelegramInbound(home, router)


def _record_inbound_denial(home: Path, code: str, reason: str) -> None:
    """Recusa de entrega/remetente no diário de segurança; nunca levanta.

    O remetente não é registrado — só o canal e o motivo do catálogo.
    """
    from kairos_security.events import emit_security_event

    emit_security_event(
        code, result="denied", reason=reason, target_ref="channel:telegram", home=home
    )
