import asyncio
import json
import os
import signal
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest

_IMAGE = "sha256:" + "1" * 64


def test_broker_configurado_exige_socket_e_uid_sem_fallback(monkeypatch, tmp_path):
    from kairos_runtime.docker_backend.worker import SessionWorker

    monkeypatch.setenv("KAIROS_WORKER_ADMIN_SOCKET", str(tmp_path / "admin.sock"))
    monkeypatch.delenv("KAIROS_WORKER_ADMIN_UID", raising=False)
    with pytest.raises(ValueError):
        SessionWorker(tmp_path, image=_IMAGE, transport=None, model="fixture")


@pytest.mark.parametrize("stale", [False, True])
def test_broker_aguarda_listener_administrativo_antes_de_admitir_sessoes(
    monkeypatch, tmp_path, stale
):
    from kairos_runtime.docker_backend import worker_stream
    from kairos_runtime.docker_backend.registry import SessionRegistry
    from kairos_runtime.docker_backend.runtime import DockerSessionRuntime
    from kairos_runtime.docker_backend.worker_admin import WorkerAdmin, serve_request

    endpoint = tmp_path / "worker.sock"
    if stale:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as abandoned:
            abandoned.bind(str(endpoint))
    first_attempt = threading.Event()
    check = worker_stream.check_image
    exists = worker_stream.Path.exists

    def observe_attempt(*args, **kwargs):
        try:
            return check(*args, **kwargs)
        except (FileNotFoundError, ConnectionRefusedError):
            first_attempt.set()
            raise

    def inspect(*args):
        assert args == ("inspect", "--type", "image", "--", _IMAGE)
        return json.dumps([{"Id": _IMAGE, "Config": {}}])

    def broker_mounts(path):
        return str(path) not in {"/run/docker.sock", "/var/run/docker.sock"} and exists(path)

    monkeypatch.setattr(worker_stream.Path, "exists", broker_mounts)
    monkeypatch.setattr(worker_stream, "check_image", observe_attempt)
    monkeypatch.setattr(
        worker_stream.WorkerAdminClient,
        "from_environment",
        lambda: worker_stream.WorkerAdminClient(endpoint, os.getuid()),
    )
    manager = WorkerAdmin(
        inspect, image_id=_IMAGE, scope="a" * 32, reservation=tmp_path / "pending"
    )

    async def run(registry):
        runtime = DockerSessionRuntime(registry, image=_IMAGE, transport=None, model="fixture")
        recovery = asyncio.create_task(runtime.recover())
        try:
            assert await asyncio.to_thread(first_attempt.wait, 2)
            assert not runtime.ready
            if stale:
                endpoint.unlink()
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
                listener.bind(str(endpoint))
                listener.listen()
                listener.settimeout(2)

                def answer():
                    with listener.accept()[0] as connection:
                        serve_request(connection, broker_uid=os.getuid(), manager=manager)

                await asyncio.wait_for(asyncio.gather(recovery, asyncio.to_thread(answer)), 3)
            assert runtime.ready
        finally:
            recovery.cancel()
            await asyncio.gather(recovery, return_exceptions=True)
            await runtime.aclose()

    with closing(SessionRegistry(tmp_path / "sessions")) as registry:
        asyncio.run(run(registry))


def test_recuperacao_usa_remocao_confirmada_no_canal(monkeypatch, tmp_path):
    from kairos_runtime.docker_backend import worker_stream
    from kairos_runtime.docker_backend.worker import remove_recorded_worker

    endpoint = tmp_path / "admin.sock"
    monkeypatch.setenv("KAIROS_WORKER_ADMIN_SOCKET", str(endpoint))
    monkeypatch.setenv("KAIROS_WORKER_ADMIN_UID", "12004")
    seen = []

    def control(path, *, admin_uid, operation, worker, **fields):
        seen.append((path, admin_uid, operation, worker, fields))
        return {"worker": worker, "state": "absent"}

    monkeypatch.setattr(worker_stream, "request", control)
    asyncio.run(remove_recorded_worker("kairos-worker-" + "a" * 32))
    assert seen == [(endpoint, 12004, "remove", "a" * 32, {})]


def test_canal_de_sessao_recusa_descrito_regular_antes_de_consultar_worker(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import serve_request

    stream, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)

    class Unreachable:
        def stream(self, *_args):
            pytest.fail("arquivo regular chegou ao administrador")

    with stream, server, (tmp_path / "ordinary").open("w+b") as ordinary:
        stream.settimeout(2)
        server.settimeout(2)
        packet = json.dumps({"op": "bridge", "worker": "a" * 32}).encode() + b"\n"
        socket.send_fds(stream, [packet], [ordinary.fileno(), ordinary.fileno()])
        serve_request(server, broker_uid=os.getuid(), manager=Unreachable())
        assert stream.recv(2048) == b'{"error":"refused"}\n'


def test_comando_fixo_de_sessao_recusa_campos_docker():
    from kairos_runtime.docker_backend.worker_stream import stream_command

    payload = {"op": "app-server", "worker": "a" * 32, "model": "fixture", "mount": "/host"}
    with pytest.raises(ValueError):
        stream_command(payload, writable=True, identity="b" * 64)

    del payload["mount"]
    argv = stream_command(payload, writable=True, identity="b" * 64)
    assert argv[:5] == ["exec", "-i", "b" * 64, "codex", "app-server"]
    assert argv[-2:] == ["--listen", "stdio://"]
    assert 'model="fixture"' in argv


