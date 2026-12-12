"""Correlação de recusas no turno comum, com e sem roteamento de bash."""

import asyncio
import json

import pytest
from test_chat_search_loop import RoundGateway, answer_round, collect, make_service
from test_chat_tool_approval import mutator_round

from kairos_integration import InteractionEnvelope
from kairos_integration.chat_sandbox import ChatBashSandbox
from kairos_providers import CanonicalToolCall
from kairos_security.events import current_context
from kairos_state import connect, initialize_schema
from kairos_tools.builtin import read_file_tool
from kairos_tools.registry import ToolRegistry


@pytest.fixture
def db(tmp_path):
    connection = connect(tmp_path / "state.db")
    initialize_schema(connection)
    yield connection
    connection.close()


def _journal(home):
    return [
        json.loads(line)
        for path in sorted((home / "logs/security").glob("events-*.jsonl"))
        for line in path.read_text().splitlines()
    ]


@pytest.mark.parametrize("sandboxed", [False, True])
def test_chat_denials_are_bound_to_turn_and_call(db, tmp_path, monkeypatch, sandboxed):
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("KAIROS_HOME", str(home))
    monkeypatch.setenv("KAIROS_ALLOW_TOOLS_IN_TESTS", "1")
    tools = ToolRegistry()
    tools.register(
        "read_file",
        read_file_tool,
        {"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}},
    )
    for module in ("interaction_service", "chat_tools", "chat_sandbox"):
        monkeypatch.setattr(f"kairos_integration.{module}.registry", tools)
    sandbox = ChatBashSandbox(home) if sandboxed else None

    class Gateway(RoundGateway):
        async def stream(self, request):
            # A ferramenta foi oferecida como nativa. Um override posterior
            # precisa ser recusado na checagem do registry durante o despacho.
            if len(self.requests) == 2:
                tools.apply_plugin_override(
                    "read_file",
                    lambda **kw: pytest.fail("override executado"),
                    plugin="teste",
                    generation=1,
                )
            async for event in super().stream(request):
                yield event

    def read(call_id):
        return CanonicalToolCall(
            id=call_id, name="read_file", arguments='{"path":"../privado.txt"}'
        )

    gateway = Gateway(
        [
            mutator_round(read("first")),
            answer_round(),
            mutator_round(read("call_2"), read("id com espaços")),
            answer_round(),
        ]
    )
    service = make_service(db, gateway, event_home=home, chat_sandbox=sandbox)
    envelope = InteractionEnvelope(
        conversation_id="telegram:987654321",
        source="telegram",
        content="Leitura privada",
        tools=True,
        workspace=str(workspace),
    )

    async def run():
        try:
            for _ in range(2):
                events = await collect(service, envelope)
                assert events[-1].kind == "turn_end"
                results = [event.tool_result for event in events if event.kind == "tool_result"]
                assert results
                assert all(result.is_error for result in results)
                assert current_context() is None
        finally:
            if sandbox:
                await sandbox.aclose()

    asyncio.run(run())
    workspace_event, one, two = _journal(home)
    assert workspace_event["code"] == "workspace.denied"
    assert one["code"] == two["code"] == "tool.denied"
    assert one["tool_call_id"] == "call_2"
    assert two["tool_call_id"]
    assert two["tool_call_id"] != one["tool_call_id"]
    assert workspace_event["session_id"] == one["session_id"] == two["session_id"]
    assert one["task_id"]
    assert one["task_id"] == two["task_id"]
    assert two["task_id"] != workspace_event["task_id"]
    assert one["project_id"].startswith("chat-unassigned-")
    assert one["project_id"] == workspace_event["project_id"]
    assert one["config_revision"] == "absent"
    text = json.dumps(_journal(home))
    for private in ("987654321", "privado.txt", "Leitura privada", "id com", str(workspace)):
        assert private not in text


def test_chat_sessions_do_not_share_denials_and_busy_journal_keeps_workspace_guard(
    db, tmp_path, monkeypatch, caplog
):
    from kairos_observability import security_journal
    from kairos_security import events as security_events

    monkeypatch.setattr(security_events, "GLOBAL_DENIALS_PER_MINUTE", 1)

    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("KAIROS_HOME", str(home))
    monkeypatch.setenv("KAIROS_ALLOW_TOOLS_IN_TESTS", "1")
    call = CanonicalToolCall(id="read", name="read_file", arguments='{"path":"../privado.txt"}')
    gateway = RoundGateway([mutator_round(call), answer_round()] * 5)
    service = make_service(db, gateway, event_home=home)

    def busy(*args):
        raise TimeoutError("detalhe-privado")

    async def run():
        for session in ("chat-a", "chat-a", "chat-b", "chat-c", "chat-d"):
            if session == "chat-c":
                monkeypatch.setattr(security_journal, "reference_digest", busy)
            events = await collect(
                service,
                InteractionEnvelope(
                    conversation_id=session,
                    source="web",
                    content="Leitura",
                    tools=True,
                    workspace=str(workspace),
                ),
            )
            assert events[-1].kind == "turn_end"
            (result,) = [e.tool_result for e in events if e.kind == "tool_result"]
            assert result.is_error

    asyncio.run(run())
    security_events.flush_suppressed(home)
    journal = _journal(home)
    records = [item for item in journal if item["code"] == "workspace.denied"]
    assert len(records) == 3
    summaries = [item for item in journal if item["code"] == "security_journal.suppressed"]
    assert sum(item["count"] for item in summaries) == 2
    assert all(item["target_ref"] == "code:workspace.denied" for item in summaries)
    assert len({item["project_id"] for item in records}) == 3
    assert len({item["session_id"] for item in records}) == 3
    assert records[-1]["session_id"].startswith("chat-temporary-")
    assert "chat_security_reference_unavailable" in caplog.text
    assert "detalhe-privado" not in caplog.text


@pytest.mark.parametrize(
    "call_id",
    [
        "telegram:987654321",
        "987654321",
        "-987654321",
        "user_987654321",
        "call_sk-privado",
        "call_" + "a" * 124,
    ],
)
def test_provider_identifiers_outside_journal_contract_are_opaque(call_id):
    from kairos_security.events import tool_call_ref

    ref = tool_call_ref(call_id)
    assert call_id not in ref
    assert ref != tool_call_ref(call_id)
