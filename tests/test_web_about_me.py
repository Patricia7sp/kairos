"""API Sobre mim: a prévia é o texto que o serviço envia."""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch, app_state_patcher):
    from kairos_web import server

    monkeypatch.setenv("KAIROS_HOME", str(tmp_path))
    app_state_patcher.set(server.app.state, "kairos_home", tmp_path)
    web = TestClient(server.app)
    web.headers[server.TOKEN_HEADER] = server.SESSION_TOKEN
    return web


def test_modelo_gratuito_exige_escolha_explicita(client):
    first = client.get("/api/about-me?time_zone=America/Sao_Paulo").json()
    assert (first["enabled"], first["free_models"]) == (True, False)
    assert "Você é o Kairos" in first["preview_paid"] == first["preview_free"]
    body = {"text": "Moro perto do mar", "enabled": True, "free_models": False}
    saved = client.put("/api/about-me", json=body).json()
    assert "Moro perto do mar" in saved["preview_paid"]
    assert "Moro perto do mar" not in saved["preview_free"]
    saved = client.put("/api/about-me", json={**body, "free_models": True}).json()
    assert "Moro perto do mar" in saved["preview_free"]
    saved = client.put("/api/about-me", json={**body, "enabled": False}).json()
    assert "Moro perto do mar" not in saved["preview_paid"] + saved["preview_free"]
    assert client.get("/api/about-me").json()["text"] == "Moro perto do mar"


def test_configuracao_quebrada_nao_esconde_que_salvou(client, tmp_path):
    (tmp_path / "config.yaml").write_text("model: [", encoding="utf-8")
    body = {"text": "Moro perto do mar", "enabled": True, "free_models": False}
    assert client.put("/api/about-me", json=body).status_code == 200
    assert client.get("/api/about-me").json()["text"] == "Moro perto do mar"


def test_recusa_sem_token_e_pedido_invalido(client):
    from kairos_web import server

    assert TestClient(server.app).get("/api/about-me").status_code == 401
    for body in ({}, {"text": 1, "enabled": True, "free_models": False}, [1]):
        assert client.put("/api/about-me", json=body).status_code == 422
    assert client.get("/api/about-me").json()["text"] == ""


def test_desligar_na_tela_tira_do_catalogo(client, tmp_path):
    from test_skill_runtime import skill_text, write_skill

    from kairos_skills.catalog_io import capture_skill_catalog

    for name in ("revisar-docs", "resumir"):
        write_skill(tmp_path, f"docs/{name}", skill_text(name))
    listed = {item["id"] for item in client.get("/api/skills").json()["skills"]}
    assert {"docs/revisar-docs", "docs/resumir"} <= listed
    client.put("/api/skills/toggle", json={"name": "docs/resumir", "enabled": False})
    assert [e.name for e in capture_skill_catalog(tmp_path).entries] == ["revisar-docs"]
