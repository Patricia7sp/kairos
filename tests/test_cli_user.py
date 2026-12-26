"""`kairos user`: cadastra, mostra e bloqueia quem entra no painel."""

from kairos_cli.main import main
from kairos_security.web_identity import IdentityStore


def test_cadastro_encerramento_e_bloqueio(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("KAIROS_HOME", str(tmp_path))
    create = ["user", "create", "--email", "ana@exemplo.org", "--name", "Ana"]
    assert main(create) == 0
    assert main(create) == 1
    assert "já tem um usuário ativo" in capsys.readouterr().out
    store = IdentityStore(tmp_path)
    request = store.request_code("ana@exemplo.org", source="")
    token = store.verify_code(request.challenge, request.code)
    assert main(["user", "show"]) == 0
    assert "1 sessão" in capsys.readouterr().out
    assert main(["user", "revoke"]) == 0
    assert store.session_user(token) is None
    assert main(["user", "deactivate"]) == 0
    assert store.active_user() is None
    assert main(["user", "deactivate"]) == 1


def test_email_invalido_nao_cadastra(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIROS_HOME", str(tmp_path))
    assert main(["user", "create", "--email", "ana", "--name", "Ana"]) == 1
    assert IdentityStore(tmp_path).active_user() is None
