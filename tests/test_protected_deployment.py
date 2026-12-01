import os
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_compose_protegido_isola_ledger_canal_catalogo_e_perfis_legados(tmp_path):
    command = ["docker", "compose", "-f", str(ROOT / "compose.protected-chat.yaml"), "config"]
    config = subprocess.run(
        command,
        env={
            **os.environ,
            "KAIROS_E14B_IMAGE": "kairos:fixture",
            "KAIROS_E14B_DIRECTORY": str(tmp_path),
            "KAIROS_E14B_NETWORK": "fixture",
            "KAIROS_E14B_ORIGIN": "https://fixture.invalid",
            "KAIROS_WEB_PROTECTED_PROXY_IP": "172.30.0.2",
            "KAIROS_E14B_SESSION": "protected_" + "a" * 32,
            "KAIROS_E14B_FILENAME": "notes.txt",
            "KAIROS_E14B_PROVIDER": "openrouter",
            "KAIROS_E14B_MODEL": "test/model",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    services = yaml.safe_load(config.stdout)["services"]
    assert set(services) == {"protected-web", "protected-executor"}
    web, executor = services["protected-web"], services["protected-executor"]
    for service in (web, executor):
        assert service["read_only"] and "ALL" in service["cap_drop"]
        assert not (service.get("ports") or service.get("privileged") or service.get("group_add"))
        assert all(Path(mount["source"]).parent == tmp_path for mount in service["volumes"])
    assert web["user"] != executor["user"]
    assert executor["network_mode"] == "none"
    web_mounts = {mount["target"]: mount for mount in web["volumes"]}
    executor_mounts = {mount["target"]: mount for mount in executor["volumes"]}
    assert "/catalog" not in web_mounts and "/catalog" in executor_mounts
    assert web_mounts["/protected-channel"]["read_only"]
    assert web_mounts["/protected-state"]["source"] == executor_mounts["/protected-state"]["source"]
    assert all(
        table["/protected-inventory"]["read_only"] for table in (web_mounts, executor_mounts)
    )


def test_peer_incorreto_recusado_antes_de_ler_o_pedido():
    from kairos_integration.protected_channel import handle_executor_connection, receive_message

    coordinator, executor = socket.socketpair()
    with coordinator, executor:
        coordinator.settimeout(1)
        executor.settimeout(1)
        handle_executor_connection(executor, os.getuid() + 1, None, "", None)
        assert receive_message(coordinator) == {"error": "denied"}


def test_prontidao_exige_resposta_do_executor_e_recusa_socket_residual(tmp_path):
    from kairos_integration.protected_channel import (
        CatalogDestination,
        SocketProtectedWriter,
        handle_executor_connection,
    )

    endpoint = tmp_path / "executor.sock"
    writer = SocketProtectedWriter(
        endpoint, os.getuid(), None, CatalogDestination("notes.txt", "a" * 32)
    )
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(endpoint))
        listener.listen()
        listener.settimeout(2)
        with ThreadPoolExecutor(max_workers=1) as pool:
            readiness = pool.submit(writer.ready)
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(2)
                handle_executor_connection(connection, os.getuid(), None, "", None)
            assert readiness.result(timeout=2)
    assert endpoint.is_socket()
    assert not writer.ready()


def test_boot_do_executor_desativa_concessao_anterior(tmp_path, monkeypatch):
    from kairos_integration import protected_executor
    from kairos_state.repositories.chat_approvals import ChatApprovalDenied, ChatApprovalLedger

    monkeypatch.setattr(protected_executor, "EXECUTOR_UID", os.getuid())
    monkeypatch.setattr(protected_executor, "PROTECTED_GID", os.getgid())
    tmp_path.chmod(0o2770)
    database = tmp_path / "chat.db"
    database.touch()
    database.chmod(0o660)
    monkeypatch.setattr(protected_executor, "DATABASE", database)
    ledger = ChatApprovalLedger(database)
    session = "protected_" + "a" * 32

    protected_executor._initialize(session, ledger)
    ledger.register_catalog(session, b"r" * 32, "notes.txt", "Projeto", "Catálogo")
    ledger.grant_catalog(session, b"r" * 32, b"d" * 32, expires_at=time.time() + 600)
    assert ledger.scope_generation(session)
    protected_executor._initialize(session, ledger)
    with pytest.raises(ChatApprovalDenied):
        ledger.scope_generation(session)


def test_cadastro_e_grant_sao_distintos_e_geracao_antiga_e_recusada(tmp_path):
    from contextlib import closing

    from kairos_state.connection import connect, initialize_schema
    from kairos_state.repositories import SessionRepository
    from kairos_state.repositories.chat_approvals import ChatApprovalDenied, ChatApprovalLedger

    database = tmp_path / "protected.db"
    session = "protected_" + "a" * 32
    legacy = "protected_" + "b" * 32
    with closing(connect(database)) as db:
        initialize_schema(db)
        SessionRepository(db).ensure(legacy, "telegram")
    ledger = ChatApprovalLedger(database)
    ledger.initialize()
    registered, mounted = b"r" * 32, b"m" * 32
    expires_at = time.time() + 600

    with pytest.raises(ChatApprovalDenied):
        ledger.grant_catalog(session, registered, mounted, expires_at=expires_at)
    with pytest.raises(ChatApprovalDenied):
        ledger.register_catalog(legacy, registered, "notes.txt", "Projeto", "Catálogo")

    ledger.register_catalog(session, registered, "notes.txt", "Projeto", "Catálogo")
    original = ledger.catalog(session).generation
    with pytest.raises(ChatApprovalDenied):
        ledger.scope_generation(session)
    with pytest.raises(ChatApprovalDenied):
        ledger.grant_catalog(session, b"x" * 32, mounted, expires_at=expires_at)
    ledger.grant_catalog(session, registered, mounted, expires_at=expires_at)
    ledger.verify_catalog(session, registered, original)
    ledger.retire_catalog(session)
    with pytest.raises(ChatApprovalDenied):
        ledger.scope_generation(session)

    ledger.register_catalog(session, registered, "notes.txt", "Projeto", "Novo catálogo")
    assert ledger.catalog(session).generation != original
    with pytest.raises(ChatApprovalDenied):
        ledger.verify_catalog(session, registered, original)
