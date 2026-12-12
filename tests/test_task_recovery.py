"""Janelas de falha da coleta delegada (tabela do desenho do TaskService)."""

import threading
import time

import pytest
from task_support import PRINCIPAL, make_delegation

from kairos_integration.task_scope import DelegationDenied
from kairos_integration.task_service import DelegationBlocked
from kairos_security import snapshot as scanner
from kairos_tools.authorization import DELEGATE_SNAPSHOT_AUDIT


@pytest.fixture
def delegation(tmp_path):
    return make_delegation(tmp_path)


def _count_captures(delegation, monkeypatch):
    calls = []
    capture = delegation.authority.capture

    def counted(*args, **kwargs):
        calls.append(args[3])
        return capture(*args, **kwargs)

    monkeypatch.setattr(delegation.authority, "capture", counted)
    return calls


def _run(delegation, run_id):
    with delegation.db() as db:
        return db.execute("SELECT * FROM audit_runs WHERE id=?", (run_id,)).fetchone()


def _after_admission(delegation, monkeypatch, action):
    """Executa `action` numa thread que disputa a autoridade durante a admissão.

    A autoridade serializa as conexões: a ação só entra depois do commit da
    admissão, e o despacho espera por ela antes de pedir o grant delegado.
    """
    admit = delegation.service._tasks.admit_audit_child
    issue = delegation.authority.issue_delegated
    worker = {}

    def admit_with_concurrent_action(*args, **kwargs):
        worker["thread"] = threading.Thread(target=action)
        worker["thread"].start()
        time.sleep(0.2)
        return admit(*args, **kwargs)

    def issue_after_action(**kwargs):
        worker["thread"].join(10)
        assert not worker["thread"].is_alive()
        return issue(**kwargs)

    monkeypatch.setattr(
        delegation.service._tasks, "admit_audit_child", admit_with_concurrent_action
    )
    monkeypatch.setattr(delegation.authority, "issue_delegated", issue_after_action)


def test_failure_before_commit_leaves_no_run_task_or_grant(delegation):
    with delegation.db() as db, db:
        db.execute(
            "CREATE TRIGGER reject_audit_task BEFORE INSERT ON runtime_tasks "
            "WHEN NEW.kind='audit' BEGIN SELECT RAISE(ABORT, 'falha injetada'); END"
        )
    before = (delegation.count("runtime_tasks"), delegation.count("audit_runs"))
    with pytest.raises(Exception, match="audit_storage_failed"):
        delegation.delegate("chave-unica")
    assert (delegation.count("runtime_tasks"), delegation.count("audit_runs")) == before
    assert delegation.delegated_grants() == []
    with delegation.db() as db, db:
        db.execute("DROP TRIGGER reject_audit_task")
    task = delegation.delegate("chave-unica")
    assert _run(delegation, task.audit_run_id)["execution_state"] in {"completed", "partial"}


@pytest.mark.parametrize(
    ("action", "code"),
    [("revoke", "grant_unavailable"), ("invalidate_policy", "generation_changed")],
)
def test_concurrent_revocation_during_admission_blocks_before_snapshot(
    delegation, monkeypatch, action, code
):
    captures = _count_captures(delegation, monkeypatch)
    if action == "revoke":
        _after_admission(
            delegation, monkeypatch, lambda: delegation.authority.revoke(delegation.ancestor)
        )
    else:
        _after_admission(delegation, monkeypatch, delegation.authority.invalidate_policy)
    with pytest.raises(DelegationBlocked) as blocked:
        delegation.delegate()
    assert blocked.value.code == code
    run = _run(delegation, blocked.value.task.audit_run_id)
    assert (run["execution_state"], run["error_code"]) == ("failed", "authority_denied")
    assert captures == [] and delegation.delegated_grants() == []


