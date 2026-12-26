"""Login por código: uso único, prazos, limites, sessões e sigilo do que é gravado."""

import contextlib
import sqlite3
import stat
import subprocess
import sys
import threading

import pytest

from kairos_security.web_identity import (
    HomeOccupied,
    IdentityStore,
    InvalidUser,
    LoginPolicy,
    TooManyRequests,
)

EMAIL = "ana@exemplo.org"
DAY = 86400


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    return IdentityStore(tmp_path, clock=clock)


@pytest.fixture
def ana(store):
    return store.create_user(EMAIL, "Ana", "owner")


def wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


def ask(store, email=EMAIL, *, source="casa", previous=""):
    return store.request_code(email, source=source, previous=previous)


def login(store):
    request = ask(store)
    return store.verify_code(request.challenge, request.code, device="Navegador")


def test_codigo_valido_abre_sessao_que_identifica_a_pessoa(store, ana):
    token = login(store)
    assert store.session_user(token) == ana
    assert store.sessions(ana.id)[0]["device"] == "Navegador"
    assert [entry["event"] for entry in store.access_log(ana.id)] == [
        "login",
        "code_requested",
        "user_activated",
    ]


def test_email_e_reconhecido_sem_diferenciar_maiusculas_e_espacos(store, ana):
    assert ask(store, "  ANA@Exemplo.org ").email == EMAIL


def test_codigo_so_vale_uma_vez(store, ana):
    request = ask(store)
    assert store.verify_code(request.challenge, request.code)
    assert store.verify_code(request.challenge, request.code) is None


def test_uso_simultaneo_do_mesmo_codigo_abre_uma_unica_sessao(store, ana):
    request = ask(store)
    barrier = threading.Barrier(4)
    tokens = []

    def attempt():
        barrier.wait()
        tokens.append(store.verify_code(request.challenge, request.code))

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(tokens) == 4
    assert len([token for token in tokens if token]) == 1


def test_codigo_expira(store, ana, clock):
    request = ask(store)
    clock.now += LoginPolicy().code_ttl
    assert store.verify_code(request.challenge, request.code) is None


def test_reenvio_do_mesmo_navegador_invalida_o_codigo_anterior(store, ana, clock):
    first = ask(store)
    clock.now += 60
    second = ask(store, previous=first.challenge)
    assert store.verify_code(first.challenge, first.code) is None
    assert store.verify_code(second.challenge, second.code)


def test_pedido_de_outro_navegador_nao_derruba_o_codigo_da_pessoa(store, ana, clock):
    mine = ask(store)
    clock.now += 60
    ask(store, source="estranho")
    assert store.verify_code(mine.challenge, mine.code)


def test_codigo_nao_serve_em_outro_pedido(store, ana):
    request = ask(store)
    unknown = ask(store, "bia@exemplo.org")
    assert store.verify_code(unknown.challenge, request.code) is None


@pytest.mark.parametrize("email", [EMAIL, "bia@exemplo.org"])
def test_pedido_apressado_e_avisado_do_mesmo_jeito_exista_ou_nao_o_email(store, ana, clock, email):
    ask(store, email)
    clock.now += 20
    with pytest.raises(TooManyRequests) as refused:
        ask(store, email, source="outro")
    assert refused.value.retry_after == 40


def test_pedido_apressado_preserva_o_codigo_enviado(store, ana):
    first = ask(store)
    with pytest.raises(TooManyRequests):
        ask(store, previous=first.challenge)
    assert store.verify_code(first.challenge, first.code)


def accepted(store, clock, attempts, source):
    total = 0
    for index in range(attempts):
        try:
            ask(store, source=source(index))
            total += 1
        except TooManyRequests:
            pass
        clock.now += 61
    return total


def test_origem_insistente_esgota_so_a_propria_cota(store, ana, clock):
    for index in range(60):
        ask(store, f"alvo{index}@exemplo.org", source="estranho")
    with pytest.raises(TooManyRequests):
        ask(store, "outro@exemplo.org", source="estranho")
    assert login(store)


def test_pedidos_por_conta_tem_teto_diario(store, ana, clock):
    assert accepted(store, clock, 30, str) == 20
    with pytest.raises(TooManyRequests):
        ask(store)
    clock.now += DAY
    assert login(store)


def test_erros_demais_fecham_o_codigo_mesmo_com_o_valor_certo(store, ana):
    request = ask(store)
    for _ in range(5):
        assert store.verify_code(request.challenge, wrong(request.code)) is None
    assert store.verify_code(request.challenge, request.code) is None


def test_erros_de_um_estranho_nao_bloqueiam_a_pessoa(store, ana, clock):
    for index in range(3):
        request = ask(store, source=f"estranho-{index}")
        for _ in range(5):
            store.verify_code(request.challenge, wrong(request.code))
        clock.now += 61
    assert login(store)


def test_quem_pede_nao_descobre_se_o_email_existe(store, ana):
    request = ask(store, "bia@exemplo.org")
    assert (request.email, request.code) == (None, None)
    assert len(request.challenge) == len(ask(store).challenge)
    assert store.verify_code(request.challenge, "000000") is None


@pytest.mark.parametrize("email", ["sem-arroba", "", "a@b.c\nBcc: x@y.z", None])
def test_email_malformado_e_recusado(store, ana, email):
    with pytest.raises(InvalidUser):
        ask(store, email)


def test_sessao_sobrevive_a_reinicio_do_servidor(store, ana, tmp_path, clock):
    token = login(store)
    assert IdentityStore(tmp_path, clock=clock).session_user(token) == ana