def test_importacao_invalida_e_recusada_antes_de_iniciar_docker():
    from contextlib import ExitStack

    from kairos_runtime.docker_backend.worker_stream import run_stream

    def no_docker(*_arguments):
        pytest.fail("importação inválida chegou ao Docker")

    broker, service = socket.socketpair()
    with broker, service, ExitStack() as stack:
        source, write = os.pipe()
        stack.callback(os.close, source)
        with os.fdopen(write, "wb") as archive:
            archive.write(b"arquivo incompleto")
        with pytest.raises(ValueError):
            run_stream(
                no_docker,
                ["unused"],
                [source, 1],
                service,
                operation="import-workspace",
                stopped=lambda: False,
            )


def test_prontidao_recusa_imagem_de_outro_id(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import WorkerAdmin

    def docker(*_args):
        pytest.fail("pedido divergente chegou ao Docker")

    manager = WorkerAdmin(
        docker,
        image_id=_IMAGE,
        scope="b" * 32,
        reservation=tmp_path / "pending",
    )
    with pytest.raises(PermissionError):
        manager.dispatch({"op": "ready", "image": "sha256:" + "2" * 64})


def test_reinicio_recupera_socket_residual_e_preserva_reserva(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import _exclusive_socket

    endpoint = tmp_path / "worker.sock"
    reservation = tmp_path / "worker.pending"
    reservation.write_text("kairos-worker-" + "b" * 32)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as abandoned:
        abandoned.bind(str(endpoint))
    assert endpoint.is_socket()
    with _exclusive_socket(endpoint):
        assert not endpoint.exists()
        with pytest.raises(BlockingIOError), _exclusive_socket(endpoint):
            pytest.fail("segunda instância obteve o canal")
    assert reservation.read_text() == "kairos-worker-" + "b" * 32
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as live:
        live.bind(str(endpoint))
        live.listen()
        with pytest.raises(BlockingIOError), _exclusive_socket(endpoint):
            pytest.fail("listener ativo foi substituído")
        assert endpoint.is_socket()


def test_limite_de_importacao_vale_entre_workers(tmp_path, monkeypatch):
    from kairos_runtime.docker_backend import worker_stream
    from kairos_runtime.docker_backend.worker_admin import WorkerAdmin, WorkerAdminUnavailable

    manager = WorkerAdmin(
        lambda *_args: "",
        image_id=_IMAGE,
        scope="b" * 32,
        reservation=tmp_path / "pending",
        spawn=object(),
    )
    monkeypatch.setattr(manager, "_lookup", lambda _name: {"Id": "f" * 64})
    monkeypatch.setattr(
        manager, "_policy", lambda *_args: SimpleNamespace(writable=True, validate=lambda _: None)
    )
    started = threading.Event()
    finish = threading.Event()

    def run(*_args, operation, **_kwargs):
        if operation == "import-workspace":
            started.set()
            assert finish.wait(3)
        return 0

    monkeypatch.setattr(worker_stream, "run_stream", run)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(
            manager.stream, {"op": "import-workspace", "worker": "c" * 32}, [], None
        )
        try:
            assert started.wait(2)
            with pytest.raises(WorkerAdminUnavailable):
                manager.stream({"op": "restore-home", "worker": "d" * 32}, [], None)
        finally:
            finish.set()
        assert first.result(timeout=2) == {"returncode": 0}


@contextmanager
def _preserve_signals():
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


@pytest.mark.parametrize("replacement", ["file", "socket", "symlink"])
def test_encerramento_nao_remove_entrada_que_substituiu_socket(tmp_path, replacement):
    from kairos_runtime.docker_backend.worker_admin import _serve

    endpoint = tmp_path / "worker.sock"
    target = tmp_path / "target"
    target.write_text("preservar", encoding="utf-8")
    original_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    class StopAfterReplacement:
        def is_set(self):
            original = endpoint.lstat()
            endpoint.unlink()
            if replacement == "file":
                endpoint.write_text("preservar", encoding="utf-8")
            elif replacement == "socket":
                other.bind(str(endpoint))
                created = endpoint.lstat()
                assert created.st_uid == original.st_uid
                assert (created.st_dev, created.st_ino) != (original.st_dev, original.st_ino)
            else:
                endpoint.symlink_to(target)
            return True

        def set(self):
            pass

    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as other, _preserve_signals():
        with pytest.raises(PermissionError):
            _serve(endpoint, os.getuid(), SimpleNamespace(stopped=StopAfterReplacement()))
        if replacement == "socket":
            assert endpoint.is_socket()
        elif replacement == "symlink":
            assert endpoint.is_symlink()
            assert target.read_text(encoding="utf-8") == "preservar"
        else:
            assert endpoint.read_text(encoding="utf-8") == "preservar"
    assert all(signal.getsignal(sig) is handler for sig, handler in original_handlers.items())


def test_encerramento_remove_socket_original(tmp_path):
    from kairos_runtime.docker_backend.worker_admin import _serve

    stopped = threading.Event()
    stopped.set()
    endpoint = tmp_path / "worker.sock"
    original_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    with _preserve_signals():
        _serve(endpoint, os.getuid(), SimpleNamespace(stopped=stopped))
    assert all(signal.getsignal(sig) is handler for sig, handler in original_handlers.items())
    assert not endpoint.exists()
