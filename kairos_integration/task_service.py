"""Delegação controlada de coleta estática a uma tarefa filha (E4.2).

``TaskService`` não executa nada por conta própria: ele valida a relação com o
pai, admite a tarefa e a ``AuditRun`` na mesma transação do estado e entrega a
coleta ao ``AuditService`` com um grant delegado próprio. O grant ancestral é a
concessão administrativa ``delegate_snapshot_audit``; o principal vem sempre do
backend autenticado, nunca do texto do modelo.
"""

from __future__ import annotations

import json
import math
import re
import secrets
import time
import uuid
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

from kairos_integration.task_contract import (
    ADMISSION_CONTROL_REASONS,
    MAX_DEPENDENCIES,
    MAX_REFERENCES,
    OBJECTIVE_LIMIT,
    RUNTIME_TERMINAL,
    AdmissionControl,
    AuditTask,
    AuditTaskRequest,
    ChildContext,
    ChildResult,
    SecurityConclusion,
    TaskReference,
    TaskStatus,
    TreeStatus,
    audit_task_state,
)
from kairos_integration.task_limits import AUDIT_COLLECTOR, missing_enforcement
from kairos_integration.task_scope import SNAPSHOT_STATIC, DelegationDenied
from kairos_security.audit_process import AuditProcessFailed, validate_report
from kairos_security.service import AuditRunFailed, AuditService, _storage_errors, stored_outcome
from kairos_state import connect
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_state.repositories.tasks import TaskRepository
from kairos_tools.authorization import (
    AUDIT_COLLECTOR_ADAPTER,
    READ_SNAPSHOT,
    AuditAuthority,
    AuthorityDenied,
    AuthorityNotMigrated,
    DelegationAncestor,
    scope_digest,
)

__all__ = ["DelegationBlocked", "TaskService"]

_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


class _Bound:
    """Vista mínima da tarefa gravada para classificar uma recusa da autoridade."""

    __slots__ = ("deadline", "generation")

    def __init__(self, row):
        self.deadline = row["deadline"]
        self.generation = row["authority_generation"]


