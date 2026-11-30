import asyncio
import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import replace

import pytest

from kairos_integration.turn_ownership import (
    LeaseAcquireResult,
    SessionTurnOwnership,
    SQLiteAsyncTurnLeaseBackend,
)
from kairos_state.connection import connect, initialize_schema
from kairos_state.repositories import chat_approvals
from kairos_state.repositories.chat_approvals import (
    ChatApprovalCapacity,
    ChatApprovalDenied,
    ChatApprovalLedger,
    TurnLeaseFence,
)
from kairos_tools.protected_chat_create import TEMPLATE, ProtectedChatCreate

_KEY = b"chave exclusiva de teste" * 2
_SESSION = "protected-fixture"


class Harness:
    def __init__(self, tmp_path):
        self.db = tmp_path / "state.db"
        with closing(connect(self.db)) as db:
            initialize_schema(db)
        self.root = tmp_path / "private-target"
        self.root.mkdir(mode=0o700)
        (self.root / "folder").mkdir(mode=0o700)
        self.file = self.root / "folder" / "note.md"
        self.backend = SQLiteAsyncTurnLeaseBackend(self.db)
        self.ledger = ChatApprovalLedger(self.db)
        self.ledger.initialize()
        self.writer = ProtectedChatCreate(self.ledger, _KEY)

    def activate(self, holder="worker"):
        lease = self.acquire(holder)
        self.target = self.writer.register(
            _SESSION, self.root, "folder/note.md", expires_at=time.time() + 3600
        )
        self.turn = self.ledger.attach(lease)

    def acquire(self, holder):
        result = asyncio.run(self.backend.try_acquire(_SESSION, "web", holder, ttl_seconds=300))
        assert result.result is LeaseAcquireResult.ACQUIRED
        return TurnLeaseFence(_SESSION, holder)

    def approved(self):
        request = self.writer.prepare(self.turn, self.target, TEMPLATE)
        self.ledger.decide(self.turn, request.id, "allow")
        return request

    def state(self, request):
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute(
                "SELECT state FROM chat_write_intents WHERE id=?", (request.id,)
            ).fetchone()
        assert row is not None
        return row[0]


@pytest.fixture
def workspace(tmp_path):
    return Harness(tmp_path)


def test_claim_usa_o_fence_do_ownership_e_grava_so_template(workspace):
    async def scenario():
        ownership = SessionTurnOwnership(workspace.backend)
        async with ownership.acquire(_SESSION, "web") as lease:
            assert lease is not None
            target = workspace.writer.register(
                _SESSION, workspace.root, "folder/note.md", expires_at=time.time() + 3600
            )
            turn = workspace.ledger.attach(lease)
            sentinel = b"ARGUMENTO_PRIVADO_NAO_PERSISTIDO"
            with pytest.raises(ChatApprovalDenied):
                workspace.writer.prepare(turn, target, sentinel)
            request = workspace.writer.prepare(turn, target, TEMPLATE)
            assert workspace.state(request) == "pending" and not workspace.file.exists()
            workspace.ledger.decide(turn, request.id, "allow")
            assert workspace.state(request) == "allowed" and not workspace.file.exists()
            assert workspace.writer.execute(turn, request.id, target) == "succeeded"
            with pytest.raises(ChatApprovalDenied):
                workspace.writer.execute(turn, request.id, target)
            assert workspace.file.read_bytes() == TEMPLATE
            assert workspace.file.stat().st_mode & 0o777 == 0o600
            assert workspace.state(request) == "succeeded"
            with closing(sqlite3.connect(workspace.db)) as db:
                dump = "\n".join(db.iterdump())
            assert sentinel.decode() not in dump and TEMPLATE.decode().strip() not in dump
            assert str(workspace.root) not in dump

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "change", ["deny", "revoke", "disconnect", "different_holder", "grant_changed"]
)
def test_mudanca_antes_do_claim_impede_efeito(workspace, change):
    workspace.activate()
    turn = workspace.turn
    if change == "deny":
        request = workspace.writer.prepare(turn, workspace.target, TEMPLATE)
        workspace.ledger.decide(turn, request.id, "deny")
    else:
        request = workspace.approved()
    if change == "revoke":
        workspace.ledger.revoke(_SESSION)
    elif change == "disconnect":
        workspace.ledger.disconnect(turn)
        with pytest.raises(ChatApprovalDenied):
            workspace.ledger.attach(turn.lease)
    elif change == "different_holder":
        asyncio.run(workspace.backend.release(_SESSION, turn.lease.holder))
        workspace.turn = workspace.ledger.attach(workspace.acquire("novo-dono"))
        with pytest.raises(ChatApprovalDenied):
            workspace.writer.execute(workspace.turn, request.id, workspace.target)
    elif change == "grant_changed":
        workspace.writer.register(
            _SESSION, workspace.root, "folder/note.md", expires_at=time.time() + 3600
        )
    with pytest.raises(ChatApprovalDenied):
        workspace.writer.execute(turn, request.id, workspace.target)
    workspace.ledger.reconcile()
    assert workspace.state(request) == (
        "denied" if change == "deny" else "interrupted_not_executed"
    )
    assert not workspace.file.exists()