def test_deadline_passing_before_release_blocks_with_sanitized_code(delegation, monkeypatch):
    short = delegation.authority.grant(
        PRINCIPAL,
        delegation.project,
        delegation.revision,
        expires=int(time.time()) + 2,
        action=DELEGATE_SNAPSHOT_AUDIT,
    )
    captures = _count_captures(delegation, monkeypatch)
    admit = delegation.service._tasks.admit_audit_child

    def slow_commit(*args, **kwargs):
        task, created = admit(*args, **kwargs)
        time.sleep(max(0.0, task.deadline - time.time()) + 0.05)
        return task, created

    monkeypatch.setattr(delegation.service._tasks, "admit_audit_child", slow_commit)
    with pytest.raises(DelegationBlocked) as blocked:
        delegation.delegate(ancestor=short)
    assert blocked.value.code == "deadline_exceeded"
    run = _run(delegation, blocked.value.task.audit_run_id)
    assert (run["execution_state"], run["error_code"]) == ("failed", "deadline_exceeded")
    assert captures == [] and delegation.delegated_grants() == []
    status = delegation.service.status(
        blocked.value.task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert (status.state, status.cause) == ("timed_out", "deadline_exceeded")


class _Crash(BaseException):
    """Morte do processo logo depois de gravar a admissão."""


def test_uncertain_start_is_reconciled_without_new_dispatch(delegation, monkeypatch):
    captures = _count_captures(delegation, monkeypatch)

    def crash(*_args, **_kwargs):
        raise _Crash()

    with monkeypatch.context() as dying:
        dying.setattr(delegation.service, "_dispatch", crash)
        with pytest.raises(_Crash):
            delegation.delegate("chave-incerta")
    task = delegation.delegate("chave-incerta")
    assert captures == [] and delegation.delegated_grants() == []
    assert _run(delegation, task.audit_run_id)["execution_state"] == "running"

    # Um coletor que ainda detém a trava mantém a tarefa em execução.
    with delegation.authority.collector_lock(recover=True) as held:
        assert held is not None
        live = delegation.service.status(
            task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
        )
        assert live.state == "running"
    status = delegation.service.status(
        task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert (status.state, status.cause) == ("interrupted", "audit_interrupted")
    assert delegation.delegate("chave-incerta") == task
    assert captures == [] and delegation.delegated_grants() == []


def test_revocation_after_snapshot_release_interrupts_and_blocks_delivery(delegation, monkeypatch):
    inspect = scanner.audit_snapshot

    def revoke_during_analysis(snapshot):
        delegation.authority.revoke(delegation.ancestor)
        return inspect(snapshot)

    monkeypatch.setattr(scanner, "audit_snapshot", revoke_during_analysis)
    with pytest.raises(DelegationBlocked) as blocked:
        delegation.delegate()
    assert blocked.value.code == "grant_unavailable"
    task = blocked.value.task
    run = _run(delegation, task.audit_run_id)
    assert (run["execution_state"], run["error_code"]) == ("failed", "authority_denied")
    assert run["result_json"] is None
    with pytest.raises(DelegationDenied) as refused:
        delegation.service.deliver_result(task.id, principal=PRINCIPAL)
    assert refused.value.code == "grant_unavailable"


def test_public_state_follows_the_canonical_collection(delegation):
    task = delegation.delegate()
    status = delegation.service.status(
        task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    run = _run(delegation, task.audit_run_id)
    if run["execution_state"] == "completed" and '"coverage_complete": true' in run["result_json"]:
        assert status.state == "succeeded"
    else:
        assert (status.state, status.cause) == ("failed", "audit_inconclusive")
    assert status.policy_outcome == run["policy_outcome"]
    with pytest.raises(DelegationDenied):
        delegation.service.status(task.id, principal="outro", grant=delegation.selectors["grant"])


@pytest.mark.parametrize(
    ("source", "projected"),
    [
        (("running", "unknown", None, False), ("running", None)),
        (("completed", "pass", None, True), ("succeeded", None)),
        (("completed", "fail", None, True), ("succeeded", None)),
        (("partial", "fail", None, False), ("failed", "audit_inconclusive")),
        (("completed", "unknown", None, False), ("failed", "audit_inconclusive")),
        (("failed", "unknown", "deadline_exceeded", False), ("timed_out", "deadline_exceeded")),
        (("failed", "unknown", "audit_timeout", False), ("timed_out", "audit_timeout")),
        (("failed", "unknown", "authority_denied", False), ("failed", "authority_denied")),
        (
            ("interrupted", "unknown", "audit_interrupted", False),
            ("interrupted", "audit_interrupted"),
        ),
        (("cancelled", "unknown", None, False), ("cancelled", None)),
    ],
)
def test_projection_matches_the_design_table(source, projected):
    from kairos_integration.task_contract import audit_task_state

    assert audit_task_state(*source) == projected


def test_runtime_deadline_sweep_ignores_expired_audit_children(delegation):
    """O prazo do filho de coleta é imposto pelo TaskService, não pelo runtime."""
    from kairos_state.repositories.runtime import RuntimeRepository

    child = delegation.delegate()
    with delegation.db() as db:
        with db:
            db.execute("UPDATE runtime_tasks SET deadline=1 WHERE id=?", (child.id,))
        repo = RuntimeRepository(db)
        assert repo.expired_undispatched_task("parent", time.time()) is None
        assert (
            repo.settle_undispatched_task(delegation.parent.turn_id, time.time, cancel=False)
            is None
        )
        assert repo.get_turn(delegation.parent.turn_id)["state"] == "queued"
    assert _run(delegation, child.audit_run_id)["execution_state"] in {"completed", "partial"}


# -- 2ª revisão do PR #171: o grant delegado fecha com a tarefa ---------------


def _delegated_ref(delegation, task):
    (row,) = [row for row in delegation.delegated_grants() if row["task_id"] == task.id]
    return row["id"]


def _assert_grant_closed(delegation, task, delegated):
    import queue

    from kairos_tools.authorization import AuthorityDenied

    selectors = (PRINCIPAL, delegation.project, delegation.revision, delegated)
    with pytest.raises(AuthorityDenied):
        delegation.authority.capture(*selectors, queue.Queue(maxsize=1), task=task.id)
    with (
        pytest.raises(AuthorityDenied),
        delegation.authority.snapshot_access(*selectors, task=task.id),
    ):
        pass


def test_delegated_grant_closes_when_collection_completes(delegation):
    task = delegation.delegate()
    _assert_grant_closed(delegation, task, _delegated_ref(delegation, task))
    assert delegation.service.deliver_result(task.id, principal=PRINCIPAL).trusted is False


def test_delegated_grant_closes_when_collection_fails(delegation, monkeypatch):
    def broken(_snapshot):
        raise RuntimeError("detector quebrado")

    monkeypatch.setattr(scanner, "audit_snapshot", broken)
    with pytest.raises(Exception, match="audit_execution_failed"):
        delegation.delegate()
    (row,) = delegation.delegated_grants()
    task = type("T", (), {"id": row["task_id"]})
    _assert_grant_closed(delegation, task, row["id"])


def test_delegated_grant_closes_when_reconciliation_interrupts(delegation, monkeypatch):
    def crash(*_args, **_kwargs):
        raise _Crash()

    with monkeypatch.context() as dying:
        dying.setattr(delegation.service._audit, "_run_snapshot", crash)
        with pytest.raises(_Crash):
            delegation.delegate("chave-interrompida")
    task = delegation.delegate("chave-interrompida")
    delegated = _delegated_ref(delegation, task)
    status = delegation.service.status(
        task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert status.state == "interrupted"
    _assert_grant_closed(delegation, task, delegated)


def test_delegated_grant_closes_when_collection_is_cancelled(delegation, monkeypatch):
    from kairos_security.service import AuditService

    audit = AuditService(delegation.authority, delegation.state, anchor=delegation.anchor)
    capture = delegation.authority.capture

    def cancel_then_capture(*args, **kwargs):
        with delegation.db() as db:
            (run_id,) = db.execute(
                "SELECT id FROM audit_runs WHERE execution_state='running'"
            ).fetchone()
        audit.cancel(run_id, principal=PRINCIPAL, grant=delegation.selectors["grant"])
        return capture(*args, **kwargs)

    monkeypatch.setattr(delegation.authority, "capture", cancel_then_capture)
    task = delegation.delegate()
    monkeypatch.setattr(delegation.authority, "capture", capture)
    assert _run(delegation, task.audit_run_id)["execution_state"] == "cancelled"
    _assert_grant_closed(delegation, task, _delegated_ref(delegation, task))
