"""E4.3: limites por backend, vaga pesada, orçamento, cancelamento em árvore e pausa."""

import pytest
from task_support import PRINCIPAL, make_delegation

from kairos_integration.task_scope import DelegationDenied


@pytest.fixture
def delegation(tmp_path):
    return make_delegation(tmp_path)


def _refused(delegation, code, **fields):
    before = (delegation.count("runtime_tasks"), delegation.count("audit_runs"))
    with pytest.raises(DelegationDenied) as denied:
        delegation.delegate(**fields)
    assert denied.value.code == code
    assert (delegation.count("runtime_tasks"), delegation.count("audit_runs")) == before


# -- limites declarados por backend ------------------------------------------


def test_profile_needing_a_limit_the_backend_does_not_enforce_is_refused(delegation):
    from dataclasses import replace

    from kairos_integration.task_limits import AUDIT_COLLECTOR

    observed_only = replace(
        AUDIT_COLLECTOR,
        enforced=AUDIT_COLLECTOR.enforced - {"timeout_seconds"},
        observed=AUDIT_COLLECTOR.observed | {"timeout_seconds"},
    )
    delegation.service._backend = observed_only
    _refused(delegation, "limit_unenforceable")
    assert delegation.delegated_grants() == []


def test_runtime_task_profile_is_unavailable_while_codex_only_observes_tool_calls():
    from kairos_integration.task_limits import (
        CODEX_RUNTIME,
        RUNTIME_READ_ONLY,
        missing_enforcement,
    )

    missing = missing_enforcement(RUNTIME_READ_ONLY, CODEX_RUNTIME)
    assert "tool_calls" in missing
    assert "tool_calls" not in CODEX_RUNTIME.enforced