def test_sessao_expira_por_inatividade_e_o_uso_a_renova(store, ana, clock):
    token = login(store)
    clock.now += 6 * DAY
    assert store.session_user(token)
    clock.now += 6 * DAY
    assert store.session_user(token)
    clock.now += 7 * DAY
    assert store.session_user(token) is None


def test_sessao_em_uso_continuo_termina_no_prazo_maximo(store, ana, clock):
    token = login(store)
    for _ in range(29):
        clock.now += DAY
        assert store.session_user(token)
    clock.now += DAY
    assert store.session_user(token) is None


def test_sair_encerra_so_a_sessao_usada_e_sair_de_todas_encerra_o_resto(store, ana, clock):
    first = login(store)
    clock.now += 61
    second = login(store)
    assert store.logout(first)
    assert store.session_user(first) is None
    assert store.session_user(second)
    assert store.revoke_sessions(ana.id) == 1
    assert store.session_user(second) is None


def test_sessao_de_outra_pessoa_nao_e_encerrada(store, ana):
    token = login(store)
    session = store.sessions(ana.id)[0]["id"]
    assert store.revoke_sessions("outra", session) == 0
    assert store.session_user(token)


def test_desativar_encerra_acesso_e_reativar_exige_novo_login(store, ana, clock):
    token = login(store)
    clock.now += 61
    pending = ask(store)
    assert store.deactivate_user(ana.id)
    assert store.session_user(token) is None
    assert store.verify_code(pending.challenge, pending.code) is None
    clock.now += 61
    assert ask(store).code is None
    assert store.create_user(EMAIL, "Ana", "owner") == ana
    assert store.session_user(token) is None
    assert store.verify_code(pending.challenge, pending.code) is None
    clock.now += 61
    assert login(store)


def test_segundo_usuario_ativo_e_recusado_enquanto_nao_ha_isolamento(store, ana):
    with pytest.raises(HomeOccupied):
        store.create_user("bia@exemplo.org", "Bia", "user")
    store.deactivate_user(ana.id)
    assert store.create_user("bia@exemplo.org", "Bia", "user") == store.active_user()


@pytest.mark.parametrize(
    ("email", "name", "role"),
    [("invalido", "Ana", "owner"), (EMAIL, " ", "owner"), (EMAIL, "Ana", "root")],
)
def test_cadastro_invalido_e_recusado(store, email, name, role):
    with pytest.raises(InvalidUser):
        store.create_user(email, name, role)
    assert store.active_user() is None


def test_codigo_e_token_nao_ficam_gravados_e_arquivos_sao_privados(store, ana, tmp_path):
    request = ask(store)
    token = store.verify_code(request.challenge, request.code)
    raw = b"".join(path.read_bytes() for path in tmp_path.glob("identity.db*"))
    for secret in (request.challenge, token):
        assert secret.encode() not in raw
    for name in ("identity.db", "identity.key"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600


def test_historico_antigo_e_descartado(store, ana, clock):
    login(store)
    clock.now += 200 * DAY
    ask(store)
    assert [entry["event"] for entry in store.access_log(ana.id)] == ["code_requested"]


def test_banco_legivel_por_outros_volta_a_ser_privado(store, ana, tmp_path):
    (tmp_path / "identity.db").chmod(0o644)
    ask(store)
    assert stat.S_IMODE((tmp_path / "identity.db").stat().st_mode) == 0o600


def test_email_sem_cadastro_gasta_tentativas_como_o_cadastrado(store, ana):
    """Sem o mesmo trabalho nos dois casos, o tempo de resposta denunciaria o cadastro."""
    attempts = []
    for email in (EMAIL, "bia@exemplo.org"):
        request = ask(store, email)
        assert store.verify_code(request.challenge, "x") is None
        with sqlite3.connect(store._path) as db:
            attempts += db.execute("SELECT attempts FROM login_codes ORDER BY rowid DESC LIMIT 1")
    assert attempts == [(1,), (1,)]


def test_entrar_num_aparelho_nao_inutiliza_o_codigo_do_outro(store, ana, clock):
    phone = ask(store, source="celular")
    clock.now += 61
    computer = ask(store, source="computador")
    assert store.verify_code(phone.challenge, phone.code)
    assert store.verify_code(phone.challenge, phone.code) is None
    assert store.verify_code(computer.challenge, computer.code)


def test_outra_operacao_do_processo_nao_solta_a_trava_do_banco(store, ana):
    """Em POSIX, fechar um descritor do arquivo soltaria a trava da transação aberta."""
    script = (
        "import sqlite3, sys; db = sqlite3.connect(sys.argv[1], timeout=0);"
        "db.execute('BEGIN IMMEDIATE')"
    )
    with contextlib.closing(store._connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        assert store.active_user() == ana
        other = subprocess.run(
            [sys.executable, "-c", script, str(store._path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    assert "database is locked" in other.stderr


def test_banco_ou_chave_apontando_para_outro_arquivo_e_recusado(store, tmp_path):
    (tmp_path / "identity.db").symlink_to(tmp_path / "alheio")
    with pytest.raises(OSError, match="arquivo comum"):
        store.create_user(EMAIL, "Ana", "owner")
    (tmp_path / "identity.db").unlink()
    store.create_user(EMAIL, "Ana", "owner")
    (tmp_path / "identity.key").symlink_to(tmp_path / "identity.db")
    with pytest.raises(OSError, match="arquivo comum"):
        ask(store)