@pytest.mark.parametrize("kind", ["regular", "symlink", "hardlink"])
def test_criacao_concorrente_nunca_substitui_entrada(workspace, tmp_path, kind):
    workspace.activate()
    request = workspace.approved()
    other = tmp_path / "other"
    other.write_bytes(b"preservar")
    if kind == "regular":
        workspace.file.write_bytes(b"preservar")
    elif kind == "symlink":
        workspace.file.symlink_to(other)
    else:
        workspace.file.hardlink_to(other)
    before = workspace.file.lstat().st_ino
    assert workspace.writer.execute(workspace.turn, request.id, workspace.target) == "not_executed"
    assert workspace.state(request) == "not_executed"
    assert workspace.file.lstat().st_ino == before
    assert workspace.file.read_bytes() == other.read_bytes() == b"preservar"


def test_troca_do_pai_e_do_destino_nao_consumem_autorizacao(workspace):
    workspace.activate()
    request = workspace.approved()
    other = replace(workspace.target, relative="folder/other.md")
    with pytest.raises(ChatApprovalDenied):
        workspace.writer.execute(workspace.turn, request.id, other)
    assert workspace.state(request) == "allowed"
    prior = workspace.root / "renamed"
    workspace.file.parent.rename(prior)
    workspace.file.parent.mkdir(mode=0o700)
    with pytest.raises(ChatApprovalDenied):
        workspace.writer.execute(workspace.turn, request.id, workspace.target)
    assert workspace.state(request) == "allowed"
    assert list(prior.iterdir()) == list(workspace.file.parent.iterdir()) == []


@pytest.mark.parametrize("committed", [False, True])
def test_falha_ou_resposta_perdida_no_commit_do_claim_nao_escreve(
    workspace, monkeypatch, committed
):
    workspace.activate()
    request = workspace.approved()
    transaction = workspace.ledger._transaction
    first = True

    @contextmanager
    def fail_commit():
        nonlocal first
        inject, first = first, False
        with transaction() as db:
            if inject and not committed:
                db.set_authorizer(
                    lambda action, first, *_: (
                        sqlite3.SQLITE_DENY
                        if action == sqlite3.SQLITE_TRANSACTION and first == "COMMIT"
                        else sqlite3.SQLITE_OK
                    )
                )
            yield db
        if inject and committed:
            raise sqlite3.OperationalError("retorno do commit indisponível")

    with monkeypatch.context() as failure:
        failure.setattr(workspace.ledger, "_transaction", fail_commit)
        with pytest.raises(sqlite3.Error):
            workspace.writer.execute(workspace.turn, request.id, workspace.target)
    assert not workspace.file.exists()
    with pytest.raises(ChatApprovalDenied):
        workspace.writer.execute(workspace.turn, request.id, workspace.target)
    asyncio.run(workspace.backend.release(_SESSION, workspace.turn.lease.holder))
    ChatApprovalLedger(workspace.db).reconcile()
    assert workspace.state(request) == (
        "effect_unknown" if committed else "interrupted_not_executed"
    )


def _race_create(db, turn, request, target, gate, *, outcome):
    writer = ProtectedChatCreate(ChatApprovalLedger(db), _KEY)
    gate.wait(10)
    try:
        outcome.put(writer.execute(turn, request, target))
    except (ChatApprovalDenied, sqlite3.OperationalError):
        outcome.put("refused")


