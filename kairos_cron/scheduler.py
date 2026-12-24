"""One scheduler per data volume, with bounded canonical model turns."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import aclosing, contextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from kairos_cron.dispatch import is_job_runnable
from kairos_cron.jobs import JobStore, timestamp
from kairos_cron.monitor import (
    MonitorOutcome,
    decide_for_source,
    monitor_state_dict,
    monitor_state_from_job,
)
from kairos_cron.notepad import render_notepad_section
from kairos_integration.interaction_contract import InteractionEnvelope, InteractionEventKind
from kairos_observability.service_events import record_service_event_async

logger = logging.getLogger(__name__)


@contextmanager
def tick_lock(home: Path):
    import fcntl

    directory = home / "cron"
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / "tick.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


#: Sentinela: resolver a montagem configurada da instalação a cada tick.
_CONFIGURED = object()


class Scheduler:
    def __init__(
        self,
        home: Path,
        service,
        *,
        timeout: float = 300,
        audit_backend=_CONFIGURED,
        audit_process: str = "single",
    ):
        self.home = Path(home)
        self.store = JobStore(home)
        self.service = service
        self.timeout = timeout
        #: ``AuditBackend`` (autoridade + AuditService) para monitores de
        #: auditoria. Padrão: a montagem da instalação, resolvida no tick
        #: (``configured_audit_backend``); sem configuração válida a coleta
        #: falha explicitamente (``audit_unavailable``).
        self.audit_backend = audit_backend
        #: Contexto declarado do processo: ``web`` nunca abre a autoridade
        #: (``audit_unavailable_web_process``); ver ``audit_composition``.
        if audit_process not in ("single", "web"):
            raise ValueError("contexto de processo inválido")
        self.audit_process = audit_process
        self.last_tick = None
        self.last_error = None

    async def tick(  # noqa: PLR0912, PLR0915 - um tick por job, alternando monitor e execução; separar romperia a atomicidade
        self, *, now: datetime | None = None
    ) -> dict:
        now = now or datetime.now(UTC)
        report = {
            "busy": False,
            "executed": 0,
            "failed": 0,
            "recovered": 0,
            "monitored": 0,
            "suppressed": 0,
            "source_errors": 0,
            "security_alerts": 0,
        }
        with tick_lock(self.home) as acquired:
            if not acquired:
                return {**report, "busy": True}
            report["recovered"] = self.store.recover()
            if report["recovered"]:
                await record_service_event_async(
                    self.home,
                    "cron.unknown",
                    results=report["recovered"],
                    meta={"origin": "cron", "call_type": "cron", "status": "recovered"},
                )
            for candidate in self.store.list():
                if candidate.get("monitor") is not None:
                    monitor = candidate["monitor"]
                    if monitor.get("type") == "calendar":
                        claimed = await self.run_calendar_monitor(candidate, now, report)
                    elif monitor.get("type") == "security_audit":
                        claimed = await self.run_security_monitor(candidate, now, report)
                    else:
                        claimed = await self.run_monitor(candidate, now, report)
                else:
                    plain = self.store.claim(candidate["id"], now)
                    claimed = (plain[0], plain[1], None) if plain is not None else None
                if claimed is None:
                    continue
                job, execution_id, prompt_block = claimed
                self.store.running(execution_id)
                content = job["prompt"]
                notepad_section = render_notepad_section(self.home, job["id"])
                if notepad_section:
                    content = notepad_section + content
                if prompt_block:
                    content = content + "\n\n" + prompt_block
                envelope = InteractionEnvelope(
                    conversation_id="cron-" + execution_id, source="cron", content=content
                )
                try:
                    success = False
                    failed = False
                    reason = "O turno não terminou com sucesso; consulte a conversa."
                    retryable = True
                    output: list[str] = []
                    async with (
                        asyncio.timeout(self.timeout),
                        aclosing(self.service.stream(envelope)) as stream,
                    ):
                        async for event in stream:
                            if event.kind == "turn_error":
                                failed = True
                                # Texto público: é o mesmo que o chat mostra.
                                reason = getattr(event, "error", None) or reason
                                retryable = getattr(event, "retryable", None) is not False
                            elif event.kind == "turn_end":
                                success = True
                            elif event.kind == InteractionEventKind.DELTA and event.text:
                                output.append(event.text)
                    failed = failed or not success
                except asyncio.CancelledError:
                    try:
                        self.store.finish(
                            execution_id,
                            "unknown",
                            "Execução interrompida; efeitos anteriores desconhecidos.",
                        )
                        await record_service_event_async(
                            self.home,
                            "cron.unknown",
                            meta={
                                "origin": "cron",
                                "call_type": "cron",
                                "status": "unknown",
                                "conversation_id": "cron-" + execution_id,
                            },
                        )
                    except Exception:  # noqa: BLE001 - preserve cancellation; next tick recovers the durable row
                        logger.error("could not persist interrupted scheduler execution")
                    raise
                except Exception as exc:  # noqa: BLE001 - one failed job must not stop other jobs; never expose secrets
                    # O texto da exceção pode carregar segredo; só o tipo vai ao log.
                    logger.error("scheduled turn raised %s", type(exc).__name__)
                    failed, retryable = True, True
                    reason = "Não foi possível concluir o turno; consulte a conversa."
                # Contabilidade fora do `try` do turno: um erro ao gravá-la não
                # pode transformar execução concluída em falha, nem contar duas.
                if failed:
                    self.store.finish(execution_id, "failed", reason)
                    report["failed"] += 1
                    event_code = "cron.failed"
                else:
                    self.store.finish(execution_id, "completed")
                    event_code = "cron.completed"
                    if delivery := job.get("delivery"):
                        self._record_delivery(execution_id, delivery["target"], "".join(output))
                await self._track_streak(
                    job, execution_id, reason if failed else None, retryable=retryable, now=now
                )
                await record_service_event_async(
                    self.home,
                    event_code,
                    meta={
                        "origin": "cron",
                        "call_type": "cron",
                        "status": "completed" if event_code == "cron.completed" else "failed",
                        "conversation_id": "cron-" + execution_id,
                    },
                )
                report["executed"] += 1
            self.last_tick = now.isoformat()
            self.last_error = None
        return report

    async def _track_streak(
        self, job: dict, execution_id: str, reason: str | None, *, retryable: bool, now: datetime
    ) -> None:
        """Atualiza a sequência de falhas; ``reason=None`` é execução concluída.

        Best effort: a execução já tem desfecho durável, e um `jobs.json`
        ilegível não pode impedir os demais jobs deste tick.
        """
        try:
            if reason is None:
                self.store.record_success(job["id"])
                return
            paused = self.store.record_failure(job["id"], reason, retryable=retryable, now=now)
        except Exception as exc:  # noqa: BLE001 - o desfecho já foi gravado; o conteúdo do erro não vai ao log
            logger.error("could not update failure streak: %s", type(exc).__name__)
            return
        if paused:
            await record_service_event_async(
                self.home,
                "cron.auto_paused",
                meta={
                    "origin": "cron",
                    "call_type": "cron",
                    "status": "paused",
                    "conversation_id": "cron-" + execution_id,
                },
            )

    def _record_delivery(self, execution_id: str, target: str, output: str) -> None:
        """Registra a obrigação durável de entrega da saída completada.

        Best effort: a entrega é consequência, não o turno em si. Falha de
        persistência fica registrada no log; o job já está terminado."""
        try:
            from kairos_cron.delivery import record_cron_delivery

            record_cron_delivery(self.home, "cron-" + execution_id, target, output)
        except Exception:
            logger.exception("não foi possível gravar obrigação de entrega de %s", execution_id)

    @staticmethod
    def _monitor_due(job: dict, now: datetime) -> bool:
        """A fonte só roda para job devido **e** executável — mesma condição
        que o claim aplicaria. Evita consumir a cadência por um job pausado ou
        esgotado, e evita disparar a fonte antes do horário."""
        if not is_job_runnable(enabled=job["enabled"], paused=job["paused"]):
            return False
        due = job.get("next_run_at")
        return bool(due) and timestamp(due) <= now

    async def run_monitor(
        self, job: dict, now: datetime, report: dict
    ) -> tuple[dict, str, str | None] | None:
        """Roda a fonte do monitor e decide se o agente roda.

        A fonte roda **primeiro**, em thread própria; só para tick suprimido
        (``no_change``/`source_error`) a agenda avança sem consumir orçamento
        nem criar ocorrência no ledger. O terceiro elemento do retorno é um
        bloco extra de prompt (diffs etc.), ou ``None``.
        """
        from kairos_cron.source import run_script

        if not self._monitor_due(job, now):
            return None
        source_result = await asyncio.to_thread(
            run_script, job["monitor"]["script"], home=self.home
        )
        decision = decide_for_source(
            monitor_state_from_job(job), source_result, now=now.isoformat()
        )
        if decision.outcome in (MonitorOutcome.NO_CHANGE, MonitorOutcome.SOURCE_ERROR):
            self.store.record_suppressed_tick(job["id"], now=now)
            if decision.outcome is MonitorOutcome.NO_CHANGE:
                report["suppressed"] += 1
                await record_service_event_async(
                    self.home,
                    "cron.no_change",
                    meta={
                        "origin": "cron",
                        "call_type": "monitor",
                        "status": "no_change",
                        "conversation_id": "cron-monitor-" + job["id"],
                    },
                )
            else:
                report["source_errors"] += 1
                await record_service_event_async(
                    self.home,
                    "cron.monitor_error",
                    results=1,
                    meta={
                        "origin": "cron",
                        "call_type": "monitor",
                        "status": "monitor_error",
                        "conversation_id": "cron-monitor-" + job["id"],
                    },
                )
            return None
        next_state = monitor_state_dict(decision.next_state, checked_at=now.isoformat())
        claimed = self.store.claim(job["id"], now, monitor_state=next_state)
        if claimed is None:
            return None
        report["monitored"] += 1
        return claimed[0], claimed[1], None

    async def run_calendar_monitor(
        self, job: dict, now: datetime, report: dict
    ) -> tuple[dict, str, str] | None:
        """Monitor de calendário: decide pela agenda local e injeta o bloco.

        A leitura é em processo (mesmo parser da ferramenta `calendar`); o
        estado persistido guarda as ocorrências já lembradas. Tick sem
        novidade na janela ⇒ suppressed, sem custo de modelo e sem ledger.
        """
        from kairos_cron.calendar_monitor import (
            check_calendar_monitor,
            render_calendar_reminder,
        )

        if not self._monitor_due(job, now):
            return None
        decision = check_calendar_monitor(self.home, job["monitor"], job.get("monitor_state"), now)
        if decision.outcome in (MonitorOutcome.NO_CHANGE, MonitorOutcome.SOURCE_ERROR):
            self.store.record_suppressed_tick(job["id"], now=now)
            if decision.outcome is MonitorOutcome.NO_CHANGE:
                report["suppressed"] += 1
                await record_service_event_async(
                    self.home,
                    "cron.no_change",
                    meta={
                        "origin": "cron",
                        "call_type": "monitor",
                        "status": "no_change",
                        "conversation_id": "cron-monitor-" + job["id"],
                    },
                )
            else:
                report["source_errors"] += 1
                await record_service_event_async(
                    self.home,
                    "cron.monitor_error",
                    results=1,
                    meta={
                        "origin": "cron",
                        "call_type": "monitor",
                        "status": "monitor_error",
                        "conversation_id": "cron-monitor-" + job["id"],
                    },
                )
            return None
        claimed = self.store.claim(job["id"], now, monitor_state=decision.next_state)
        if claimed is None:
            return None
        report["monitored"] += 1
        block = render_calendar_reminder(decision.window_events)
        return claimed[0], claimed[1], block

    async def run_security_monitor(
        self, job: dict, now: datetime, report: dict
    ) -> tuple[dict, str, str] | None:
        """Monitor de auditoria: coleta supervisionada, decisão sem LLM.

        A coleta roda pelo ``AuditService`` com chave por ocorrência (a última
        devida — sem replay depois de uma suspensão). A decisão e o próximo
        estado são gravados na mesma reescrita que avança a agenda; só alerta
        reserva ocorrência e chama o modelo.
        """
        from kairos_cron.monitor import validate_monitor_state
        from kairos_cron.security_monitor import (
            STALLED,
            AuditFailure,
            AuditSummary,
            default_security_state,
            evaluate_audit_change,
            latest_due,
            occurrence_key,
            render_alert_block,
            stall_after_seconds,
        )

        if not self._monitor_due(job, now):
            return None
        due, missed = latest_due(job["schedule"], job["next_run_at"], now)
        key = occurrence_key(job["id"], due.isoformat())
        try:
            state = validate_monitor_state(
                job.get("monitor_state") or default_security_state(), kind="security_audit"
            )
        except ValueError:
            return await self._security_state_invalid(job, now, report)
        if job.get("audit_state_alerted_at") is not None:
            self.store.clear_state_alert(job["id"])
        run_id, observed = await self._observe_security(job, state, key)
        state.update(
            last_checked_at=now.isoformat(),
            last_run_id=run_id,
            last_due_at=due.isoformat(),
            delay_seconds=max(0, int((now - due).total_seconds())),
            missed_occurrences=missed,
        )
        if observed is None:
            # Coleta em curso noutro detentor ou vaga ocupada. O atraso conta
            # desde a primeira ocorrência não coletada; acima do teto, a espera
            # vira falha (`audit_collection_stalled`), alertada uma vez.
            # Primeira ocorrência devida sem coleta (`next_run_at`), não a
            # última: ocorrências puladas antes da espera também contam.
            first = datetime.fromisoformat(job["next_run_at"]).astimezone(UTC)
            since = state["pending_since"] or first.isoformat()
            waited = (now - datetime.fromisoformat(since)).total_seconds()
            state.update(pending_since=since, delay_seconds=max(0, int(waited)))
            if waited <= stall_after_seconds(job["schedule"], now):
                state.update(last_outcome="pending", last_reasons=[])
                self.store.record_suppressed_tick(
                    job["id"], now=now, monitor_state=state, advance=False
                )
                return None
            observed = AuditFailure(STALLED)
        elif state["pending_since"] is not None:
            # Desfecho depois de uma espera: o atraso é o da espera inteira.
            waited = (now - datetime.fromisoformat(state["pending_since"])).total_seconds()
            state.update(pending_since=None, delay_seconds=max(0, int(waited)))
        previous = AuditSummary.from_dict(state["summary"]) if state["summary"] else None
        change = evaluate_audit_change(previous, observed)
        state.update(summary=change.summary.to_dict(), last_reasons=list(change.reasons))
        if change.failure is not None:
            state["last_outcome"] = "collection_failed" if change.alert else "no_change"
        else:
            state["last_outcome"] = "alert" if change.alert else "no_change"
        if change.alert:
            state["last_changed_at"] = now.isoformat()
            report["security_alerts"] += 1
            self._emit_audit_event(job, change)
        if not change.alert:
            self.store.record_suppressed_tick(job["id"], now=now, monitor_state=state)
            failed = change.failure is not None
            report["source_errors" if failed else "suppressed"] += 1
            await record_service_event_async(
                self.home,
                "cron.monitor_error" if failed else "cron.no_change",
                **({"results": 1} if failed else {}),
                meta={
                    "origin": "cron",
                    "call_type": "monitor",
                    "status": "monitor_error" if failed else "no_change",
                    "conversation_id": "cron-monitor-" + job["id"],
                },
            )
            return None
        claimed = self.store.claim(job["id"], now, monitor_state=state)
        if claimed is None:
            # Sem ocorrência (orçamento esgotado ou job mudou): o alerta já
            # está no estado e nos eventos; a decisão não se perde.
            self.store.record_suppressed_tick(job["id"], now=now, monitor_state=state)
            return None
        report["monitored"] += 1
        block = render_alert_block(
            change, delay_seconds=state["delay_seconds"], missed=state["missed_occurrences"]
        )
        return claimed[0], claimed[1], block

    async def _observe_security(self, job: dict, state: dict, key: str):
        """``(run_id, observação)`` do tick: coleta só com a ativação registrada."""
        from kairos_cron.security_monitor import (
            AuditFailure,
            collect_audit,
            configured_audit_backend,
        )

        if state["activation"] is None:
            # Ativo sem passar pela ativação autorizada (ex.: `jobs.json` editado):
            # não coleta. Quem escreve em KAIROS_HOME está fora do modelo de
            # ameaça; isto pega o desvio comum, não um adversário local.
            return None, AuditFailure("audit_activation_missing")
        backend = self.audit_backend
        if backend is _CONFIGURED:
            if self.audit_process == "web":
                # Processo Web: a autoridade fica no broker; a coleta vai pelo
                # socket de runtime (E1.7-impl), nunca pela autoridade local.
                from kairos_cron.audit_bridge import BrokerAuditBackend

                backend = BrokerAuditBackend(
                    Path(self.home).expanduser().resolve() / "run" / "runtime.sock"
                )
            else:
                backend = configured_audit_backend(self.home, process=self.audit_process)
        if hasattr(backend, "collect"):
            return await backend.collect(
                job["monitor"], key, activation_digest=state["activation"]["grant_digest"]
            )
        return await asyncio.to_thread(
            partial(
                collect_audit,
                backend,
                job["monitor"],
                key,
                activation_digest=state["activation"]["grant_digest"],
            )
        )

    async def _security_state_invalid(
        self, job: dict, now: datetime, report: dict
    ) -> tuple[dict, str, str] | None:
        """Estado do monitor ilegível: erro visível e isolado deste job.

        Sem coleta; o estado bruto fica preservado para diagnóstico e os demais
        jobs seguem. Na primeira vez do episódio, o modelo avisa o operador
        (uma ocorrência reservada); depois, a agenda só avança.
        """
        from kairos_cron.security_monitor import STATE_INVALID, emit_audit_events

        alert = self.store.mark_state_alert(job["id"], now=now)
        claimed = self.store.claim(job["id"], now) if alert else None
        if claimed is None:
            self.store.advance_schedule(job["id"], now=now)
        report["source_errors"] += 1
        emit_audit_events(
            self.home, job, [("audit.collection_failed", "failed", "state_invalid", 1)]
        )
        await record_service_event_async(
            self.home,
            "cron.monitor_error",
            results=1,
            meta={
                "origin": "cron",
                "call_type": "monitor",
                "status": "monitor_error",
                "conversation_id": "cron-monitor-" + job["id"],
            },
        )
        if claimed is None:
            return None
        report["security_alerts"] += 1
        block = (
            "SECURITY AUDIT MONITOR — estado do monitor ilegível\n\n"
            f"motivos: {STATE_INVALID}\n"
            "A vigilância deste projeto está parada: o estado persistido do monitor "
            "não pôde ser lido. Pause e remova o job e recrie o monitor com "
            "`kairos cron audit-create`."
        )
        return claimed[0], claimed[1], block

    def _emit_audit_event(self, job: dict, change) -> None:
        """Catálogo E1.6: falha de coleta, perda de cobertura e mudança de achados."""
        events = []
        if change.failure == "audit_collection_stalled":
            events.append(("audit.collection_failed", "failed", "collection_stalled", 1))
        elif change.failure is not None:
            reason = (
                "target_unavailable"
                if change.failure
                in (
                    "authority_denied",
                    "audit_activation_missing",
                    "audit_activation_stale",
                    "audit_project_registration_stale",
                )
                or change.failure.startswith("audit_unavailable")
                else "detector_failed"
            )
            events.append(("audit.collection_failed", "failed", reason, 1))
        elif "coverage_lost" in change.reasons:
            events.append(("audit.collection_failed", "failed", "coverage_lost", 1))
        for reason, counter in (
            ("new_finding", change.new),
            ("aggravated_finding", change.aggravated),
            ("recurring_finding", change.recurring),
        ):
            if counter:
                events.append(("audit.findings_changed", "changed", reason, sum(counter.values())))
        if events:
            from kairos_cron.security_monitor import emit_audit_events

            emit_audit_events(self.home, job, events, policy_version=change.summary.policy_version)

    async def run(self, *, interval: float = 60) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - retry future ticks; preserve corrupt data and report unavailability
                self.last_error = "Não foi possível verificar os agendamentos."
                logger.error("scheduler tick failed; job definitions were preserved")
            await asyncio.sleep(interval)
