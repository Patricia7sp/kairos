"""Identidade, data e Sobre mim: o que chega ao modelo e o que nunca chega."""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from test_chat_search_loop import RoundGateway, answer_round, collect
from test_interaction_skill_catalog import _close, _service, _view
from test_skill_runtime import skill_text, write_skill

from kairos_integration import InteractionEnvelope
from kairos_integration.composition import _identity_builder
from kairos_integration.identity import (
    MAX_ABOUT_ME_CHARS,
    AboutMe,
    AboutMeError,
    about_me_status,
    build_identity_text,
    load_about_me,
    personal_text,
    save_about_me,
)
from kairos_providers import CatalogModel, ProviderModelRef
from kairos_providers.adapter_contract import CanonicalToolCall, ProviderEvent
from kairos_providers.contracts import ModelPrice

PAID = CatalogModel(
    ProviderModelRef("openrouter", "qa/pago"),
    "Pago",
    price=ModelPrice(prompt=0.1, completion=0.1, request=0),
)
FREE = CatalogModel(ProviderModelRef("openrouter", "openrouter/free"), "Gratuito")
UNPRICED = CatalogModel(ProviderModelRef("gemini", "qa/sem-preco"), "Sem preço")
NOW = datetime(2026, 12, 25, 1, 30, tzinfo=UTC)


def text(about=None, *, model=PAID, source="web", zone="America/Sao_Paulo"):
    return build_identity_text(
        now=NOW,
        personal=personal_text(about or AboutMe(), source=source, model=model),
        time_zone=zone,
    )


def test_a_data_segue_o_fuso_de_quem_conversa():
    assert "quinta-feira, 24/12/2026" in text()
    assert "sexta-feira, 25/12/2026" in text(zone="UTC")


@pytest.mark.parametrize(
    ("about", "model", "status"),
    [
        (AboutMe("  "), PAID, "empty"),
        (AboutMe("gosto de listas", enabled=False), PAID, "disabled"),
        (AboutMe("gosto de listas"), None, "model_unknown"),
        (AboutMe("gosto de listas"), FREE, "free_model"),
        (AboutMe("gosto de listas"), UNPRICED, "free_model"),
        (AboutMe("gosto de listas"), PAID, "sent"),
        (AboutMe("gosto de listas", free_models=True), FREE, "sent"),
    ],
)
def test_sobre_mim_so_vai_quando_o_estado_diz_que_vai(about, model, status):
    assert about_me_status(about, model) == status
    assert ("gosto de listas" in text(about, model=model)) is (status == "sent")


@pytest.mark.parametrize("source", ["telegram", "whatsapp", "slack", "webhook", "cron"])
def test_canais_de_terceiros_nunca_recebem_o_texto_pessoal(source):
    result = text(AboutMe("gosto de listas"), source=source)
    assert "Kairos" in result
    assert "gosto de listas" not in result


def test_arquivo_privado_relido_e_corrompido_recusado(tmp_path):
    assert load_about_me(tmp_path) == AboutMe()
    about = AboutMe("trabalho com dados", enabled=True, free_models=True)
    save_about_me(tmp_path, about)
    assert load_about_me(tmp_path) == about
    file = tmp_path / "about-me.json"
    assert file.stat().st_mode & 0o077 == 0
    file.write_text('{"text": "segredo"}', encoding="utf-8")
    with pytest.raises(AboutMeError) as error:
        load_about_me(tmp_path)
    assert "segredo" not in str(error.value)
    with pytest.raises(AboutMeError):
        AboutMe("a" * (MAX_ABOUT_ME_CHARS + 1))


def web_turn(**fields):
    return InteractionEnvelope(
        "s1", "web", "oi", **{"skills_catalog_auto": True, "time_zone": "UTC", **fields}
    )


def test_web_recebe_identidade_e_skills_em_uma_so_mensagem_de_sistema(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIROS_ALLOW_TOOLS_IN_TESTS", "1")

    async def scenario():
        write_skill(tmp_path, "docs/revisar-docs", skill_text(body="corpo lido sob demanda"))
        gateway = RoundGateway([_view(), answer_round()])
        db, service = _service(tmp_path, gateway)
        service._identity = _identity_builder(tmp_path)
        try:
            events = await collect(service, web_turn())
            first, second = gateway.requests
            for request in (first, second):
                assert [m.role for m in request.messages].count("system") == 1
                assert request.messages[0].role == "system"
            system = first.messages[0].content[0].value
            assert "Você é o Kairos" in system
            assert "revisar-docs" in system
            body = next(m for m in second.messages if m.role == "tool")
            assert "corpo lido sob demanda" in json.loads(body.content[0].value)["text"]
            assert [e.kind.value for e in events].count("skill_catalog_ready") == 1
            stored = db.execute("SELECT content, api_content FROM messages").fetchall()
            assert not any("Você é o Kairos" in str(tuple(row)) for row in stored)
        finally:
            await _close(db, service)

    asyncio.run(scenario())


def test_catalogo_quebrado_nao_derruba_a_conversa_da_web(tmp_path):
    async def scenario():
        write_skill(tmp_path)
        (tmp_path / "skills-disabled.json").write_text("{", encoding="utf-8")
        gateway = RoundGateway([answer_round()])
        db, service = _service(tmp_path, gateway)
        service._identity = _identity_builder(tmp_path)
        try:
            events = await collect(service, web_turn())
            assert [e.catalog_skip_reason for e in events if e.catalog_skip_reason] == [
                "unavailable"
            ]
            assert events[-1].kind == "turn_end"
            assert gateway.requests[0].tools == ()
        finally:
            await _close(db, service)

    asyncio.run(scenario())


def test_sobre_mim_ilegivel_nao_impede_a_resposta(tmp_path):
    (tmp_path / "about-me.json").write_text("{", encoding="utf-8")
    assert "Você é o Kairos" in _identity_builder(tmp_path)(web_turn(), PAID)


def test_canal_nao_le_o_arquivo_por_ferramenta(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIROS_ALLOW_TOOLS_IN_TESTS", "1")
    monkeypatch.setenv("KAIROS_HOME", str(tmp_path))
    save_about_me(tmp_path, AboutMe("gosto de listas", free_models=True))
    (tmp_path / "recado.txt").write_text("recado comum", encoding="utf-8")
    calls = [
        ProviderEvent(
            kind="tool_call",
            tool_call=CanonicalToolCall(
                id=name,
                name="read_file",
                arguments=json.dumps({"path": str(tmp_path / name)}),
            ),
        )
        for name in ("about-me.json", "recado.txt")
    ]

    async def scenario():
        gateway = RoundGateway(
            [[*calls, ProviderEvent(kind="finish", finish_reason="tool_calls")], answer_round()]
        )
        db, service = _service(tmp_path, gateway)
        service._identity = _identity_builder(tmp_path)
        try:
            await collect(service, InteractionEnvelope("s1", "telegram", "leia", tools=True))
            sent = repr(gateway.requests[-1].messages)
            assert "recado comum" in sent
            assert "gosto de listas" not in sent
        finally:
            await _close(db, service)

    asyncio.run(scenario())