def test_dois_processos_disputam_mesmo_claim(workspace):
    workspace.activate()
    request = workspace.approved()
    context = multiprocessing.get_context("spawn")
    gate, outcome = context.Barrier(3), context.Queue()
    args = (workspace.db, workspace.turn, request.id, workspace.target, gate)
    processes = [
        context.Process(target=_race_create, args=args, kwargs={"outcome": outcome})
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    try:
        gate.wait(10)
        assert {outcome.get(timeout=10), outcome.get(timeout=10)} == {"succeeded", "refused"}
        assert workspace.file.read_bytes() == TEMPLATE
        assert workspace.state(request) == "succeeded"
    finally:
        for process in processes:
            process.join(5)
            if process.is_alive():
                process.kill()
                process.join()
            assert process.exitcode == 0


def _revoke_after_claim(db, admitted, revoked):
    assert admitted.wait(10)
    ChatApprovalLedger(db).revoke(_SESSION)
    revoked.set()


def test_revogacao_em_outro_processo_apos_claim_nao_desfaz_admissao(workspace, monkeypatch):
    from kairos_tools import protected_chat_create

    workspace.activate()
    request = workspace.approved()
    context = multiprocessing.get_context("spawn")
    admitted, revoked = context.Event(), context.Event()
    process = context.Process(target=_revoke_after_claim, args=(workspace.db, admitted, revoked))
    create_file = protected_chat_create._create_file

    def after_claim(*args):
        assert workspace.state(request) == "claimed" and not workspace.file.exists()
        admitted.set()
        assert revoked.wait(10)
        return create_file(*args)

    process.start()
    try:
        monkeypatch.setattr(protected_chat_create, "_create_file", after_claim)
        assert workspace.writer.execute(workspace.turn, request.id, workspace.target) == "succeeded"
        assert workspace.file.read_bytes() == TEMPLATE
    finally:
        process.join(5)
        if process.is_alive():
            process.kill()
            process.join()
        assert process.exitcode == 0


def test_commit_do_recibo_falha_apos_escrita_sem_replay(workspace, monkeypatch):
    workspace.activate()
    request = workspace.approved()
    transaction = workspace.ledger._transaction
    writes = 0

    @contextmanager
    def reject_receipt():
        nonlocal writes
        writes += 1
        with transaction() as db:
            if writes == 2:
                db.set_authorizer(
                    lambda action, first, *_: (
                        sqlite3.SQLITE_DENY
                        if action == sqlite3.SQLITE_TRANSACTION and first == "COMMIT"
                        else sqlite3.SQLITE_OK
                    )
                )
            yield db

    with monkeypatch.context() as failure:
        failure.setattr(workspace.ledger, "_transaction", reject_receipt)
        assert (
            workspace.writer.execute(workspace.turn, request.id, workspace.target)
            == "effect_unknown"
        )
    assert workspace.state(request) == "claimed" and workspace.file.read_bytes() == TEMPLATE
    asyncio.run(workspace.backend.release(_SESSION, workspace.turn.lease.holder))
    workspace.ledger.reconcile()
    assert workspace.state(request) == "effect_unknown"


def _crash_after_write(db, turn, request, target, path):
    original = os.write

    def partial(fd, data):
        if os.fstat(fd).st_ino == path.stat().st_ino:
            original(fd, data[:2])
            os._exit(91)
        return original(fd, data)

    os.write = partial
    ProtectedChatCreate(ChatApprovalLedger(db), _KEY).execute(turn, request, target)


def test_crash_apos_criacao_parcial_reconcilia_sem_reexecutar(workspace):
    workspace.activate()
    request = workspace.approved()
    context = multiprocessing.get_context("spawn")
    process = context.Process(
        target=_crash_after_write,
        args=(workspace.db, workspace.turn, request.id, workspace.target, workspace.file),
    )
    process.start()
    process.join(10)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 91
    assert workspace.file.read_bytes() == TEMPLATE[:2] and workspace.state(request) == "claimed"
    asyncio.run(workspace.backend.release(_SESSION, workspace.turn.lease.holder))
    ChatApprovalLedger(workspace.db).reconcile()
    workspace.turn = workspace.ledger.attach(workspace.acquire("novo-dono"))
    with pytest.raises(ChatApprovalDenied):
        workspace.writer.execute(workspace.turn, request.id, workspace.target)
    assert workspace.state(request) == "effect_unknown"
    assert workspace.file.read_bytes() == TEMPLATE[:2]


@pytest.mark.parametrize("limit", ["_MAX_REQUESTS", "_MAX_RESERVED_BYTES"])
def test_teto_fecha_novos_pedidos_sem_impedir_efeito_ja_admitido(
    workspace, monkeypatch, caplog, limit
):
    workspace.activate()
    request = workspace.approved()
    reservation = chat_approvals._REQUEST_RESERVATION_BYTES
    monkeypatch.setattr(chat_approvals, limit, 1 if limit == "_MAX_REQUESTS" else reservation)
    with pytest.raises(ChatApprovalCapacity):
        workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)
    assert f"chat_approval_capacity: requests=1 reserved_bytes={reservation}" in caplog.text
    assert "states={'allowed': 1}" in caplog.text
    assert request.id not in caplog.text and _SESSION not in caplog.text
    assert workspace.target.relative not in caplog.text and TEMPLATE.decode() not in caplog.text
    assert workspace.writer.execute(workspace.turn, request.id, workspace.target) == "succeeded"


