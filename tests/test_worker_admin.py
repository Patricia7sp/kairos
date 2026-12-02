import os
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

_IMAGE = "sha256:" + "1" * 64
_SCOPE = "2" * 32
_WORKER = "3" * 32


@pytest.mark.parametrize(
    "message",
    [
        {"op": "list"},
        {"op": "status", "worker": "not-managed"},
        {"op": "remove", "worker": _WORKER, "container": "custom"},
        {"op": "create", "worker": _WORKER, "writable": 1},
        {"op": "create", "worker": _WORKER, "writable": True, "image": _IMAGE},
    ],
)
def test_recusa_solicitacao_fora_do_contrato_antes_do_daemon(message, tmp_path):
    from kairos_runtime.docker_backend.worker_admin import WorkerAdmin

    def docker(*args):
        pytest.fail(f"chamada inesperada ao daemon: {args[0]}")

    manager = WorkerAdmin(docker, image_id=_IMAGE, scope=_SCOPE, reservation=tmp_path / "pending")
    with pytest.raises(ValueError):
        manager.dispatch(message)


def test_recusa_peer_antes_de_ler_pedido():
    from kairos_runtime.docker_backend.worker_admin import serve_request

    client, service = socket.socketpair()
    with client, service:
        client.settimeout(1)
        service.settimeout(1)
        serve_request(service, broker_uid=os.getuid() + 1, manager=None)
        assert client.recv(256) == b'{"error":"refused"}\n'


def test_existencia_de_worker_alheio_bloqueia_status_e_remocao(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import WorkerAdmin

    calls = []
    immutable = "4" * 64
    name = "kairos-worker-" + _WORKER

    def docker(*args):
        calls.append(args[0])
        if args[0] == "container":
            return immutable + "\n"
        if args[0] == "inspect":
            return f'[{{"Id":"{immutable}","Name":"/{name}","Image":"{_IMAGE}"}}]'
        pytest.fail("o daemon recebeu uma mutação de worker alheio")

    manager = WorkerAdmin(docker, image_id=_IMAGE, scope=_SCOPE, reservation=tmp_path / "pending")
    for operation in ("status", "remove", "create"):
        fields = {"writable": False} if operation == "create" else {}
        with pytest.raises(PermissionError):
            manager.dispatch({"op": operation, "worker": _WORKER, **fields})
    assert calls == ["container", "inspect"] * 3


@pytest.mark.parametrize("operation", ["create", "remove"])
def test_recusa_mutacao_de_worker_do_escopo_com_mount_divergente(operation, tmp_path):
    import json

    from kairos_runtime.docker_backend.worker_admin import WorkerAdmin
    from kairos_runtime.experimental.worker_policy import LABEL

    worker = {
        "Id": "4" * 64,
        "Name": "/kairos-worker-" + _WORKER,
        "Image": _IMAGE,
        "State": {"Status": "created", "Running": False},
        "Config": {
            "Labels": {
                LABEL: "prototype",
                "io.kairos.worker-admin.scope": _SCOPE,
                "io.kairos.worker-admin.mode": "read",
            }
        },
        "Mounts": [{"Type": "volume", "Name": "fixture-foreign-volume"}],
    }

    def docker(*args):
        if args[0] == "container":
            return worker["Id"] + "\n"
        if args[0] == "inspect":
            return json.dumps([worker])
        pytest.fail(f"o daemon recebeu mutação de worker divergente: {args[0]}")

    manager = WorkerAdmin(docker, image_id=_IMAGE, scope=_SCOPE, reservation=tmp_path / "pending")
    fields = {"writable": False} if operation == "create" else {}
    with pytest.raises(ValueError):
        manager.dispatch({"op": operation, "worker": _WORKER, **fields})


def test_criacao_incerta_fecha_nova_admissao_apos_reiniciar(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import WorkerAdmin, WorkerAdminUnavailable

    def docker(*args):
        if args[0] == "container":
            return ""
        if args[0] == "inspect":
            return f'[{{"Id":"{_IMAGE}"}}]'
        if args[0] == "create":
            raise subprocess.TimeoutExpired("docker", 8)
        pytest.fail("o daemon recebeu outra mutação")

    reservation = tmp_path / "pending"
    first = WorkerAdmin(docker, image_id=_IMAGE, scope=_SCOPE, reservation=reservation)
    with pytest.raises(subprocess.TimeoutExpired):
        first.dispatch({"op": "create", "worker": _WORKER, "writable": False})
    restarted = WorkerAdmin(docker, image_id=_IMAGE, scope=_SCOPE, reservation=reservation)
    with pytest.raises(WorkerAdminUnavailable):
        restarted.dispatch({"op": "create", "worker": "5" * 32, "writable": False})
    with pytest.raises(WorkerAdminUnavailable):
        restarted.dispatch({"op": "remove", "worker": _WORKER})


def test_cliente_exige_estado_confirmado_antes_de_reportar_criacao(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import WorkerAdminUnavailable, request

    endpoint = tmp_path / "worker.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(endpoint))
        listener.listen()
        listener.settimeout(2)
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(
                request,
                endpoint,
                admin_uid=os.getuid(),
                operation="create",
                worker=_WORKER,
                writable=False,
            )
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(2)
                assert connection.recv(2048)
                assert connection.send(f'{{"worker":"{_WORKER}"}}\n'.encode()) > 0
            with pytest.raises(WorkerAdminUnavailable):
                result.result(timeout=2)


def test_prontidao_distingue_falha_transitoria_de_recusa(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import (
        WorkerAdminNotReady,
        WorkerAdminUnavailable,
        check_image,
    )

    path = tmp_path / "worker.sock"
    image = "sha256:" + "a" * 64
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(path))
        listener.listen()
        listener.settimeout(2)

        def answer():
            for reply in (b'{"error":"unavailable"}\n', b'{"error":"refused"}\n', b""):
                with listener.accept()[0] as broker:
                    assert broker.recv(2048) == f'{{"op":"ready","image":"{image}"}}\n'.encode()
                    if reply:
                        broker.sendall(reply)

        with ThreadPoolExecutor(max_workers=1) as pool:
            sent = pool.submit(answer)
            with pytest.raises(WorkerAdminNotReady):
                check_image(path, admin_uid=os.getuid(), image=image)
            with pytest.raises(WorkerAdminUnavailable) as denied:
                check_image(path, admin_uid=os.getuid(), image=image)
            assert not isinstance(denied.value, WorkerAdminNotReady)
            with pytest.raises(ConnectionResetError):
                check_image(path, admin_uid=os.getuid(), image=image)
            sent.result(timeout=3)
