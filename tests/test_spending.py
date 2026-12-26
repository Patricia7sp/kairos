"""O teto de gastos barra o que é cobrado por uso, e só isso."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from kairos_integration import build_interaction_service, composition
from kairos_integration.interaction_contract import (
    InteractionCost,
    InteractionEnvelope,
    InteractionServiceError,
)
from kairos_integration.interaction_service import _combined_cost
from kairos_integration.spending import SpendingGuard, is_metered
from kairos_providers import (
    CatalogOrigin,
    ModelCatalog,
    ModelPrice,
    ProviderEvent,
    ProviderModelRef,
    TokenUsage,
)
from kairos_providers.adapter_contract import (
    AdapterRequest,
    CanonicalMessage,
    ContentPart,
    ProviderError,
    ProviderErrorKind,
)
from kairos_providers.adapters.openrouter import OpenRouterAdapter
from kairos_providers.contracts import CatalogModel, ModelCapabilities
from kairos_providers.gateway import ProviderBillingMetadata
from kairos_state.spending import (
    SpendingLimitReached,
    SpendingPolicy,
    SpendingPolicyError,
    SpendingStore,
)

PAID = ProviderModelRef("openrouter", "acme/pago")
PRICE = ModelPrice(Decimal("0.001"), Decimal("0.002"), Decimal(0))
REQUEST = AdapterRequest(
    PAID, (CanonicalMessage("user", (ContentPart("text", "uma pergunta qualquer"),)),)
)


def spend(store, amount):
    store.close_call(store.open_call("openrouter", "acme/pago", "web"), amount, "actual")


class Clock:
    def __init__(self, text):
        self.set(text)

    def set(self, text):
        self.now = datetime.fromisoformat(text).replace(tzinfo=ZoneInfo("America/Sao_Paulo"))

    def __call__(self):
        return self.now.timestamp()


# --- totais e tetos ---


def test_day_and_month_turn_over_in_the_persons_time_zone(tmp_path):
    clock = Clock("2026-01-31T23:50:00")
    store = SpendingStore(tmp_path, clock=clock)
    store.save_policy(SpendingPolicy(1.0, 1.5, time_zone="America/Sao_Paulo"))
    spend(store, 1.0)
    with pytest.raises(SpendingLimitReached) as day:
        store.open_call("openrouter", "acme/pago", "web")
    assert (day.value.period, day.value.spent, day.value.limit) == ("day", 1.0, 1.0)
    clock.set("2026-02-01T00:10:00")
    report = store.report()
    assert report.today.spent_usd == report.month.spent_usd == 0
    spend(store, 0.9)
    clock.set("2026-02-02T09:00:00")
    spend(store, 0.7)
    with pytest.raises(SpendingLimitReached) as month:
        store.open_call("openrouter", "acme/pago", "web")
    assert month.value.period == "month"


@pytest.mark.parametrize(
    ("limit", "spent", "state"),
    [(1.0, 0.79, "ok"), (1.0, 0.8, "warning"), (1.0, 1.0, "reached"), (None, 50, "unlimited")],
)
def test_state_warns_before_blocking(tmp_path, limit, spent, state):
    store = SpendingStore(tmp_path)
    store.save_policy(SpendingPolicy(limit, None))
    spend(store, spent)
    assert store.report().today.state == state


def test_zero_blocks_every_paid_call(tmp_path):
    store = SpendingStore(tmp_path)
    store.save_policy(SpendingPolicy(0, None))
    with pytest.raises(SpendingLimitReached):
        store.open_call("openrouter", "acme/pago", "web")


@pytest.mark.parametrize(
    "fields",
    [
        {"daily_usd": -1},
        {"daily_usd": float("nan")},
        {"monthly_usd": float("inf")},
        {"daily_usd": True},
        {"monthly_usd": "10"},
        {"time_zone": "Marte/Base"},
        {"time_zone": "../../etc/passwd"},
        {"unpriced_providers": frozenset({"a\nb"})},
    ],
)
def test_policy_refuses_values_that_would_disable_the_limit(fields):
    with pytest.raises(SpendingPolicyError):
        SpendingPolicy(**fields)


# --- o que é cobrado ---


@pytest.mark.parametrize(
    ("ref", "price", "mode", "metered"),
    [
        (ProviderModelRef("chatgpt", "gpt"), ModelPrice(), "subscription", False),
        (ProviderModelRef("ollama", "llama"), ModelPrice(), "local", False),
        (ProviderModelRef("openrouter", "a/b:free"), ModelPrice(), "api_key", False),
        (ProviderModelRef("openrouter", "openrouter/free"), ModelPrice(), "api_key", False),
        (ProviderModelRef("openrouter", "a/b:free"), PRICE, "api_key", True),
        (PAID, ModelPrice(Decimal(0), Decimal(0), Decimal(0)), "api_key", False),
        (PAID, ModelPrice(Decimal(0), Decimal(0)), "api_key", True),
        (ProviderModelRef("anthropic", "claude"), ModelPrice(), "api_key", True),
        (ProviderModelRef("custom", "x:free"), ModelPrice(), "api_key", True),
    ],
)
def test_only_calls_billed_by_use_are_metered(ref, price, mode, metered):
    assert is_metered(ref, price, mode) is metered


def test_unpriced_provider_needs_the_persons_release(tmp_path):
    store = SpendingStore(tmp_path)
    guard = SpendingGuard(store)
    ref = ProviderModelRef("anthropic", "claude")
    with pytest.raises(InteractionServiceError) as refused:
        guard.open(ref, ModelPrice(), "api_key", "web")
    assert refused.value.error_kind == "spending_unpriced"
    store.save_policy(SpendingPolicy(unpriced_providers=frozenset({"anthropic"})))
    call = guard.open(ref, ModelPrice(), "api_key", "web")
    guard.close(call, TokenUsage(10, 5), request=REQUEST, output="oi", refused=False)
    assert store.report().month.unknown_calls == 1


@pytest.mark.parametrize(
    ("usage", "output", "refused", "calls", "amount"),
    [
        (TokenUsage(100, 50, cost_usd=0.07), "oi", False, 1, 0.07),
        (TokenUsage(100, 50), "oi", False, 1, 0.2),
        (None, "", True, 0, None),
    ],
)
def test_call_closes_with_the_best_known_value(  # noqa: PLR0917 - uma coluna por dado do caso
    tmp_path, usage, output, refused, calls, amount
):
    guard = SpendingGuard(SpendingStore(tmp_path))
    call = guard.open(PAID, PRICE, "api_key", "web")
    guard.close(call, usage, request=REQUEST, output=output, refused=refused)
    with closing(sqlite3.connect(tmp_path / "spend.db")) as db:
        rows = db.execute("SELECT amount_usd FROM calls").fetchall()
    assert len(rows) == calls
    if calls:
        assert rows[0][0] == pytest.approx(amount)


def test_interrupted_answer_still_counts(tmp_path):
    store = SpendingStore(tmp_path)
    guard = SpendingGuard(store)
    call = guard.open(PAID, PRICE, "api_key", "web")
    guard.close(call, None, request=REQUEST, output="palavra " * 300, refused=False)
    assert store.report().today.spent_usd > 0


def test_free_model_that_charged_anyway_is_recorded(tmp_path):
    store = SpendingStore(tmp_path)
    guard = SpendingGuard(store)
    free = ProviderModelRef("openrouter", "a/b:free")
    call = guard.open(free, ModelPrice(), "api_key", "web")
    guard.close(call, TokenUsage(1, 1, cost_usd=0.3), request=REQUEST, output="", refused=False)
    assert store.report().today.spent_usd == 0.3


def test_charge_the_disk_refused_is_saved_before_the_next_paid_call(tmp_path, monkeypatch):
    store = SpendingStore(tmp_path)
    store.save_policy(SpendingPolicy(daily_usd=0.5))
    guard = SpendingGuard(store)
    call = guard.open(PAID, PRICE, "api_key", "web")
    with monkeypatch.context() as broken:
        broken.setattr(store, "_connect", lambda: (_ for _ in ()).throw(sqlite3.OperationalError()))
        guard.close(call, TokenUsage(1, 1, cost_usd=0.6), request=REQUEST, output="", refused=False)
        with pytest.raises(InteractionServiceError) as unavailable:
            guard.open(PAID, PRICE, "api_key", "web")
    assert unavailable.value.error_kind == "spending_unavailable"
    # Outro serviço do mesmo processo também espera o valor, e então o teto vale.
    with pytest.raises(InteractionServiceError) as reached:
        SpendingGuard(SpendingStore(tmp_path)).open(PAID, PRICE, "api_key", "cron")
    assert reached.value.error_kind == "spending_limit"
    assert store.report().today.spent_usd == 0.6


def test_call_left_open_by_a_crash_is_reported_as_unknown(tmp_path):
    now = [1_800_000_000.0]
    store = SpendingStore(tmp_path, clock=lambda: now[0])
    store.open_call("openrouter", "acme/pago", "web")
    assert store.report().month.unknown_calls == 0
    now[0] += 2 * 3600
    assert store.report().month.unknown_calls == 1


@pytest.mark.parametrize(
    ("costs", "actual", "estimated"),
    [
        ([{"actual_usd": 0.4}, {"actual_usd": 0.1}], 0.5, None),
        ([{"actual_usd": 0.4}, {"estimated_usd": 0.3}], None, 0.7),
        ([{"actual_usd": 0.4}, {}], None, None),
    ],
)
def test_turn_total_covers_every_round(costs, actual, estimated):
    total = _combined_cost([InteractionCost(**cost) for cost in costs])
    assert total.actual_usd == (None if actual is None else pytest.approx(actual))
    assert total.estimated_usd == (None if estimated is None else pytest.approx(estimated))


def test_unreadable_record_blocks_paid_calls_only(tmp_path):
    (tmp_path / "spend.db").write_bytes(b"isto nao e um banco" * 100)
    guard = SpendingGuard(SpendingStore(tmp_path))
    with pytest.raises(InteractionServiceError) as refused:
        guard.open(PAID, PRICE, "api_key", "web")
    assert refused.value.error_kind == "spending_unavailable"
    assert guard.open(ProviderModelRef("chatgpt", "gpt"), ModelPrice(), "subscription", "web")


# --- o turno de verdade ---


class Adapter:
    def __init__(self, attempts):
        self.attempts = attempts
        self.calls = 0

    async def stream(self, _request):
        self.calls += 1
        for event in self.attempts[min(self.calls, len(self.attempts)) - 1]:
            if isinstance(event, BaseException):
                raise event
            yield event


class Gateway:
    def __init__(self, adapter, mode="api_key"):
        self.adapter, self.mode = adapter, mode
        self.catalog = ModelCatalog()
        capabilities = ModelCapabilities(chat=True, streaming=True, tools=True)
        self.catalog.merge(
            [CatalogModel(PAID, "Pago", capabilities, price=PRICE)], origin=CatalogOrigin.DYNAMIC
        )

    def prepare(self, ref):
        return SimpleNamespace(
            ref=ref,
            price=PRICE,
            cost_source="catalog",
            credential_id=None,
            pricing_version=None,
            billing=ProviderBillingMetadata(ref.provider, "", self.mode),
            create_adapter=lambda: self.adapter,
        )

    async def aclose(self):
        pass


def answer(cost):
    return [
        ProviderEvent(kind="text_delta", text="olá"),
        ProviderEvent(kind="usage", usage=TokenUsage(10, 5, cost_usd=cost)),
        ProviderEvent(kind="finish", finish_reason="stop"),
    ]


def run_turns(home, monkeypatch, gateway, turns, source="web"):
    (home / "config.yaml").write_text("provider: openrouter\nmodel: acme/pago\n", encoding="utf-8")
    monkeypatch.setattr(composition, "build_provider_gateway", lambda _home: gateway)
    service = build_interaction_service(home)

    async def run():
        try:
            return [
                [
                    event
                    async for event in service.stream(
                        InteractionEnvelope(conversation_id="conversa", content="oi", source=source)
                    )
                ]
                for _ in range(turns)
            ]
        finally:
            await service.aclose()

    return asyncio.run(run())


@pytest.mark.parametrize("source", ["web", "cron", "telegram"])
def test_limit_stops_the_next_paid_turn_before_the_provider(tmp_path, monkeypatch, source):
    adapter = Adapter([answer(1.0)])
    first, second = run_turns(tmp_path, monkeypatch, Gateway(adapter), 2, source)
    assert first[-1].kind == "turn_end"
    assert second[-1].kind == "turn_error"
    assert second[-1].error_kind == "spending_limit"
    assert "US$ 1,00 de US$ 1,00" in second[-1].error
    assert adapter.calls == 1
    with closing(sqlite3.connect(tmp_path / "state.db")) as db:
        row = db.execute(
            "SELECT api_call_count, actual_cost_usd, cost_status FROM session_model_usage"
        ).fetchall()
    assert row == [(1, 1.0, "actual")]


def test_subscription_keeps_working_after_the_limit(tmp_path, monkeypatch):
    spend(SpendingStore(tmp_path), 5.0)
    adapter = Adapter([answer(None)])
    (events,) = run_turns(tmp_path, monkeypatch, Gateway(adapter, "subscription"), 1)
    assert events[-1].kind == "turn_end"
    assert SpendingStore(tmp_path).report().today.spent_usd == 5.0


def test_deleting_the_conversation_does_not_refund(tmp_path, monkeypatch):
    run_turns(tmp_path, monkeypatch, Gateway(Adapter([answer(0.4)])), 1)
    with closing(sqlite3.connect(tmp_path / "state.db")) as db, db:
        db.execute("DELETE FROM session_model_usage")
    assert SpendingStore(tmp_path).report().today.spent_usd == 0.4


def test_refused_attempt_is_free_and_the_retry_is_charged(tmp_path, monkeypatch):
    refusal = ProviderError(ProviderErrorKind.RATE_LIMIT, retryable=True)
    adapter = Adapter([[refusal], answer(0.4)])
    (events,) = run_turns(tmp_path, monkeypatch, Gateway(adapter), 1)
    assert events[-1].kind == "turn_end"
    assert adapter.calls == 2
    with closing(sqlite3.connect(tmp_path / "spend.db")) as db:
        assert db.execute("SELECT amount_usd, basis FROM calls").fetchall() == [(0.4, "actual")]


# --- o valor informado pelo OpenRouter ---


@pytest.mark.parametrize(
    ("usage", "cost"),
    [
        ({"cost": 0.95}, 0.95),
        ({"cost": 0}, 0.0),
        ({}, None),
        ({"cost": -1}, None),
        ({"cost": "0.95"}, None),
        ({"cost": 0.1, "is_byok": True, "cost_details": {"upstream_inference_cost": 2}}, 2.1),
        ({"cost": 0.1, "is_byok": True}, None),
    ],
)
def test_openrouter_reports_what_it_charged(usage, cost):
    lines = [
        {"choices": [{"delta": {"content": "oi"}, "finish_reason": "stop"}]},
        {"usage": {"prompt_tokens": 3, "completion_tokens": 1, **usage}},
    ]
    body = "".join(f"data: {json.dumps(line)}\n\n" for line in lines) + "data: [DONE]\n\n"

    async def read():
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(
                200, headers={"content-type": "text/event-stream"}, text=body
            )
        )
        async with httpx.AsyncClient(transport=transport) as http:
            return [event async for event in OpenRouterAdapter(http, "chave").stream(REQUEST)]

    (reported,) = [event.usage for event in asyncio.run(read()) if event.kind == "usage"]
    assert reported.cost_usd == (None if cost is None else pytest.approx(cost))


# --- API ---


@pytest.fixture
def client(tmp_path, monkeypatch, app_state_patcher):
    from kairos_web import server

    monkeypatch.setenv("KAIROS_HOME", str(tmp_path))
    app_state_patcher.set(server.app.state, "kairos_home", tmp_path)
    web = TestClient(server.app)
    web.headers[server.TOKEN_HEADER] = server.SESSION_TOKEN
    return web


BODY = {
    "daily_usd": 2,
    "monthly_usd": None,
    "unpriced_providers": ["anthropic"],
    "time_zone": "America/Sao_Paulo",
}


def test_api_shows_totals_and_saves_limits(client, tmp_path):
    spend(SpendingStore(tmp_path), 0.9)
    before = client.get("/api/spending").json()
    assert before["today"] == {
        "spent_usd": 0.9,
        "limit_usd": 1.0,
        "unknown_calls": 0,
        "state": "warning",
    }
    assert before["providers"] == [{"provider": "openrouter", "spent_usd": 0.9}]
    saved = client.put("/api/spending", json=BODY).json()
    assert (saved["today"]["limit_usd"], saved["month"]["limit_usd"]) == (2, None)
    assert {"id": "anthropic", "name": "Anthropic", "allowed": True} in saved["unpriced"]
    assert not {"chatgpt", "ollama", "openrouter"} & {item["id"] for item in saved["unpriced"]}


def test_api_refuses_invalid_input_and_missing_token(client):
    from kairos_web import server

    assert TestClient(server.app).get("/api/spending").status_code == 401
    for body in ({}, [1], {**BODY, "daily_usd": -1}, {**BODY, "unpriced_providers": "x"}):
        assert client.put("/api/spending", json=body).status_code == 422
    assert client.get("/api/spending").json()["today"]["limit_usd"] == 1.0


def test_api_says_when_the_record_is_unreadable(client, tmp_path):
    (tmp_path / "spend.db").write_bytes(b"isto nao e um banco" * 100)
    assert client.get("/api/spending").status_code == 503