def test_status_reports_observed_usage_and_unknown_limits_explicitly(delegation):
    task = delegation.delegate()
    status = delegation.service.status(
        task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert status.usage["elapsed_seconds"] >= 0
    assert "memory_bytes" in status.unknown
    assert not set(status.usage) & set(status.unknown)


# -- vaga pesada global -------------------------------------------------------


def _slot(delegation):
    with delegation.db() as db:
        return dict(db.execute("SELECT * FROM task_heavy_slot").fetchone())


def _hold_collection(delegation, monkeypatch):
    """Segura a coleta dentro da captura real até o teste liberar."""
    import threading

    entered, release = threading.Event(), threading.Event()
    capture = delegation.authority.capture

    def held(*args, **kwargs):
        entered.set()
        assert release.wait(20)
        return capture(*args, **kwargs)

    monkeypatch.setattr(delegation.authority, "capture", held)
    return entered, release


def test_running_collection_holds_the_global_slot_and_releases_it(delegation, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    entered, release = _hold_collection(delegation, monkeypatch)
    before = _slot(delegation)["generation"]
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(delegation.delegate)
        assert entered.wait(20)
        held = _slot(delegation)
        assert held["source_kind"] == "audit_run" and held["generation"] == before + 1
        # Segunda admissão pesada recusada sem gravar; controles não disputam a vaga.
        with pytest.raises(Exception, match="capacity_unavailable"):
            delegation.delegate()
        assert delegation.count("runtime_tasks") == 2  # pai + primeiro filho
        release.set()
        task = future.result(20)
    assert _slot(delegation)["source_id"] is None
    assert held["source_id"] == task.audit_run_id


def test_slot_held_by_another_backend_refuses_every_heavy_admission(delegation):
    from uuid import uuid4

    from kairos_security.service import AuditRunFailed, AuditService

    with delegation.db() as db, db:
        db.execute(
            "UPDATE task_heavy_slot SET generation=generation+1,source_kind='runtime_turn',"
            "source_id='turno-pesado',holder='runtime:broker',acquired_at=1 WHERE slot=1"
        )
    _refused(delegation, "capacity_unavailable")
    audit = AuditService(delegation.authority, delegation.state, anchor=delegation.anchor)
    with pytest.raises(AuditRunFailed, match="audit_capacity_unavailable"):
        audit.submit(
            principal=PRINCIPAL,
            idempotency_key=str(uuid4()),
            project=delegation.project,
            revision=delegation.revision,
            grant=delegation.selectors["grant"],
        )
    assert delegation.count("audit_runs") == 0
    with delegation.db() as db, db:
        db.execute(
            "UPDATE task_heavy_slot SET source_kind=NULL,source_id=NULL,holder=NULL,"
            "acquired_at=NULL WHERE slot=1"
        )
    assert delegation.delegate().audit_run_id


class _Crash(BaseException):
    """Morte do processo no meio do efeito."""


def test_crash_during_effect_reconciles_and_frees_the_slot_without_redispatch(
    delegation, monkeypatch
):
    calls = []
    capture = delegation.authority.capture

    def counted(*args, **kwargs):
        calls.append(None)
        return capture(*args, **kwargs)

    monkeypatch.setattr(delegation.authority, "capture", counted)

    def crash(*_args, **_kwargs):
        raise _Crash()

    with monkeypatch.context() as dying:
        dying.setattr(delegation.service._audit, "_run_snapshot", crash)
        with pytest.raises(_Crash):
            delegation.delegate("efeito-incerto")
    held = _slot(delegation)
    assert held["source_kind"] == "audit_run"
    # Reinício: a repetição devolve a referência sem novo despacho.
    task = delegation.delegate("efeito-incerto")
    assert held["source_id"] == task.audit_run_id and calls == []
    status = delegation.service.status(
        task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert status.state == "interrupted"
    assert _slot(delegation)["source_id"] is None
    assert delegation.delegate().audit_run_id != task.audit_run_id
    assert len(calls) == 1


# -- orçamento do pai ---------------------------------------------------------


def _parent_with(delegation, key, session="spare", **limits):
    from task_support import parent_scope

    scope = parent_scope(
        delegation.project,
        delegation.revision,
        limits={"timeout_seconds": 60, **limits},
        budget=False,
    )
    return delegation.runtime_task(session, key, scope=scope)


def test_parent_without_explicit_budget_does_not_delegate(delegation):
    parent = _parent_with(delegation, "sem-orcamento")
    _refused(delegation, "budget_unavailable", parent_id=parent.id)


def test_children_budget_is_enforced_and_repetition_does_not_consume_it(delegation):
    parent = _parent_with(delegation, "dois-filhos", budget_children=2, budget_heavy_seconds=10_000)
    first = delegation.delegate("primeiro", parent_id=parent.id)
    delegation.delegate("segundo", parent_id=parent.id)
    _refused(delegation, "budget_exhausted", parent_id=parent.id)
    assert delegation.delegate("primeiro", parent_id=parent.id) == first


def test_heavy_seconds_budget_counts_each_child_timeout(delegation):
    parent = _parent_with(delegation, "pouco-tempo", budget_children=10, budget_heavy_seconds=100)
    child = delegation.delegate(parent_id=parent.id)
    assert child.scope.limits["timeout_seconds"] == 60
    _refused(delegation, "budget_exhausted", parent_id=parent.id)
    smaller = delegation.delegate(parent_id=parent.id, limits=(("timeout_seconds", 40.0),))
    assert smaller.scope.limits["timeout_seconds"] == 40
    assert "budget_children" not in smaller.scope.limits


# -- cancelamento em árvore ---------------------------------------------------


def _tree(delegation, root):
    return delegation.service.tree_status(
        root.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )


def _cancel(delegation, root):
    return delegation.service.cancel_tree(
        root.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )


def test_tree_cancellation_confirms_only_after_every_member_is_inactive(delegation, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    done = delegation.delegate()
    entered, release = _hold_collection(delegation, monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(delegation.delegate)
        assert entered.wait(20)
        _cancel(delegation, delegation.parent)
        _cancel(delegation, delegation.parent)
        tree = _tree(delegation, delegation.parent)
        assert (tree.state, tree.cancel_requested) == ("running", True)
        assert tree.members[delegation.parent.id] == "cancelled"
        assert tree.members[done.id] in {"succeeded", "failed"}
        _refused(delegation, "parent_cancelling")
        release.set()
        held = future.result(20)
    assert _tree(delegation, delegation.parent).members[held.id] == "cancelled"
    final = _tree(delegation, delegation.parent)
    assert (final.state, final.cancel_requested) == ("cancelled", True)
    with delegation.db() as db:
        assert db.execute("SELECT COUNT(*) FROM task_cancel_requests").fetchone()[0] == 1
    assert _slot(delegation)["source_id"] is None


def test_cancellation_during_runtime_approval_waits_for_the_runtime(delegation):
    calls = []
    delegation.service._runtime_cancel = lambda session, turn: calls.append((session, turn))
    delegation.set_turn_state(delegation.parent, "waiting_approval")
    _cancel(delegation, delegation.parent)
    assert calls == [("parent", delegation.parent.turn_id)]
    tree = _tree(delegation, delegation.parent)
    assert (tree.state, tree.cause) == ("running", "cancel_pending")
    # O runtime canônico confirma o cancelamento com inatividade.
    delegation.set_turn_state(delegation.parent, "cancelled")
    assert _tree(delegation, delegation.parent).state == "cancelled"


def test_restart_resumes_pending_cancellation_without_new_dispatch(delegation, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    entered, release = _hold_collection(delegation, monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(delegation.delegate, "filho-pendente")
        assert entered.wait(20)
        audit_cancel = delegation.service._audit.cancel

        def die(*_args, **_kwargs):
            raise _Crash()

        delegation.service._audit.cancel = die
        with pytest.raises(_Crash):
            _cancel(delegation, delegation.parent)
        delegation.service._audit.cancel = audit_cancel
        # Intenção gravada antes da entrega; o reinício entrega aos alvos ativos.
        delegation.service.resume_cancellations(
            principal=PRINCIPAL, grant=delegation.selectors["grant"]
        )
        release.set()
        child = future.result(20)
    assert _tree(delegation, delegation.parent).members[child.id] == "cancelled"
    assert delegation.delegate("filho-pendente") == child
    assert _tree(delegation, delegation.parent).state == "cancelled"


# -- kill switch ----------------------------------------------------------------


def test_kill_switch_refuses_task_admissions_and_cancels_controlled_executions(
    delegation, monkeypatch, tmp_path
):
    from concurrent.futures import ThreadPoolExecutor

    from kairos_runtime import RuntimeErrorInfo
    from kairos_security.events import read_security_events
    from kairos_state.repositories.runtime import RuntimeRepository

    home = tmp_path / "eventos"
    delegation.service._events_home = home
    entered, release = _hold_collection(delegation, monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(delegation.delegate, "em-execucao")
        assert entered.wait(20)
        control = delegation.service.pause_admissions(operator="local:admin", reason="incident")
        assert delegation.service.pause_admissions(operator="local:admin", reason="incident")
        assert control.paused and control.changed_by == "local:admin"
        _refused(delegation, "admissions_paused")
        with pytest.raises(RuntimeErrorInfo, match="pausad"):
            delegation.runtime_task("runtime-child", "durante-pausa")
        # Turno interativo não é execução controlada: segue admitido.
        with delegation.db() as db:
            assert RuntimeRepository(db).admit("spare", "interativo", "olá")
        release.set()
        running = future.result(20)
    assert delegation.delegate("em-execucao") == running
    tree = delegation.service.tree_status(
        delegation.parent.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert tree.cancel_requested and tree.state == "cancelled"
    assert tree.members[running.id] == "cancelled"
    resumed = delegation.service.resume_admissions(operator="local:admin", reason="incident")
    assert not resumed.paused
    other = delegation.runtime_task("runtime-child", "depois-da-pausa", parent=None)
    assert other.turn_id
    events = [
        (event["result"], event["reason"])
        for event in read_security_events(home)["events"]
        if event["code"] == "task.admission_control"
    ]
    assert sorted(events) == [("paused", "incident"), ("resumed", "incident")]


def test_kill_switch_reason_is_a_closed_code(delegation):
    with pytest.raises(DelegationDenied) as refused:
        delegation.service.pause_admissions(operator="local:admin", reason="texto livre")
    assert refused.value.code == "invalid_request"
    assert not delegation.service.admission_control().paused


# -- OOM do coletor real --------------------------------------------------------


def test_collector_killed_like_the_oom_killer_fails_and_frees_the_slot(delegation, monkeypatch):
    import os
    import queue
    import signal
    import subprocess

    from kairos_integration.task_service import TaskService
    from kairos_security import audit_process
    from kairos_tools.authorization import AuthorityDenied

    real = subprocess.Popen
    spawned = []

    def oom_killed(*args, **kwargs):
        proc = real(*args, **kwargs)
        spawned.append(proc)
        os.kill(proc.pid, signal.SIGKILL)
        return proc

    monkeypatch.setattr(audit_process.subprocess, "Popen", oom_killed)
    service = TaskService(delegation.authority, delegation.state, anchor=delegation.anchor)
    with pytest.raises(Exception, match="audit_execution_failed"):
        service.delegate_audit(delegation.request("oom"), ancestor_grant=delegation.ancestor)
    assert len(spawned) == 1 and spawned[0].returncode == -signal.SIGKILL
    (grant,) = delegation.delegated_grants()
    task_id = grant["task_id"]
    status = service.status(task_id, principal=PRINCIPAL, grant=delegation.selectors["grant"])
    assert (status.state, status.cause) == ("failed", "audit_execution_failed")
    assert _slot(delegation)["source_id"] is None
    with pytest.raises(AuthorityDenied):
        delegation.authority.capture(
            PRINCIPAL,
            delegation.project,
            delegation.revision,
            grant["id"],
            queue.Queue(maxsize=1),
            task=task_id,
        )
    assert (
        service.delegate_audit(delegation.request("oom"), ancestor_grant=delegation.ancestor).id
        == task_id
    )
    assert len(spawned) == 1


# -- revisão do PR #180: cancelled só com cancelamento confirmado -----------------


def _intents(delegation):
    with delegation.db() as db:
        return db.execute("SELECT COUNT(*) FROM task_cancel_requests").fetchone()[0]


def test_cancel_after_the_tree_succeeded_keeps_succeeded_and_records_nothing(delegation):
    child = delegation.delegate()
    delegation.set_turn_state(delegation.parent, "completed")
    tree = _cancel(delegation, delegation.parent)
    assert tree.state == "succeeded" and not tree.cancel_requested
    assert tree.members[child.id] in {"succeeded", "failed"}
    assert _intents(delegation) == 0


def test_cancel_after_the_tree_failed_keeps_failed(delegation, monkeypatch):
    from kairos_security import snapshot as scanner

    def broken(_snapshot):
        raise RuntimeError("detector quebrado")

    monkeypatch.setattr(scanner, "audit_snapshot", broken)
    with pytest.raises(Exception, match="audit_execution_failed"):
        delegation.delegate()
    delegation.set_turn_state(delegation.parent, "failed")
    tree = _cancel(delegation, delegation.parent)
    assert tree.state == "failed" and _intents(delegation) == 0


def test_kill_switch_does_not_label_cancelled_a_tree_that_finished_on_its_own(delegation):
    calls = []
    delegation.service._runtime_cancel = lambda session, turn: calls.append(turn)
    delegation.set_turn_state(delegation.parent, "waiting_approval")
    delegation.service.pause_admissions(operator="local:admin", reason="incident")
    assert calls == [delegation.parent.turn_id]
    # O runtime não cancelou: o turno terminou normalmente antes de ver o pedido.
    delegation.set_turn_state(delegation.parent, "completed")
    tree = _tree(delegation, delegation.parent)
    assert tree.cancel_requested and tree.state == "succeeded"


# -- revisão do PR #180: filhos runtime passam pelo orçamento e pelos limites ----


def test_runtime_child_is_refused_by_the_parent_budget(delegation):
    from kairos_runtime import RuntimeErrorInfo

    parent = _parent_with(delegation, "um-filho", budget_children=1, budget_heavy_seconds=10_000)
    delegation.delegate(parent_id=parent.id)
    with pytest.raises(RuntimeErrorInfo, match="orçamento"):
        delegation.runtime_task("runtime-child", "segundo", parent=parent.id)
    without = _parent_with(delegation, "sem-orcamento-runtime", session="runtime-grandchild")
    with pytest.raises(RuntimeErrorInfo, match="orçamento"):
        delegation.runtime_task("runtime-child", "sem-orcamento", parent=without.id)
    assert delegation.count("runtime_tasks") == 4  # raiz da fixture, dois pais e um filho


def test_runtime_child_needs_limits_the_codex_backend_enforces(delegation):
    from kairos_runtime import RuntimeErrorInfo

    with pytest.raises(RuntimeErrorInfo, match="enforcer"):
        delegation.runtime_task("runtime-child", "filho-runtime", parent=delegation.parent.id)
    assert delegation.count("runtime_tasks") == 1


def test_kill_switch_isolates_a_failing_root_and_keeps_going(delegation, tmp_path):
    from kairos_security.events import read_security_events

    home = tmp_path / "eventos-pausa"
    delegation.service._events_home = home
    other = delegation.runtime_task("spare", "outra-raiz")
    deliver = delegation.service._deliver_cancel

    def flaky(root_id, principal, grant):
        if root_id == delegation.parent.id:
            raise OSError("/caminho/privado indisponível")
        return deliver(root_id, principal, grant)

    delegation.service._deliver_cancel = flaky
    control = delegation.service.pause_admissions(operator="local:admin", reason="incident")
    assert control.paused and control.failures == (delegation.parent.id,)
    tree = delegation.service.tree_status(
        other.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert tree.state == "cancelled"
    events = [
        (event["result"], event["reason"])
        for event in read_security_events(home)["events"]
        if event["code"] == "task.admission_control"
    ]
    assert sorted(events) == [("cancel_failed", "cancel_delivery_failed"), ("paused", "incident")]
    journal = "".join(path.read_text() for path in home.rglob("*") if path.is_file())
    assert "/caminho/privado" not in journal


# -- revisão do PR #180: mutações sobreviventes ---------------------------------


def test_admission_clears_a_slot_left_by_a_finished_collection(delegation):
    done = delegation.delegate()
    with delegation.db() as db, db:
        db.execute(
            "UPDATE task_heavy_slot SET generation=generation+1,source_kind='audit_run',"
            "source_id=?,holder='collector:resto',acquired_at=1 WHERE slot=1",
            (done.audit_run_id,),
        )
    assert delegation.delegate().audit_run_id != done.audit_run_id
    assert _slot(delegation)["source_id"] is None


def test_restore_reopening_releases_the_slot_of_an_interrupted_collection(tmp_path, monkeypatch):
    from contextlib import closing
    from uuid import uuid4

    from test_audit_recovery import installation as _installation

    from kairos_state import connect

    _authority, selectors, state, service, recovery = _installation.__wrapped__(tmp_path)

    def stopped(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(service, "_collect", stopped)
    with pytest.raises(KeyboardInterrupt):
        service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    with closing(connect(state)) as db:
        assert db.execute("SELECT source_kind FROM task_heavy_slot").fetchone()[0] == "audit_run"
    recovery.reopen(recovery.prepare())
    with closing(connect(state)) as db:
        assert db.execute("SELECT source_id FROM task_heavy_slot").fetchone()[0] is None


def test_tree_of_another_operator_is_not_visible_nor_cancellable(delegation):
    for operation in (delegation.service.tree_status, delegation.service.cancel_tree):
        with pytest.raises(DelegationDenied) as refused:
            operation(delegation.parent.id, principal="outro", grant=delegation.selectors["grant"])
        assert refused.value.code == "reference_denied"
    assert _intents(delegation) == 0


def test_pause_between_precheck_and_admission_is_honoured_in_the_transaction(delegation):
    precheck = delegation.service._tasks.precheck_parent

    def pause_after_precheck(request):
        precheck(request)
        delegation.service._tasks.set_admission_control(
            paused=True, operator="local:admin", reason="incident"
        )

    delegation.service._tasks.precheck_parent = pause_after_precheck
    _refused(delegation, "admissions_paused")
    assert _slot(delegation)["source_id"] is None and delegation.delegated_grants() == []


# -- E4.3-fup: precedência do estado do pai na árvore cancelada -------------------


def _child_cancelled_by_intent_with_dispatched_parent(delegation, monkeypatch):
    """Pai já despachado (em aprovação) e um filho em coleta; cancela a árvore."""
    from concurrent.futures import ThreadPoolExecutor

    delegation.service._runtime_cancel = lambda session, turn: None
    delegation.set_turn_state(delegation.parent, "waiting_approval")
    entered, release = _hold_collection(delegation, monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(delegation.delegate)
        assert entered.wait(20)
        _cancel(delegation, delegation.parent)
        release.set()
        child = future.result(20)
    assert _tree(delegation, delegation.parent).members[child.id] == "cancelled"
    return child


@pytest.mark.parametrize("parent_end", ["failed", "interrupted"])
def test_parent_terminal_other_than_success_prevails_over_a_cancelled_child(
    delegation, monkeypatch, parent_end
):
    _child_cancelled_by_intent_with_dispatched_parent(delegation, monkeypatch)
    delegation.set_turn_state(delegation.parent, parent_end)
    tree = _tree(delegation, delegation.parent)
    assert tree.cancel_requested and tree.state == parent_end


def test_parent_succeeded_with_a_child_cancelled_by_intent_is_cancelled(delegation, monkeypatch):
    _child_cancelled_by_intent_with_dispatched_parent(delegation, monkeypatch)
    delegation.set_turn_state(delegation.parent, "completed")
    assert _tree(delegation, delegation.parent).state == "cancelled"


def test_parent_cancelled_by_the_intent_is_cancelled(delegation):
    delegation.delegate()
    tree = _cancel(delegation, delegation.parent)
    assert tree.members[delegation.parent.id] == "cancelled"
    assert tree.state == "cancelled"


# -- E4.3-fup: mutações sobreviventes ---------------------------------------------


def _child_cancelled_on_its_own(delegation, monkeypatch):
    """Filho cancelado pelo próprio operador, sem intenção de árvore."""
    from concurrent.futures import ThreadPoolExecutor

    from kairos_security.service import AuditService

    audit = AuditService(delegation.authority, delegation.state, anchor=delegation.anchor)
    entered, release = _hold_collection(delegation, monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(delegation.delegate)
        assert entered.wait(20)
        with delegation.db() as db:
            (run_id,) = db.execute(
                "SELECT id FROM audit_runs WHERE execution_state='running'"
            ).fetchone()
        audit.cancel(run_id, principal=PRINCIPAL, grant=delegation.selectors["grant"])
        release.set()
        child = future.result(20)
    assert _tree(delegation, delegation.parent).members[child.id] == "cancelled"
    return child


def test_child_cancelled_on_its_own_then_parent_done_cancel_is_a_no_op(delegation, monkeypatch):
    _child_cancelled_on_its_own(delegation, monkeypatch)
    delegation.set_turn_state(delegation.parent, "completed")
    tree = _cancel(delegation, delegation.parent)
    assert tree.state == "succeeded" and not tree.cancel_requested
    assert _intents(delegation) == 0


def test_child_cancelled_before_the_intent_does_not_count(delegation, monkeypatch):
    _child_cancelled_on_its_own(delegation, monkeypatch)
    # O pai ainda está ativo (despachado): a intenção é gravada...
    delegation.service._runtime_cancel = lambda session, turn: None
    delegation.set_turn_state(delegation.parent, "waiting_approval")
    assert _cancel(delegation, delegation.parent).cancel_requested
    # ...mas o pai conclui normalmente, e o filho cancelado antes não conta.
    delegation.set_turn_state(delegation.parent, "completed")
    assert _tree(delegation, delegation.parent).state == "succeeded"


def _enforcing_codex(monkeypatch):
    """Backend de teste que impõe os limites do perfil runtime, isolando as
    outras regras da admissão de filho runtime."""
    from dataclasses import replace

    from kairos_integration import task_limits

    monkeypatch.setattr(
        task_limits,
        "CODEX_RUNTIME",
        replace(
            task_limits.CODEX_RUNTIME,
            enforced=frozenset(task_limits.required_limits(task_limits.RUNTIME_READ_ONLY)),
        ),
    )


def test_runtime_grandchild_is_refused_by_depth(delegation, monkeypatch):
    from kairos_runtime import RuntimeErrorInfo

    _enforcing_codex(monkeypatch)
    child = delegation.runtime_task("runtime-child", "filho", parent=delegation.parent.id)
    assert child.parent_id == delegation.parent.id
    with pytest.raises(RuntimeErrorInfo, match="pai"):
        delegation.runtime_task("runtime-grandchild", "neto", parent=child.id)
    # Um filho gravado com direito de delegar (estado adulterado ou legado):
    # só a checagem de profundidade barra o neto.
    claims = delegation.legacy_runtime_child(
        "spare", "filho-que-delega", delegation.parent.id, can_delegate=True
    )
    with pytest.raises(RuntimeErrorInfo, match="pai"):
        delegation.runtime_task("runtime-grandchild", "neto-2", parent=claims.id)
    assert delegation.count("runtime_tasks") == 3


def test_runtime_child_without_timeout_is_refused_by_the_budget(delegation, monkeypatch):
    from task_support import TEST_BUDGET, parent_scope

    from kairos_runtime import RuntimeErrorInfo

    _enforcing_codex(monkeypatch)
    no_timeout = parent_scope(delegation.project, delegation.revision, limits=dict(TEST_BUDGET))
    assert "timeout_seconds" not in no_timeout.limits
    parent = delegation.runtime_task("spare", "pai-sem-prazo", scope=no_timeout)
    with pytest.raises(RuntimeErrorInfo, match="orçamento"):
        delegation.runtime_task(
            "runtime-child", "filho-sem-prazo", parent=parent.id, scope=no_timeout
        )
    assert delegation.count("runtime_tasks") == 2
