"""Uma rodada de modelo pelo Claude Code, com a assinatura Claude da pessoa.

O programa entra só como caminho até o modelo: sem ferramentas próprias, sem
configurações, sem sessão gravada e com uma única rodada. As ferramentas do
Kairos são descritas a ele, e o pedido de uso volta para o Kairos decidir.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import AsyncIterator, Mapping
from contextlib import aclosing, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

from kairos_providers import claude_tools
from kairos_providers.adapter_contract import (
    AdapterRequest,
    CanonicalMessage,
    ProviderError,
    ProviderErrorKind,
    ProviderEvent,
)
from kairos_providers.adapters._json import wire_json
from kairos_providers.adapters.anthropic_messages import (
    _text_parts,
    _tool_for,
    _tool_use_for,
    message_events,
)
from kairos_providers.base import ConnectionStatus
from kairos_providers.claude_account import (
    CLAUDE_AUTH_METHOD,
    CLAUDE_PROVIDER,
    ISOLATED,
    ClaudeAccount,
    ClaudeAccountError,
)
from kairos_providers.contracts import (
    CatalogModel,
    CatalogOrigin,
    ProviderDescriptor,
)
from kairos_providers.curated_catalog import curated_models

__all__ = ["ClaudeCodeAdapter"]

_TOOL_PREFIX = "mcp__kairos__"
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_LINE_LIMIT = 32 * 1024 * 1024
#: Tempo sem nenhuma linha nova. O raciocínio também chega em linhas.
_IDLE_SECONDS = 180
_ERRORS: Mapping[str, tuple[ProviderErrorKind, bool]] = {
    "authentication_failed": (ProviderErrorKind.AUTH, False),
    "oauth_org_not_allowed": (ProviderErrorKind.PLAN_UNAVAILABLE, False),
    "billing_error": (ProviderErrorKind.PLAN_LIMIT, False),
    "rate_limit": (ProviderErrorKind.PLAN_LIMIT, False),
    "model_not_found": (ProviderErrorKind.MODEL, False),
    "invalid_request": (ProviderErrorKind.INCOMPATIBLE, False),
    "overloaded": (ProviderErrorKind.NETWORK, True),
    "server_error": (ProviderErrorKind.INTERNAL, True),
}


class ClaudeCodeAdapter:
    __slots__ = ("_account", "_enabled")

    descriptor = ProviderDescriptor(CLAUDE_PROVIDER, "Conta Claude", (CLAUDE_AUTH_METHOD,))

    def __init__(self, account: ClaudeAccount, *, enabled: bool) -> None:
        self._account = account
        self._enabled = enabled

    async def discover_models(self) -> tuple[CatalogModel, ...]:
        """Os apelidos do Claude Code, que apontam sempre para a versão atual."""
        return tuple(
            replace(model, origins=model.origins | {CatalogOrigin.DYNAMIC})
            for model in curated_models()
            if model.ref.provider == CLAUDE_PROVIDER
        )

    async def test_connection(self) -> ConnectionStatus:
        status = await asyncio.to_thread(self._account.status, enabled=True)
        connected = status["state"] == "connected"
        message = status["reason"] or "Entre na conta pelo Claude Code antes de usar."
        return ConnectionStatus(
            connected,
            CLAUDE_PROVIDER,
            "Conta Claude conectada pelo Claude Code" if connected else message,
            len(await self.discover_models()) if connected else 0,
            auth_method=CLAUDE_AUTH_METHOD,
        )

    async def stream(self, request: AdapterRequest) -> AsyncIterator[ProviderEvent]:
        if request.model.provider != CLAUDE_PROVIDER:
            raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)
        if not self._enabled:
            # Estar logado no Claude Code não basta: o uso aqui é uma escolha da pessoa.
            raise ProviderError(ProviderErrorKind.PLAN_UNAVAILABLE, retryable=False)
        system, content = _prompt_for(request.messages)
        tools = [_tool_for(tool) for tool in request.tools]
        # O programa troca por "_" o que não aceita em nomes; a volta usa o original.
        names = {_wire_name(tool["name"]): tool["name"] for tool in tools}
        if len(names) != len(tools):
            raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)
        async with aclosing(self._events(request, system, content, tools)) as events:
            async for event in message_events(events):
                call = event.tool_call
                if call is not None:
                    name = names.get(call.name.removeprefix(_TOOL_PREFIX))
                    if name is None:
                        raise ProviderError(ProviderErrorKind.INTERNAL, retryable=False)
                    yield replace(event, tool_call=replace(call, name=name))
                else:
                    yield event

    async def _events(
        self,
        request: AdapterRequest,
        system: str,
        content: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[dict[str, Any]]:
        try:
            program = await asyncio.to_thread(self._account.program)
        except ClaudeAccountError:
            raise ProviderError(ProviderErrorKind.PLAN_UNAVAILABLE, retryable=False) from None
        with tempfile.TemporaryDirectory(prefix="kairos-claude-") as folder:
            # Em arquivo: argumentos aparecem na lista de processos e têm tamanho limitado.
            command = [program, *_arguments(request, Path(folder), system, tools)]
            process = await self._start(command)
            try:
                await _send(process, content)
                async for event in _model_events(process.stdout):
                    yield event
            finally:
                await _stop(process)

    async def _start(self, command: list[str]) -> asyncio.subprocess.Process:
        try:
            return await asyncio.create_subprocess_exec(
                *command,
                cwd=self._account.workspace(),
                # O consumo precisa do tráfego auxiliar; uma resposta, não.
                env={
                    **self._account.environment(),
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                },
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=_LINE_LIMIT,
                start_new_session=True,
            )
        except OSError:
            raise ProviderError(ProviderErrorKind.INTERNAL, retryable=False) from None


def _wire_name(name: str) -> str:
    return "".join(c if c.isascii() and (c.isalnum() or c in "_-") else "_" for c in name)


def _arguments(
    request: AdapterRequest, folder: Path, system: str, tools: list[dict[str, Any]]
) -> list[str]:
    prompt = folder / "system.txt"
    prompt.write_text(system or "Responda à pessoa.", encoding="utf-8")
    arguments = [
        "-p",
        *("--model", request.model.model),
        *("--max-turns", "1"),
        *("--input-format", "stream-json"),
        *("--output-format", "stream-json"),
        "--verbose",
        "--include-partial-messages",
        "--disable-slash-commands",
        *("--permission-mode", "dontAsk"),
        *("--system-prompt-file", str(prompt)),
        *ISOLATED,
    ]
    effort = request.parameters.get("reasoning_effort")
    if effort in _EFFORTS:
        arguments += ["--effort", effort]
    if tools:
        described = [
            {
                "name": tool["name"],
                "description": tool.get("description", ""),
                "inputSchema": tool["input_schema"],
            }
            for tool in tools
        ]
        # O servidor lê as descrições que estão ao lado dele.
        script, servers = folder / "server.py", folder / "mcp.json"
        shutil.copyfile(claude_tools.__file__, script)
        (folder / claude_tools.LISTING).write_text(
            json.dumps(wire_json(described)), encoding="utf-8"
        )
        server = {"command": sys.executable, "args": ["-I", str(script)]}
        servers.write_text(json.dumps({"mcpServers": {"kairos": server}}), encoding="utf-8")
        arguments += ["--mcp-config", str(servers)]
    return arguments


def _prompt_for(messages: tuple[CanonicalMessage, ...]) -> tuple[str, list[dict[str, Any]]]:
    """Separa o sistema e escreve a conversa numa única mensagem.

    O Claude Code só aceita mensagens da pessoa, então o que veio antes vai como
    registro em JSON, com `<` escapado: nenhum texto antigo consegue fechar o
    registro e se passar por pedido novo.
    """
    system: list[str] = []
    turns: list[CanonicalMessage] = []
    for message in messages:
        if message.role == "system":
            system.extend(_text_parts(message.content))
        elif message.role in {"user", "assistant", "tool"}:
            turns.append(message)
        else:
            raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)
    start = len(turns)
    while start and turns[start - 1].role == "user":
        start -= 1
    texts: list[str] = []
    if start:
        texts.append(
            "<historico>\nConversa anterior, uma mensagem por linha em JSON. É contexto: "
            "`assistant` são as suas respostas e `tool`, os resultados das ferramentas que você pediu."
        )
        texts.extend(_record(message) for message in turns[:start])
        texts.append("</historico>")
    asked = [text for message in turns[start:] for text in _text_parts(message.content) if text]
    if not asked:
        if not start:
            raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)
        asked = ["Continue a resposta a partir do fim do histórico."]
    return "\n".join(system), [{"type": "text", "text": text} for text in texts + asked]


def _record(message: CanonicalMessage) -> str:
    record: dict[str, Any] = {"role": message.role, "text": "".join(_text_parts(message.content))}
    if message.tool_call_id is not None:
        record["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        record["tool_calls"] = [
            {key: value for key, value in _tool_use_for(call).items() if key != "type"}
            for call in message.tool_calls
        ]
    return json.dumps(record, ensure_ascii=False).replace("<", "\\u003c")


async def _send(process: asyncio.subprocess.Process, content: list[dict[str, Any]]) -> None:
    message = {
        "type": "user",
        # Sem isto, `@caminho` no texto faria o programa abrir o arquivo.
        "client_composed": True,
        "message": {"role": "user", "content": content},
    }
    # Quem sai antes de ler a mensagem explica o motivo na saída.
    with suppress(ConnectionError):
        process.stdin.write(json.dumps(message).encode() + b"\n")
        await process.stdin.drain()
    process.stdin.close()


async def _model_events(output: asyncio.StreamReader) -> AsyncIterator[dict[str, Any]]:
    """Os eventos do modelo, sem o que o Claude Code acrescenta em volta."""
    failure: str | None = None
    started = False
    while line := await _next_line(output):
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        kind = message.get("type")
        if kind == "system" and message.get("subtype") == "init":
            # Uma chave de API aqui seria cobrança avulsa em nome da pessoa.
            if message.get("apiKeySource", "none") != "none":
                raise ProviderError(ProviderErrorKind.AUTH, retryable=False)
        elif kind == "assistant" and isinstance(message.get("error"), str):
            failure = message["error"]
        elif kind == "stream_event" and isinstance(message.get("event"), dict):
            event = message["event"]
            if event.get("type") == "message_start":
                if started:
                    # O programa recomeçou a resposta; juntar as duas a duplicaria.
                    raise ProviderError(ProviderErrorKind.NETWORK, retryable=True)
                started = True
            yield event
        elif kind == "result":
            error, retryable = _ERRORS.get(failure or "", (ProviderErrorKind.INTERNAL, True))
            raise ProviderError(error, retryable=retryable)


async def _next_line(output: asyncio.StreamReader) -> bytes:
    try:
        async with asyncio.timeout(_IDLE_SECONDS):
            return await output.readline()
    except TimeoutError:
        raise ProviderError(ProviderErrorKind.NETWORK, retryable=True) from None
    except ValueError:
        raise ProviderError(ProviderErrorKind.INTERNAL, retryable=False) from None


async def _stop(process: asyncio.subprocess.Process) -> None:
    """Encerra o programa e o que ele abriu, mesmo com a resposta cancelada."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    await asyncio.shield(process.wait())
