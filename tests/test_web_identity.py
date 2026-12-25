"""Login por código: uso único, prazos, limites, sessões e sigilo do que é gravado."""

import stat
import threading

import pytest

from kairos_security.web_identity import HomeOccupied, IdentityStore, InvalidUser, LoginPolicy

EMAIL = "ana@exemplo.org"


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


def login(store):
    request = store.request_code(EMAIL)
    return store.verify_code(request.challenge, request.code, device="Navegador")


def test_codigo_valido_abre_sessao_que_identifica_a_pessoa(store, ana):
    token = login(store)
    assert store.session_user(token) == ana
    assert store.sessions(ana.id)[0]["device"] == "Navegador"
    assert [entry["event"] for entry in store.access_log(ana.id)] == [
        "login",
        "code_requested",
        "user_created",
    ]


def test_email_e_reconhecido_sem_diferenciar_maiusculas_e_espacos(store, ana):
    assert store.request_code("  ANA@Exemplo.org ").email == EMAIL


def test_codigo_so_vale_uma_vez(store, ana):
    request = store.request_code(EMAIL)
    assert store.verify_code(request.challenge, request.code)
    assert store.verify_code(request.challenge, request.code) is None


def test_uso_simultaneo_do_mesmo_codigo_abre_uma_unica_sessao(store, ana):
    request = store.request_code(EMAIL)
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
    request = store.request_code(EMAIL)
    clock.now += LoginPolicy().code_ttl
    assert store.verify_code(request.challenge, request.code) is None


def test_reenvio_invalida_o_codigo_anterior(store, ana, clock):
    first = store.request_code(EMAIL)
    clock.now += 60
    second = store.request_code(EMAIL)
    assert store.verify_code(first.challenge, first.code) is None
    assert store.verify_code(second.challenge, second.code)


def test_codigo_nao_serve_em_outro_pedido(store, ana):
    request = store.request_code(EMAIL)
    unknown = store.request_code("bia@exemplo.org")
    assert store.verify_code(unknown.challenge, request.code) is None


def test_pedido_repetido_dentro_do_intervalo_nao_gera_codigo_nem_derruba_o_atual(store, ana):
    first = store.request_code(EMAIL)
    assert store.request_code(EMAIL).code is None
    assert store.verify_code(first.challenge, first.code)


def test_pedidos_por_hora_tem_teto(store, ana, clock):
    codes = []
    for _ in range(8):
        codes.append(store.request_code(EMAIL).code)
        clock.now += 61
    assert [code is not None for code in codes] == [True] * 6 + [False] * 2
    clock.now += 3600
    assert store.request_code(EMAIL).code


def test_erros_demais_fecham_o_codigo_mesmo_com_o_valor_certo(store, ana):
    request = store.request_code(EMAIL)
    for _ in range(5):
        assert store.verify_code(request.challenge, wrong(request.code)) is None
    assert store.verify_code(request.challenge, request.code) is None


def test_erros_somados_entre_codigos_bloqueiam_por_uma_hora(store, ana, clock):
    for _ in range(3):
        request = store.request_code(EMAIL)
        for _ in range(5):
            store.verify_code(request.challenge, wrong(request.code))
        clock.now += 61
    request = store.request_code(EMAIL)
    assert store.verify_code(request.challenge, request.code) is None
    clock.now += 3600
    assert login(store)


@pytest.mark.parametrize("email", ["bia@exemplo.org", "sem-arroba", "", "a@b.c\nBcc: x@y.z"])
def test_quem_pede_nao_descobre_se_o_email_existe(store, ana, email):
    request = store.request_code(email)
    assert (request.email, request.code) == (None, None)
    assert len(request.challenge) == len(store.request_code(EMAIL).challenge)


def test_sessao_sobrevive_a_reinicio_do_servidor(store, ana, tmp_path, clock):
    token = login(store)
    assert IdentityStore(tmp_path, clock=clock).session_user(token) == ana


def test_sessao_expira_por_inatividade_e_o_uso_a_renova(store, ana, clock):
    token = login(store)
    clock.now += 6 * 86400
    assert store.session_user(token)
    clock.now += 6 * 86400
    assert store.session_user(token)
    clock.now += 7 * 86400
    assert store.session_user(token) is None


def test_sessao_em_uso_continuo_termina_no_prazo_maximo(store, ana, clock):
    token = login(store)
    for _ in range(29):
        clock.now += 86400
        assert store.session_user(token)
    clock.now += 86400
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


def test_desativar_encerra_sessoes_e_codigos_pendentes(store, ana, clock):
    token = login(store)
    clock.now += 61
    pending = store.request_code(EMAIL)
    assert store.deactivate_user(ana.id)
    assert store.session_user(token) is None
    assert store.verify_code(pending.challenge, pending.code) is None
    assert store.request_code(EMAIL).code is None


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
    request = store.request_code(EMAIL)
    token = store.verify_code(request.challenge, request.code)
    raw = b"".join(path.read_bytes() for path in tmp_path.glob("identity.db*"))
    for secret in (request.challenge, token):
        assert secret.encode() not in raw
    for name in ("identity.db", "identity.key"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600