def _frozen(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _frozen(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_frozen(item) for item in value)
    return value


def _recorded_child(child) -> tuple[str, str | None, str | None]:
    """``(estado, política, causa)`` de um filho pelo registro gravado da coleta."""
    if child["execution_state"] == "running":
        return "running", None, None
    # Mesma decodificação protegida da leitura do serviço: registro ilegível
    # vira ``failed``/``audit_result_corrupt`` e a conclusão fica
    # ``inconclusive``. O contrato continua validado abaixo (``output_invalid``).
    execution_state, policy_outcome, result, error_code = stored_outcome(
        child["execution_state"],
        child["policy_outcome"],
        child["error_code"],
        child["result_json"],
        run_id=child["run_id"],
        contract=False,
    )
    coverage = bool(result and result.get("coverage_complete"))
    state, cause = audit_task_state(execution_state, policy_outcome, error_code, coverage)
    if state != "succeeded":
        return state, None, cause or state
    # Redundante com a FK composta e com ``status`` em operação normal; cobre o
    # intervalo entre o laço de ``status`` e a transação do snapshot (registro
    # restaurado/adulterado sem ``foreign_keys``): nunca vira evidência.
    if not child["bound"]:
        return state, None, "reference_denied"
    try:
        _state, outcome, _data = validate_report(execution_state, policy_outcome, result)
    except (AuditProcessFailed, ValueError):
        return state, None, "output_invalid"
    return state, outcome, None


def _conclusion(task_id: str, root, children) -> SecurityConclusion:
    """Veredito sobre pai e filhos já lidos numa única transação."""
    parent_state = RUNTIME_TERMINAL.get(root["turn_state"], "running")
    causes, references, outcomes = [], [], []
    if parent_state not in ("running", "succeeded"):
        causes.append((task_id, parent_state))
    children_pending = _collect_children(children, causes, references, outcomes)
    if not children and parent_state != "running":
        causes.append((task_id, "no_collection"))
    verdict = _verdict(parent_state == "running" or children_pending, causes, outcomes)
    return SecurityConclusion(task_id, verdict, tuple(causes), tuple(references))


def _collect_children(children, causes, references, outcomes) -> bool:
    """Separa causas, referências e desfechos; devolve se algum filho segue ativo."""
    pending = False
    for child in children:
        state, outcome, cause = _recorded_child(child)
        if state == "running":
            pending = True
        elif cause is not None:
            causes.append((child["id"], cause))
        else:
            references.append((child["id"], child["run_id"]))
            outcomes.append(outcome)
    return pending


def _verdict(pending: bool, causes, outcomes) -> str:
    if pending:
        return "pending"
    if causes:
        return "inconclusive"
    if all(outcome == "pass" for outcome in outcomes):
        return "no_blocking_findings"
    return "blocking_findings"


def _active(member) -> bool:
    if member["kind"] == "audit":
        return member["run_state"] == "running"
    return member["turn_state"] not in RUNTIME_TERMINAL


#: Terminais do pai que prevalecem sobre filhos cancelados: o desenho manda o
#: terminal do pai diferente de sucesso valer para a árvore.
_PARENT_PREVAILS = frozenset({"failed", "interrupted", "timed_out"})


def _cancelled_tree_state(root_state, members, states, requested_at):
    """Árvore inativa com intenção: precedência do desenho do TaskService.

    Pai com terminal diferente de sucesso e de cancelamento prevalece; pai
    cancelado dá ``cancelled``; pai concluído só vira ``cancelled`` se algum
    membro terminou cancelado na fonte depois da intenção.
    """
    if root_state in _PARENT_PREVAILS:
        return root_state, None
    if root_state == "cancelled" or any(
        _cancelled_after(member, states[member["id"]], requested_at) for member in members
    ):
        return "cancelled", None
    return root_state, None


def _cancelled_after(member, state: str, requested_at: float) -> bool:
    if state != "cancelled":
        return False
    moment = (
        member["cancel_requested_at"] if member["kind"] == "audit" else member["turn_updated_at"]
    )
    return moment is not None and moment >= requested_at


class _DeliveryBlocked(DelegationDenied):
    def __init__(self, code: str, row):
        super().__init__(code)
        self.request = _Owner(row["principal_id"], row["project_id"])


class _Owner:
    __slots__ = ("principal", "project")

    def __init__(self, principal, project):
        self.principal, self.project = principal, project


class DelegationBlocked(DelegationDenied):
    """A tarefa foi admitida, mas o efeito foi bloqueado antes de liberar o snapshot."""

    def __init__(self, code: str, task: AuditTask):
        super().__init__(code)
        self.task = task


def _sequence(value) -> bool:
    return isinstance(value, (tuple, list))


def _validate_shape(request: AuditTaskRequest) -> None:
    """Formato dos campos estruturados antes de qualquer acesso a atributo."""
    if not (
        _valid_bounds(request)
        and all(_valid_reference(reference) for reference in request.references)
        and all(_valid_names(names) for names in (request.tools, request.destinations))
        and _sequence(request.limits)
        and all(_valid_limit(item) for item in request.limits)
    ):
        raise DelegationDenied("invalid_request")


def _valid_bounds(request: AuditTaskRequest) -> bool:
    return (
        _sequence(request.depends_on)
        and _sequence(request.references)
        and len(request.depends_on) <= MAX_DEPENDENCIES
        and len(request.references) <= MAX_REFERENCES
    )


def _valid_reference(reference) -> bool:
    return isinstance(reference, TaskReference) and all(
        type(value) is str and _IDENT.fullmatch(value) for value in (reference.kind, reference.id)
    )


def _valid_names(names) -> bool:
    if names is None:
        return True
    return _sequence(names) and all(type(name) is str and name for name in names)


def _valid_limit(item) -> bool:
    return (
        _sequence(item)
        and len(item) == 2
        and type(item[0]) is str
        and type(item[1]) in (int, float)
        and math.isfinite(item[1])
    )


def _validate(request: AuditTaskRequest) -> None:
    if not isinstance(request, AuditTaskRequest):
        raise DelegationDenied("invalid_request")
    _validate_shape(request)
    identifiers = (
        request.principal,
        request.project,
        request.revision,
        request.parent_id,
        request.idempotency_key,
        *request.depends_on,
    )
    if any(type(value) is not str or not _IDENT.fullmatch(value) for value in identifiers):
        raise DelegationDenied("invalid_request")
    if (
        type(request.objective) is not str
        or not request.objective.strip()
        or len(request.objective) > OBJECTIVE_LIMIT
        or len(set(request.depends_on)) != len(request.depends_on)
    ):
        raise DelegationDenied("invalid_request")


class TaskService:
    def __init__(
        self,
        authority: AuditAuthority,
        db_path: Path,
        *,
        anchor: Path,
        audit: AuditService | None = None,
        events_home: Path | None = None,
        runtime_cancel=None,
    ):
        self._events_home = events_home
        self._backend = AUDIT_COLLECTOR
        self._db_path = db_path.absolute()
        #: Cancelamento canônico de um turno já despachado (o broker, em
        #: produção). Sem ele, o membro fica pendente e a árvore não conclui.
        self._runtime_cancel = runtime_cancel
        self._authority = authority
        self._audit = (
            audit if audit is not None else AuditService(authority, db_path, anchor=anchor)
        )
        self._tasks = TaskRepository(db_path.absolute(), anchor.absolute(), authority.home)

    def delegate_audit(self, request: AuditTaskRequest, *, ancestor_grant: str) -> AuditTask:
        """Admite o filho e despacha a coleta uma vez. A repetição só devolve a referência."""
        try:
            return self._delegate(request, ancestor_grant)
        except DelegationBlocked as exc:
            self._emit("task.delegation_blocked", exc.code, request, exc.task.id)
            raise
        except DelegationDenied as exc:
            if isinstance(request, AuditTaskRequest):
                self._emit("task.delegation_denied", exc.code, request, request.parent_id)
            raise

    def _emit(self, code: str, reason: str, request, task_id: str) -> None:
        """Evento E1.6 correlacionado à sessão do pai. Nunca levanta nem bloqueia a recusa."""
        from kairos_security.events import (
            SecurityContext,
            config_revision,
            default_home,
            emit_security_event,
        )

        try:
            correlation = self._tasks.correlation(task_id, request.principal, request.project)
            if correlation is None:
                return
            session_id, task, parent = correlation
            home = self._events_home or default_home()
            context = SecurityContext(
                home=home,
                session_id=session_id,
                project_id=request.project,
                task_id=task,
                parent_task_id=parent,
                policy_revision="unknown",
                config_revision=config_revision(home),
            )
        except Exception:  # noqa: BLE001 - a recusa vale mesmo sem evidência
            return
        emit_security_event(
            code, result="denied", reason=reason, target_ref=f"tasks:{code[5:]}", context=context
        )

    def _delegate(self, request: AuditTaskRequest, ancestor_grant: str) -> AuditTask:
        _validate(request)
        if missing_enforcement(SNAPSHOT_STATIC, self._backend):
            raise DelegationDenied("limit_unenforceable")
        try:
            with _storage_errors(), ExitStack() as collection:
                with self._authority.delegation_ancestor(
                    request.principal, request.project, request.revision, ancestor_grant
                ) as ancestor:
                    existing = self._tasks.existing(request)
                    if existing is not None:
                        return existing
                    self._tasks.precheck_parent(request)
                    collector = collection.enter_context(
                        self._authority.collector_lock(recover=True, descriptor=True)
                    )
                    if collector is None:
                        raise AuditRunFailed("audit_capacity_unavailable")
                    task, created = self._tasks.admit_audit_child(
                        request,
                        ancestor=ancestor,
                        profile=SNAPSHOT_STATIC,
                        task_id=uuid.uuid4().hex,
                        run_id="run_" + secrets.token_hex(32),
                        snapshot_digest=scope_digest(ancestor.scope),
                        collector=collector.identity,
                    )
                if created:
                    self._dispatch(request, task, ancestor, collector.descriptor)
                return task
        except AuditRunFailed as exc:
            # Trava do coletor ocupada ou vaga pesada com outra execução: a
            # admissão não grava nada e o chamador pode repetir depois.
            if str(exc) == "audit_capacity_unavailable":
                raise DelegationDenied("capacity_unavailable") from None
            raise
        except AuthorityNotMigrated:
            raise DelegationDenied("authority_not_migrated") from None
        except AuthorityDenied:
            raise DelegationDenied("grant_unavailable") from None

    def child_context(self, task_id: str, *, principal: str) -> ChildContext:
        """Somente objetivo, contrato e referências verificadas; nada de grant ou ambiente."""
        with _storage_errors():
            row = self._tasks.audit_task(task_id, principal)
            objective, references = self._tasks.child_references(row)
        return ChildContext(task_id, objective, references=references)

    def deliver_result(self, task_id: str, *, principal: str) -> ChildResult:
        """Entrega ao pai a saída do filho como dado, depois de revalidar autoridade e contrato."""
        try:
            return self._deliver(task_id, principal)
        except _DeliveryBlocked as exc:
            self._emit("task.delegation_blocked", exc.code, exc.request, task_id)
            raise

    def _deliver(self, task_id: str, principal: str) -> ChildResult:
        with _storage_errors():
            row = self._tasks.audit_task(task_id, principal)
            task = _Bound(row)
            if row["deadline"] <= time.time():
                raise _DeliveryBlocked("deadline_exceeded", row)
            try:
                with self._authority.delegation_ancestor(
                    principal, row["project_id"], row["revision"], row["grant_ref"]
                ) as ancestor:
                    current = (ancestor.generation, scope_digest(ancestor.scope))
            except AuthorityDenied:
                raise _DeliveryBlocked(self._denial_code(task, expired=False), row) from None
            if current != (row["authority_generation"], row["snapshot_digest"]):
                raise _DeliveryBlocked("generation_changed", row)
            if not self._authority.delegated_current(
                task_id=task_id,
                principal=principal,
                project=row["project_id"],
                revision=row["revision"],
            ):
                raise _DeliveryBlocked(self._denial_code(task, expired=False), row)
            if row["result_json"] is None:
                raise DelegationDenied("result_unavailable")
            try:
                state, outcome, data = validate_report(
                    row["execution_state"], row["policy_outcome"], json.loads(row["result_json"])
                )
            except (AuditProcessFailed, ValueError):
                raise _DeliveryBlocked("output_invalid", row) from None
        # As refs dos achados (E1.7) servem à comparação entre execuções do
        # monitor; o pai recebe cobertura, política, checks e contagens.
        # Validadas acima, ficam fora da entrega por contexto mínimo.
        delivered = {key: value for key, value in data.items() if key != "findings"}
        return ChildResult(
            task_id,
            row["audit_run_id"],
            row["project_id"],
            row["revision"],
            state,
            outcome,
            _frozen(delivered),
        )

    def _dispatch(
        self,
        request: AuditTaskRequest,
        task: AuditTask,
        ancestor: DelegationAncestor,
        collector_fd: int,
    ) -> None:
        """Despacho canônico após o commit: grant delegado, prazo e coleta."""
        if task.deadline <= time.time():
            self._block(task, "deadline_exceeded", request)
        try:
            delegated = self._authority.issue_delegated(
                task_id=task.id,
                adapter=AUDIT_COLLECTOR_ADAPTER,
                action=READ_SNAPSHOT,
                principal=request.principal,
                project=request.project,
                revision=request.revision,
                scope_digest=scope_digest(ancestor.scope),
                effective_digest=task.scope_digest,
                ancestor=ancestor.ref,
                deadline=task.deadline,
            )
        except AuthorityDenied:
            self._block(task, self._denial_code(task), request)
        timeout = min(task.scope.limits["timeout_seconds"], task.deadline - time.time())
        if timeout <= 0:
            self._block(task, "deadline_exceeded", request)
        try:
            self._audit.collect_admitted(
                task.audit_run_id,
                principal=request.principal,
                project=request.project,
                revision=request.revision,
                grant=delegated,
                scope=ancestor.scope,
                collector_fd=collector_fd,
                timeout=timeout,
                task=task.id,
            )
        except AuthorityDenied:
            # Revogação depois de liberar o snapshot: o coletor já registrou
            # `authority_denied` na fonte, sem resultado entregue.
            raise DelegationBlocked(self._denial_code(task), task) from None

    def status(self, task_id: str, *, principal: str, grant: str) -> TaskStatus:
        """Estado público pela coleta canônica, com leitura sob autorização vigente."""
        with _storage_errors():
            row = self._tasks.audit_task(task_id, principal)
        try:
            run = self._audit.get(row["audit_run_id"], principal=principal, grant=grant)
        except AuthorityDenied:
            raise DelegationDenied("reference_denied") from None
        coverage = bool(run.result and run.result.get("coverage_complete"))
        state, cause = audit_task_state(
            run.execution_state, run.policy_outcome, run.error_code, coverage
        )
        usage = {}
        if "elapsed_seconds" in self._backend.observed and run.ended_at is not None:
            usage["elapsed_seconds"] = max(0.0, run.ended_at - run.started_at)
        return TaskStatus(
            task_id,
            state,
            cause,
            run.execution_state,
            run.policy_outcome,
            usage,
            tuple(sorted(self._backend.unknown)),
        )

    def cancel_tree(self, task_id: str, *, principal: str, grant: str) -> TreeStatus:
        """Grava a intenção e pede o cancelamento de cada membro ao serviço canônico.

        Não confirma nada por conta própria: a árvore só fica ``cancelled``
        quando todos os membros estão inativos nas suas fontes. Não disputa a
        vaga pesada.
        """
        with _storage_errors():
            members, _requested_at = self._tasks.tree(task_id, principal)
            if not any(_active(member) for member in members):
                # Árvore já terminal: nada a cancelar, nenhuma intenção gravada.
                return self.tree_status(task_id, principal=principal, grant=grant)
            self._tasks.record_cancel(task_id, principal)
        self._deliver_cancel(task_id, principal, grant)
        return self.tree_status(task_id, principal=principal, grant=grant)

    def admission_control(self) -> AdmissionControl:
        with _storage_errors():
            row = self._tasks.admission_control()
        return AdmissionControl(
            bool(row["paused"]), row["changed_by"], row["changed_at"], row["reason"]
        )

    def pause_admissions(self, *, operator: str, reason: str) -> AdmissionControl:
        """Kill switch: recusa novas admissões e cancela as execuções controladas.

        Quem pode acionar é decisão pendente: o chamador é o backend confiável,
        que deriva ``operator``. O cancelamento não disputa a vaga pesada.
        """
        control = self._set_admissions(paused=True, operator=operator, reason=reason)
        with _storage_errors():
            roots = self._tasks.active_roots()
        failures = []
        for root, principal in roots:
            # A falha de uma raiz não impede o cancelamento das outras.
            try:
                with _storage_errors():
                    self._tasks.record_cancel(root, principal)
                self._deliver_cancel(root, principal, grant=None)
            except Exception:  # noqa: BLE001 - falha isolada, registrada sanitizada
                failures.append(root)
                self._emit_control("cancel_failed", "cancel_delivery_failed")
        return replace(control, failures=tuple(failures))

    def _emit_control(self, result: str, reason: str) -> None:
        from kairos_security.events import default_home, emit_security_event

        emit_security_event(
            "task.admission_control",
            result=result,
            reason=reason,
            target_ref="tasks:admission_control",
            home=self._events_home or default_home(),
        )

    def resume_admissions(self, *, operator: str, reason: str) -> AdmissionControl:
        return self._set_admissions(paused=False, operator=operator, reason=reason)

    def _set_admissions(self, *, paused: bool, operator: str, reason: str):
        if reason not in ADMISSION_CONTROL_REASONS or not (
            type(operator) is str and _IDENT.fullmatch(operator)
        ):
            raise DelegationDenied("invalid_request")
        current = self.admission_control()
        if current.paused == paused:
            # Idempotente: a trilha guarda a mudança de estado, não a repetição.
            return current
        with _storage_errors():
            row = self._tasks.set_admission_control(paused=paused, operator=operator, reason=reason)
        self._emit_control("paused" if paused else "resumed", reason)
        return AdmissionControl(
            bool(row["paused"]), row["changed_by"], row["changed_at"], row["reason"]
        )

    def resume_cancellations(self, *, principal: str, grant: str) -> list[str]:
        """No reinício, entrega as intenções gravadas aos membros ainda ativos."""
        with _storage_errors():
            roots = self._tasks.cancel_intents(principal)
        for root in roots:
            self._deliver_cancel(root, principal, grant)
        return roots

    def _deliver_cancel(self, root_id: str, principal: str, grant: str | None) -> None:
        with _storage_errors():
            members, _requested_at = self._tasks.tree(root_id, principal)
        for member in members:
            if member["kind"] == "audit":
                if member["run_state"] == "running":
                    if grant is None:
                        self._audit.request_cancel_admitted(member["audit_run_id"])
                    else:
                        self._audit.cancel(member["audit_run_id"], principal=principal, grant=grant)
                continue
            if member["turn_state"] in RUNTIME_TERMINAL:
                continue
            with closing(connect(self._db_path)) as db:
                settled = RuntimeRepository(db).settle_undispatched_task(
                    member["turn_id"], time.time, cancel=True
                )
            if settled is None and self._runtime_cancel is not None:
                self._runtime_cancel(member["session_id"], member["turn_id"])

    def tree_status(self, task_id: str, *, principal: str, grant: str) -> TreeStatus:
        with _storage_errors():
            members, requested_at = self._tasks.tree(task_id, principal)
        requested = requested_at is not None
        states = {}
        pending_runtime = False
        for member in members:
            if member["kind"] == "audit":
                states[member["id"]] = self.status(
                    member["id"], principal=principal, grant=grant
                ).state
            else:
                states[member["id"]] = RUNTIME_TERMINAL.get(member["turn_state"], "running")
                pending_runtime |= states[member["id"]] == "running"
        active = any(state == "running" for state in states.values())
        if requested and active:
            state = "running"
            cause = "cancel_pending" if pending_runtime else None
        elif requested:
            state, cause = _cancelled_tree_state(states[task_id], members, states, requested_at)
        else:
            state, cause = states[task_id], None
        return TreeStatus(task_id, state, cause, requested, MappingProxyType(states))

    def security_conclusion(
        self, task_id: str, *, principal: str, grant: str
    ) -> SecurityConclusion:
        """Conclusão de segurança do pai (AG-05) sobre os registros gravados.

        Primeiro reconcilia e autoriza cada filho de coleta com o grant de
        leitura vigente do operador; depois lê pai e filhos numa única
        transação. Pai ativo deixa ``pending`` (um filho admitido depois não
        pode ser ignorado); pai ``failed``, ``cancelled`` ou ``interrupted``
        dá ``inconclusive`` com a causa do pai. Todo filho de coleta é
        obrigatório: filho ativo deixa ``pending``; falha, interrupção,
        cancelamento, prazo, cobertura parcial ou resultado fora do contrato
        dão ``inconclusive`` com a causa. Só com o pai concluído, todos os
        resultados válidos e cobertura integral a política decide entre
        ``blocking_findings`` e ``no_blocking_findings``.

        Lê o registro terminal da coleta, que a autoridade validou e fechou
        ao gravar: não refaz a entrega ao pai, não depende do prazo do grant
        delegado e não escreve no estado nem no diário.
        """
        with _storage_errors():
            members, _requested_at = self._tasks.tree(task_id, principal)
        for member in members:
            if member["kind"] == "audit":
                self.status(member["id"], principal=principal, grant=grant)
        with _storage_errors():
            root, children = self._tasks.conclusion_snapshot(task_id, principal)
        return _conclusion(task_id, root, children)

    def _denial_code(self, task, *, expired: bool = True) -> str:
        if expired and task.deadline <= time.time():
            return "deadline_exceeded"
        try:
            if self._authority.generation() != task.generation:
                return "generation_changed"
        except (AuthorityDenied, OSError):
            pass
        return "grant_unavailable"

    def _block(self, task: AuditTask, code: str, request: AuditTaskRequest):
        self._audit.block_admitted(
            task.audit_run_id,
            "deadline_exceeded" if code == "deadline_exceeded" else "authority_denied",
            task=task.id,
            owner=(request.principal, request.project, request.revision),
        )
        raise DelegationBlocked(code, task)