@pytest.mark.parametrize("timed_out", [False, True])
def test_disconnect_persiste_encerramento_sem_reabrir_pedido(workspace, monkeypatch, timed_out):
    workspace.activate()
    request = workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)
    read_clock = chat_approvals._Clock.read
    if timed_out:

        def after_deadline():
            now = read_clock()
            return replace(now, utc=now.utc + 91, monotonic=now.monotonic + 91)

        monkeypatch.setattr(chat_approvals._Clock, "read", after_deadline)
    expected = "expired" if timed_out else "interrupted_not_executed"
    if timed_out:
        assert workspace.ledger.status(_SESSION, request.id)["state"] == expected
        assert workspace.state(request) == "pending"  # consulta não grava transições

    workspace.ledger.disconnect(workspace.turn)
    assert workspace.state(request) == expected
    assert workspace.ledger.status(_SESSION, request.id)["state"] == expected
    with pytest.raises(ChatApprovalDenied):
        workspace.ledger.decide_web(_SESSION, request.id, "allow")
    with pytest.raises(ChatApprovalDenied):
        workspace.writer.execute(workspace.turn, request.id, workspace.target)
    assert not workspace.file.exists()


def test_retencao_libera_espaco_so_apos_janela_terminal(workspace, monkeypatch):
    workspace.activate()
    monkeypatch.setattr(chat_approvals, "_RETENTION", 10)
    monkeypatch.setattr(chat_approvals, "_MAX_REQUESTS", 2)
    old = workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)
    workspace.ledger.decide(workspace.turn, old.id, "deny")
    live = workspace.approved()

    workspace.ledger.reconcile()
    assert workspace.ledger.status(_SESSION, old.id)["state"] == "denied"
    with pytest.raises(ChatApprovalCapacity):
        workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)

    read_clock = chat_approvals._Clock.read

    def after_retention():
        now = read_clock()
        return replace(now, utc=now.utc + 11, monotonic=now.monotonic + 11)

    monkeypatch.setattr(chat_approvals._Clock, "read", after_retention)
    workspace.ledger.reconcile()
    with closing(sqlite3.connect(workspace.db)) as db:
        assert db.execute("SELECT id FROM chat_write_intents").fetchall() == [(live.id,)]
    with pytest.raises(ChatApprovalDenied):
        workspace.ledger.status(_SESSION, old.id)
    new = workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)
    assert workspace.state(new) == "pending"
    assert workspace.state(live) == "allowed"
    assert workspace.writer.execute(workspace.turn, live.id, workspace.target) == "succeeded"


def test_teto_reconcilia_expirado_sem_descartar_recibo_novo(workspace, monkeypatch):
    workspace.activate()
    monkeypatch.setattr(chat_approvals, "_MAX_REQUESTS", 1)
    monkeypatch.setattr(chat_approvals, "_RETENTION", 5)
    pending = workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)
    clock = chat_approvals._Clock.read()
    now = replace(clock, utc=clock.utc + 91, monotonic=clock.monotonic + 91)
    monkeypatch.setattr(chat_approvals._Clock, "read", lambda: now)

    with pytest.raises(ChatApprovalCapacity):
        workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)
    assert workspace.state(pending) == "expired"
    assert workspace.ledger.status(_SESSION, pending.id)["state"] == "expired"
    with pytest.raises(ChatApprovalDenied):
        workspace.ledger.decide_web(_SESSION, pending.id, "allow")
    assert not workspace.file.exists()

    now = replace(now, utc=now.utc + 6, monotonic=now.monotonic + 6)
    new = workspace.writer.prepare(workspace.turn, workspace.target, TEMPLATE)
    assert workspace.state(new) == "pending"
    with pytest.raises(ChatApprovalDenied):
        workspace.ledger.status(_SESSION, pending.id)


