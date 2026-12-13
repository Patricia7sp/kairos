"""Ponte do monitor de auditoria entre o processo Web e o broker de runtime.

E1.7-impl. Pelo desenho da E2, a autoridade de projetos fica só no broker; a
Web fala com ele pelo socket Unix de runtime. O tick do cron no processo Web
usa ``BrokerAuditBackend`` e o broker atende ``audit.collect`` com
``AuditBridge``, que monta o ``AuditService`` real do lado dele.

Contrato do método ``audit.collect`` (submissão idempotente mais consulta):

- parâmetros: ``principal``, ``project``, ``revision``, ``activation_digest`` e
  ``idempotency_key``. **O grant nunca atravessa o socket**: o broker procura,
  entre os grants de leitura vigentes, o que bate com o digest da ativação.
- resultado, sempre no corpo (o canal de erro do socket reduz códigos fora do
  catálogo do runtime a um genérico, e os códigos de espera precisam chegar
  intactos ao tick): ``{"outcome": "pending"}``,
  ``{"outcome": "failure", "code": ..., "run_id": ...}`` ou
  ``{"outcome": "run", "run": {...}}``.

Ordem no broker: cerca compartilhada → autoridade (com prazo) para resolver o
grant → a coleta roda numa tarefa de fundo, **fora** da cerca. A chamada espera
no máximo ``grace`` segundos e devolve ``pending``; a próxima chamada com a
mesma chave pega o resultado. Se o broker reiniciar no meio, a mesma chave
volta à admissão existente no ``AuditService`` (sem coletar de novo).

Eventos de segurança continuam emitidos só pelo tick (lado Web), uma vez.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

from kairos_security.profiles import SERVICE_PROFILE_NAMES

__all__ = ["AuditBridge", "BrokerAuditBackend", "decode_outcome", "encode_outcome"]

_LOG = logging.getLogger(__name__)
#: Prazo da trava da autoridade ao resolver o grant sob a cerca.
AUTHORITY_TIMEOUT = 5.0
#: Coletas em curso por broker; além disso, espera (sem falso alerta).
MAX_INFLIGHT = 8
#: Resultados prontos guardados para a próxima consulta.
MAX_RESULTS = 64
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
#: Contenção (vaga, teto de coletas, trava da autoridade): espera, não falha.
_WAIT_CODES = frozenset({"audit_capacity_unavailable", "audit_storage_busy"})
_PENDING = {"outcome": "pending"}
#: Desempacotado de ``SERVICE_PROFILE_NAMES``: anunciar outro perfil sem ligar este
#: consumidor falha na importação, em vez de o anúncio mentir.
(_PROFILE,) = SERVICE_PROFILE_NAMES
_RUN_ID = re.compile(r"run_[a-f0-9]{64}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_KEY = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_PARAMS = ("principal", "project", "revision", "activation_digest", "idempotency_key")
_RUN_FIELDS = (
    "id",
    "project",
    "revision",
    "profile",
    "started_at",
    "ended_at",
    "execution_state",
    "policy_outcome",
    "result",
    "error_code",
    "cancel_requested_at",
)


def encode_outcome(run_id: str | None, observed) -> dict:
    """``(run_id, observação)`` de ``collect_audit`` no formato do socket."""
    from kairos_cron.security_monitor import AuditFailure

    if observed is None:
        return {"outcome": "pending"}
    if isinstance(observed, AuditFailure):
        return {"outcome": "failure", "code": observed.code, "run_id": run_id}
    return {"outcome": "run", "run": {k: asdict(observed)[k] for k in _RUN_FIELDS}}


def decode_outcome(value: object, *, expected: dict[str, str]):
    """Resultado do socket de volta a ``(run_id, observação)``; fora do contrato ⇒ falha.

    ``expected`` traz o projeto e a revisão pedidos: um ``run`` de outro alvo
    ou de outro perfil é ``invalid_result``, nunca uma execução limpa. O
    principal não viaja no ``run``; o broker o confere na leitura.
    """
    from kairos_cron.security_monitor import AuditFailure
    from kairos_state.repositories.audits import AuditRun

    unavailable = (None, AuditFailure("audit_unavailable"))
    if not isinstance(value, dict):
        return unavailable
    outcome = value.get("outcome")
    if outcome == "pending" and set(value) == {"outcome"}:
        return None, None
    if outcome == "failure" and set(value) == {"outcome", "code", "run_id"}:
        code, run_id = value["code"], value["run_id"]
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            return unavailable
        if run_id is not None and (not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id)):
            return unavailable
        if code in _WAIT_CODES:
            # Vaga ou trava ocupada é espera, como no caminho local: entra no
            # teto de `audit_collection_stalled`, nunca vira alerta de falha.
            return run_id, None
        return run_id, AuditFailure(code)
    if outcome == "run" and set(value) == {"outcome", "run"}:
        run = value["run"]
        if (
            not isinstance(run, dict)
            or set(run) != set(_RUN_FIELDS)
            or not isinstance(run["id"], str)
            or not _RUN_ID.fullmatch(run["id"])
            or run["execution_state"] == "running"
        ):
            return unavailable
        if (run["project"], run["revision"], run["profile"]) != (
            expected["project"],
            expected["revision"],
            _PROFILE,
        ):
            return run["id"], AuditFailure("invalid_result")
        try:
            return run["id"], AuditRun(**run)
        except TypeError:
            return unavailable
    return unavailable


def _valid_params(params: dict[str, Any]) -> dict[str, str]:
    if set(params) != set(_PARAMS) or not all(isinstance(params[k], str) for k in _PARAMS):
        raise ValueError("pedido de auditoria inválido")
    if (
        not _IDENT.fullmatch(params["principal"])
        or not _IDENT.fullmatch(params["project"])
        or not _IDENT.fullmatch(params["revision"])
        or not _DIGEST.fullmatch(params["activation_digest"])
        or not _KEY.fullmatch(params["idempotency_key"])
    ):
        raise ValueError("pedido de auditoria inválido")
    return dict(params)


def _anchor_usable() -> bool:
    """Âncora configurada precisa existir e aceitar escrita (trava e selo).

    Pega, na partida, um bind que sumiu (por exemplo, o overlay da âncora
    aplicado antes do `compose.worker-admin.yaml`, cujo `!override` apaga os
    volumes): sem isso a falha só apareceria na primeira coleta. O log não
    traz o caminho. Sem a variável, a ponte já fica desligada adiante.
    """
    import os

    from kairos_security.audit_composition import ANCHOR_ENV

    value = os.environ.get(ANCHOR_ENV)
    if not value:
        return True
    anchor = Path(value)
    if anchor.is_dir() and os.access(anchor, os.W_OK | os.X_OK):
        return True
    _LOG.error(
        "Monitor de auditoria desligado: âncora de auditoria configurada, mas ausente "
        "ou sem escrita no broker; confira o overlay compose.audit-anchor.yaml e a ordem "
        "dos arquivos da stack"
    )
    return False


class AuditBridge:
    """Lado do broker: atende ``audit.collect`` com o ``AuditService`` local."""

    def __init__(self, backend, *, grace: float = 2.0) -> None:
        self.backend = backend
        self.grace = grace
        self.authority_timeout = AUTHORITY_TIMEOUT
        self.max_inflight = MAX_INFLIGHT
        self.served = 0
        self._tasks: dict[str, asyncio.Task] = {}
        #: Vagas do teto reservadas por admissões ainda resolvendo o grant.
        self._reserved = 0
        #: Pedido de cada chave admitida, para conferir as consultas seguintes.
        self._admitted: dict[str, dict[str, str]] = {}

    @classmethod
    def configured(cls, home, *, grace: float = 2.0) -> AuditBridge | None:
        """Composição do broker; ``None`` sem autoridade/âncora configuradas."""
        from kairos_cron.security_monitor import AuditBackend, configured_audit_backend

        if not _anchor_usable():
            return None
        backend = configured_audit_backend(Path(home), process="broker")
        if not isinstance(backend, AuditBackend):
            return None
        return cls(backend, grace=grace)

    async def admit(self, params: dict[str, Any]) -> dict | None:
        """Sob a cerca compartilhada: confere o pedido e dispara a coleta.

        Toda chamada resolve o grant ativado (autoridade com prazo), inclusive
        para uma chave já admitida, que ainda precisa ter o mesmo principal,
        projeto, revisão e digest: o desfecho de uma coleta só volta a quem a
        pediu, com a autorização ainda vigente. Devolve um desfecho imediato
        (recusa ou espera) ou ``None`` quando a coleta foi disparada ou já existe.
        """
        values = _valid_params(params)
        key = values["idempotency_key"]
        admitted = self._admitted.get(key)
        if admitted is not None and admitted != values:
            return {"outcome": "failure", "code": "authority_denied", "run_id": None}
        reserved = False
        if key not in self._tasks:
            # A vaga do teto é reservada antes do `await`: admissões simultâneas
            # não passam todas pela checagem antes de alguma criar a tarefa.
            if self._inflight() + self._reserved >= self.max_inflight:
                return dict(_PENDING)  # teto de coletas: espera, não falha
            self._reserved += 1
            reserved = True
        try:
            refusal = await self._resolve_grant(values)
            if refusal is not None:
                return refusal
            if key not in self._tasks:
                self._prune()
                self._admitted[key] = values
                self._tasks[key] = asyncio.create_task(
                    asyncio.to_thread(self._collect, values), name="audit-bridge-collect"
                )
            return None
        finally:
            if reserved:
                self._reserved -= 1

    async def _resolve_grant(self, values: dict[str, str]) -> dict | None:
        """O grant vigente do digest, com prazo; recusa ou espera, ou ``None``."""
        from kairos_cron.security_monitor import (
            REGISTRATION_STALE,
            _activated_read_grant,
            _registration_stale,
        )

        try:
            if await asyncio.to_thread(
                _registration_stale,
                self.backend.authority,
                values["project"],
                lock_timeout=self.authority_timeout,
            ):
                return {"outcome": "failure", "code": REGISTRATION_STALE, "run_id": None}
            grant, any_current = await asyncio.to_thread(
                _activated_read_grant,
                self.backend.authority,
                values["principal"],
                values["project"],
                values["revision"],
                values["activation_digest"],
                lock_timeout=self.authority_timeout,
            )
        except BlockingIOError:
            return dict(_PENDING)  # trava da autoridade ocupada: espera, não falha
        except Exception:  # noqa: BLE001 - autoridade indisponível, sanitizada
            return {"outcome": "failure", "code": "authority_denied", "run_id": None}
        if grant is None:
            code = "audit_activation_stale" if any_current else "authority_denied"
            return {"outcome": "failure", "code": code, "run_id": None}
        return None

    def _collect(self, values: dict[str, str]):
        from kairos_cron.security_monitor import collect_audit

        monitor = {k: values[k] for k in ("principal", "project", "revision")}
        return collect_audit(
            self.backend,
            monitor,
            values["idempotency_key"],
            activation_digest=values["activation_digest"],
        )

    async def outcome(self, key: str) -> dict:
        """Fora da cerca: espera até ``grace`` e devolve o desfecho ou ``pending``."""
        task = self._tasks.get(key)
        if task is None:
            return {"outcome": "pending"}
        try:
            async with asyncio.timeout(self.grace):
                run_id, observed = await asyncio.shield(task)
        except TimeoutError:
            return {"outcome": "pending"}
        except Exception:  # noqa: BLE001 - coleta indisponível é falha explícita
            self._forget(key)
            return {"outcome": "failure", "code": "audit_execution_failed", "run_id": None}
        self._forget(key)
        self.served += 1
        return encode_outcome(run_id, observed)

    def _inflight(self) -> int:
        return sum(not task.done() for task in self._tasks.values())

    def _forget(self, key: str) -> None:
        self._tasks.pop(key, None)
        self._admitted.pop(key, None)

    def _prune(self) -> None:
        done = [key for key, task in self._tasks.items() if task.done()]
        for key in done[: max(0, len(self._tasks) - MAX_RESULTS)]:
            self._forget(key)


class BrokerAuditBackend:
    """Lado Web: o tick pede a coleta ao broker pelo socket de runtime."""

    def __init__(self, socket_path: str | Path, *, timeout: float = 30.0) -> None:
        self.socket_path = Path(socket_path)
        self.timeout = timeout

    async def collect(self, monitor: dict, key: str, *, activation_digest: str):
        from kairos_cron.security_monitor import AuditFailure
        from kairos_runtime.client import RuntimeClient
        from kairos_runtime.errors import RuntimeErrorInfo

        client = RuntimeClient(self.socket_path)
        try:
            async with asyncio.timeout(self.timeout):
                value = await client.audit_collect(
                    principal=monitor["principal"],
                    project=monitor["project"],
                    revision=monitor["revision"],
                    activation_digest=activation_digest,
                    idempotency_key=key,
                )
        except (RuntimeErrorInfo, TimeoutError):
            # Broker ausente, sem o método, recusando ou lento: indisponível.
            return None, AuditFailure("audit_unavailable")
        finally:
            await client.aclose()
        return decode_outcome(
            value, expected={"project": monitor["project"], "revision": monitor["revision"]}
        )