def _maintenance(database, action):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "kairos_state.chat_approval_maintenance",
            "--database",
            str(database),
            action,
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def _backup(database, directory):
    directory.mkdir(mode=0o700)
    snapshot = directory / "copy.db"
    snapshot.touch(mode=0o600)
    with (
        closing(sqlite3.connect(database)) as source,
        closing(sqlite3.connect(snapshot)) as copy,
    ):
        source.backup(copy)
    return snapshot


def test_restore_offline_invalida_autoridade_sem_repetir_efeito(workspace, tmp_path):
    workspace.activate()
    turn = workspace.turn
    pending = workspace.writer.prepare(turn, workspace.target, TEMPLATE)
    allowed = workspace.approved()
    denied = workspace.writer.prepare(turn, workspace.target, TEMPLATE)
    workspace.ledger.decide(turn, denied.id, "deny")
    claimed = workspace.approved()
    workspace.ledger.claim(
        turn,
        claimed.id,
        target=workspace.writer._destination(workspace.target),
        plan=workspace.writer._plan(workspace.target),
    )
    unrelated = asyncio.run(
        workspace.backend.try_acquire("legacy", "cli", "legacy-holder", ttl_seconds=300)
    )
    assert unrelated.result is LeaseAcquireResult.ACQUIRED
    snapshot = _backup(workspace.db, tmp_path / "staging")

    # Depois do backup, um allow que nele parecia sem efeito chegou a escrever.
    assert workspace.writer.execute(turn, allowed.id, workspace.target) == "succeeded"
    before = workspace.file.stat()
    receipt = _maintenance(snapshot, "prepare-restore")
    assert receipt.returncode == 0, receipt.stderr
    assert json.loads(receipt.stdout) == {"disabled_scopes": 1, "uncertain_intents": 3}

    restored = ChatApprovalLedger(snapshot)
    restored_writer = ProtectedChatCreate(restored, _KEY)
    with pytest.raises(ChatApprovalDenied):
        restored.decide_web(_SESSION, pending.id, "allow")
    with pytest.raises(ChatApprovalDenied):
        restored.attach(turn.lease)
    with pytest.raises(ChatApprovalDenied):
        restored_writer.execute(turn, allowed.id, workspace.target)
    assert workspace.state(allowed) == "succeeded"  # a origem não foi alterada
    with closing(sqlite3.connect(snapshot)) as copy:
        assert copy.execute(
            "SELECT conversation_id,holder FROM session_turn_leases"
        ).fetchall() == [("legacy", "legacy-holder")]
    assert workspace.file.read_bytes() == TEMPLATE
    assert workspace.file.stat().st_ino == before.st_ino
    assert workspace.file.stat().st_mtime_ns == before.st_mtime_ns

    history = _maintenance(snapshot, "history")
    assert history.returncode == 0, history.stderr
    entries = {entry["id"]: entry for entry in json.loads(history.stdout)}
    assert set(entries) == {pending.id, allowed.id, claimed.id, denied.id}
    for request in (pending, allowed, claimed, denied):
        entry = entries[request.id]
        assert set(entry) == {"id", "state", "expires_at", "ended_at"}
        assert entry["state"] == ("denied" if request == denied else "effect_unknown")
        assert entry["expires_at"] == request.expires_at
        assert entry["ended_at"] is not None

    reopened = SQLiteAsyncTurnLeaseBackend(snapshot)
    acquired = asyncio.run(reopened.try_acquire(_SESSION, "web", "novo-dono", ttl_seconds=300))
    assert acquired.result is LeaseAcquireResult.ACQUIRED
    regranted = restored_writer.register(
        _SESSION, workspace.root, "folder/note.md", expires_at=time.time() + 3600
    )
    new_turn = restored.attach(TurnLeaseFence(_SESSION, "novo-dono"))
    with pytest.raises(ChatApprovalDenied):
        restored_writer.execute(new_turn, allowed.id, regranted)
    assert workspace.file.stat().st_mtime_ns == before.st_mtime_ns


def test_manutencao_recusa_banco_ausente_ou_alias(tmp_path):
    target = tmp_path / "snapshot.db"
    missing = _maintenance(target, "prepare-restore")
    assert missing.returncode != 0 and not target.exists()
    assert str(target) not in missing.stderr
    target.touch(mode=0o600)
    alias = tmp_path / "alias.db"
    alias.symlink_to(target)
    assert _maintenance(alias, "prepare-restore").returncode != 0
    assert target.stat().st_size == 0
