"""Retenção do diário de segurança: idade, teto, aviso antes do descarte e hold.

Regras:

- Um segmento (dia UTC) expira ``days`` dias após o fim do seu dia.
- Sob pressão (total acima de ``pressure_ratio`` do teto), os segmentos mais
  antigos — nunca o do dia corrente — tornam-se candidatos até o total voltar
  abaixo da fração.
- Nenhum candidato é descartado sem aviso registrado há pelo menos
  ``warn_lead``; a primeira passagem só agenda (evento
  ``retention.discard_scheduled``). Expiração por idade também espera a data.
- Segmento coberto por hold de incidente nunca é descartado; ao ficar sob hold
  o aviso anterior é esquecido, e a liberação exige um aviso novo.
- ``retention_status`` é somente leitura; ``apply_retention`` é a única
  operação que apaga, e só segmentos ``due``.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal

from kairos_observability.security_journal import (
    RetentionPolicy,
    day_files,
    load_retention_policy,
    open_private,
    security_directory,
    segment_sizes,
)
from kairos_observability.service_events import _write_all

__all__ = [
    "Hold",
    "RetentionReport",
    "SegmentState",
    "apply_retention",
    "list_holds",
    "place_hold",
    "release_hold",
    "retention_status",
]

_HOLDS = "holds.json"
_STATE = "retention-state.json"
_MAX_STATE_BYTES = 64 * 1024
_MAX_HOLDS = 64
_MAX_HOLD_SPAN = timedelta(days=366)
_HOLD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")

State = Literal["kept", "scheduled", "due", "held", "pending_warning"]
Cause = Literal["age", "storage_pressure"]


@dataclass(frozen=True, slots=True)
class Hold:
    hold_id: str
    start: date
    end: date
    placed_at: str

    def covers(self, day: date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True, slots=True)
class SegmentState:
    day: date
    bytes: int
    state: State
    cause: Cause | None = None
    discard_not_before: datetime | None = None


@dataclass(frozen=True, slots=True)
class RetentionReport:
    state: Literal["ready", "unavailable", "error"]
    policy: RetentionPolicy | None = None
    total_bytes: int = 0
    segments: tuple[SegmentState, ...] = ()
    holds: tuple[Hold, ...] = ()
    scheduled: tuple[date, ...] = ()
    discarded: tuple[date, ...] = ()
    #: Candidatos cujo aviso não pôde ser gravado; não serão descartados.
    warning_failed: tuple[date, ...] = ()
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "error": self.error,
            "policy": None
            if self.policy is None
            else {
                "retention_days": self.policy.days,
                "max_bytes": self.policy.max_bytes,
                "warn_lead_hours": int(self.policy.warn_lead.total_seconds() // 3600),
            },
            "total_bytes": self.total_bytes,
            "segments": [
                {
                    "day": segment.day.isoformat(),
                    "bytes": segment.bytes,
                    "state": segment.state,
                    "cause": segment.cause,
                    "discard_not_before": _iso(segment.discard_not_before),
                }
                for segment in self.segments
            ],
            "holds": [
                {
                    "hold_id": hold.hold_id,
                    "start": hold.start.isoformat(),
                    "end": hold.end.isoformat(),
                    "placed_at": hold.placed_at,
                }
                for hold in self.holds
            ],
            "scheduled": [day.isoformat() for day in self.scheduled],
            "discarded": [day.isoformat() for day in self.discarded],
            "warning_failed": [day.isoformat() for day in self.warning_failed],
        }


def _iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _now(now: datetime | None) -> datetime:
    moment = now if now is not None else datetime.now(UTC)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("relógio sem fuso")
    return moment.astimezone(UTC)


# -- arquivos auxiliares --------------------------------------------------------


def _read_json(directory: int, name: str) -> Any:
    try:
        with open_private(directory, name) as descriptor:
            body = os.read(descriptor, _MAX_STATE_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(body) > _MAX_STATE_BYTES:
        raise ValueError("estado de retenção grande demais")
    return json.loads(body.decode("utf-8"))


def _write_json(directory: int, name: str, value: Any) -> None:
    body = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if len(body) > _MAX_STATE_BYTES:
        raise ValueError("estado de retenção grande demais")
    temporary = f".{name}.tmp"
    try:
        os.unlink(temporary, dir_fd=directory)
    except FileNotFoundError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        _write_all(descriptor, body)
    finally:
        os.close(descriptor)
    os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def _load_holds(directory: int) -> list[Hold]:
    raw = _read_json(directory, _HOLDS)
    if raw is None:
        return []
    if not isinstance(raw, dict) or set(raw) != {"holds"} or not isinstance(raw["holds"], list):
        raise ValueError("holds inválidos")
    holds = []
    for item in raw["holds"][: _MAX_HOLDS + 1]:
        if not isinstance(item, dict) or set(item) != {"hold_id", "start", "end", "placed_at"}:
            raise ValueError("hold inválido")
        hold = Hold(
            _hold_id(item["hold_id"]),
            date.fromisoformat(item["start"]),
            date.fromisoformat(item["end"]),
            str(item["placed_at"])[:40],
        )
        _check_span(hold.start, hold.end)
        holds.append(hold)
    if len(holds) > _MAX_HOLDS:
        raise ValueError("holds demais")
    return holds


def _store_holds(directory: int, holds: list[Hold]) -> None:
    _write_json(
        directory,
        _HOLDS,
        {
            "holds": [
                {
                    "hold_id": hold.hold_id,
                    "start": hold.start.isoformat(),
                    "end": hold.end.isoformat(),
                    "placed_at": hold.placed_at,
                }
                for hold in holds
            ]
        },
    )


def _load_warned(directory: int) -> dict[date, datetime]:
    raw = _read_json(directory, _STATE)
    if raw is None:
        return {}
    if not isinstance(raw, dict) or set(raw) != {"warned"} or not isinstance(raw["warned"], dict):
        raise ValueError("estado de retenção inválido")
    warned = {}
    for day, moment in raw["warned"].items():
        parsed = datetime.fromisoformat(moment)
        if parsed.tzinfo is None:
            raise ValueError("estado de retenção sem fuso")
        warned[date.fromisoformat(day)] = parsed
    return warned


def _store_warned(directory: int, warned: dict[date, datetime]) -> None:
    _write_json(
        directory,
        _STATE,
        {"warned": {day.isoformat(): _iso(moment) for day, moment in sorted(warned.items())}},
    )


def _hold_id(value: object) -> str:
    if not isinstance(value, str) or not _HOLD_ID.fullmatch(value):
        raise ValueError("hold_id inválido")
    return value


def _check_span(start: date, end: date) -> None:
    if not isinstance(start, date) or not isinstance(end, date):
        raise ValueError("período inválido")
    if end < start or end - start > _MAX_HOLD_SPAN:
        raise ValueError("período de hold inválido")


# -- plano ------------------------------------------------------------------------


def _expiry(day: date, policy: RetentionPolicy) -> datetime:
    return datetime.combine(day + timedelta(days=1), time.min, UTC) + timedelta(days=policy.days)


def _plan(
    sizes: dict[date, int],
    holds: list[Hold],
    warned: dict[date, datetime],
    policy: RetentionPolicy,
    now: datetime,
) -> list[SegmentState]:
    today = now.date()
    days = sorted(sizes)
    held = {day for day in days if any(hold.covers(day) for hold in holds)}
    causes: dict[date, Cause] = {}
    for day in days:
        if now >= _expiry(day, policy) - policy.warn_lead:
            causes[day] = "age"
    total = sum(sizes.values())
    target = policy.max_bytes * policy.pressure_ratio
    projected = total - sum(sizes[day] for day in causes if day not in held)
    for day in days:
        if projected <= target:
            break
        if day == today or day in held or day in causes:
            continue
        causes[day] = "storage_pressure"
        projected -= sizes[day]
    plan = []
    for day in days:
        cause = causes.get(day)
        if cause is None:
            plan.append(SegmentState(day, sizes[day], "kept"))
            continue
        if day in held:
            plan.append(SegmentState(day, sizes[day], "held", cause))
            continue
        not_before = (warned.get(day) or now) + policy.warn_lead
        if cause == "age":
            not_before = max(not_before, _expiry(day, policy))
        state: State = "due" if day in warned and now >= not_before else "scheduled"
        plan.append(SegmentState(day, sizes[day], state, cause, not_before))
    return plan


def _report(
    state: str,
    policy: RetentionPolicy | None = None,
    *,
    plan: list[SegmentState] | None = None,
    holds: list[Hold] | None = None,
    scheduled: tuple[date, ...] = (),
    discarded: tuple[date, ...] = (),
    warning_failed: tuple[date, ...] = (),
    error: str | None = None,
) -> RetentionReport:
    segments = tuple(plan or ())
    return RetentionReport(
        state=state,  # type: ignore[arg-type]
        policy=policy,
        total_bytes=sum(segment.bytes for segment in segments),
        segments=segments,
        holds=tuple(holds or ()),
        scheduled=scheduled,
        discarded=discarded,
        warning_failed=warning_failed,
        error=error,
    )


def _policy(home: Path, policy: RetentionPolicy | None) -> RetentionPolicy:
    return policy if policy is not None else load_retention_policy(home)


def retention_status(
    home: Path, *, policy: RetentionPolicy | None = None, now: datetime | None = None
) -> RetentionReport:
    """Plano de retenção atual, sem criar, avisar nem apagar nada."""
    try:
        applied = _policy(home, policy)
        moment = _now(now)
    except ValueError:
        return _report("error", error="invalid_policy")
    try:
        with security_directory(home, create=False, exclusive=False) as directory:
            sizes = segment_sizes(directory)
            holds = _load_holds(directory)
            warned = _load_warned(directory)
    except FileNotFoundError:
        return _report("unavailable", applied)
    except (OSError, ValueError, TypeError):
        return _report("error", applied, error="unsafe_or_invalid_journal")
    plan = _plan(sizes, holds, warned, applied, moment)
    scheduled = tuple(segment.day for segment in plan if segment.state == "scheduled")
    return _report("ready", applied, plan=plan, holds=holds, scheduled=scheduled)


def _sweep(
    home: Path, applied: RetentionPolicy, moment: datetime
) -> tuple[list[SegmentState], list[Hold], list[SegmentState], list[SegmentState]]:
    """Fase travada: descarta os ``due`` e separa os candidatos a aviso."""
    candidates: list[SegmentState] = []
    removed: list[SegmentState] = []
    with security_directory(home, create=False, exclusive=True) as directory:
        sizes = segment_sizes(directory)
        holds = _load_holds(directory)
        warned = _load_warned(directory)
        plan = _plan(sizes, holds, warned, applied, moment)
        for segment in plan:
            if segment.state == "scheduled" and segment.day not in warned:
                candidates.append(segment)
            elif segment.state == "due":
                for name in day_files(directory, segment.day):
                    os.unlink(name, dir_fd=directory)
                removed.append(segment)
            if segment.state in ("held", "kept", "due"):
                warned.pop(segment.day, None)
        for day in set(warned) - set(sizes):
            warned.pop(day)
        _store_warned(directory, warned)
        os.fsync(directory)
    return plan, holds, candidates, removed


def apply_retention(
    home: Path, *, policy: RetentionPolicy | None = None, now: datetime | None = None
) -> RetentionReport:
    """Agenda (avisando) e descarta segmentos conforme o plano; respeita holds."""
    try:
        applied = _policy(home, policy)
        moment = _now(now)
    except ValueError:
        return _report("error", error="invalid_policy")
    try:
        plan, holds, candidates, removed = _sweep(home, applied, moment)
    except FileNotFoundError:
        return _report("unavailable", applied)
    except (OSError, ValueError, TypeError):
        return _report("error", applied, error="unsafe_or_invalid_journal")
    for segment in removed:
        _emit(home, "retention.discarded", segment, moment=moment, policy=applied)
    # O aviso só conta se o evento foi gravado: sem registro, não há agendamento
    # e a próxima passagem tenta avisar de novo.
    announced = [
        segment
        for segment in candidates
        if _emit(home, "retention.discard_scheduled", segment, moment=moment, policy=applied)
    ]
    failed = {segment.day for segment in candidates} - {segment.day for segment in announced}
    if announced:
        try:
            with security_directory(home, create=False, exclusive=True) as directory:
                warned = _load_warned(directory)
                for segment in announced:
                    warned.setdefault(segment.day, moment)
                _store_warned(directory, warned)
        except (OSError, ValueError, TypeError):
            return _report("error", applied, error="warning_not_persisted")
    gone = {segment.day for segment in removed}
    final = [
        replace(segment, state="pending_warning") if segment.day in failed else segment
        for segment in plan
        if segment.day not in gone
    ]
    return _report(
        "ready",
        applied,
        plan=final,
        holds=holds,
        scheduled=tuple(segment.day for segment in final if segment.state == "scheduled"),
        discarded=tuple(sorted(gone)),
        warning_failed=tuple(sorted(failed)),
    )


def _emit(
    home: Path, code: str, segment: SegmentState, *, moment: datetime, policy: RetentionPolicy
) -> bool:
    from kairos_security.events import emit_security_event

    return emit_security_event(
        code,
        result="discarded" if code == "retention.discarded" else "scheduled",
        reason=segment.cause or "age",
        target_ref=f"segment:{segment.day:%Y%m%d}",
        home=home,
        clock=lambda: moment,
        policy=policy,
    ).ok


# -- holds ------------------------------------------------------------------------


def list_holds(home: Path) -> tuple[Hold, ...]:
    try:
        with security_directory(home, create=False, exclusive=False) as directory:
            return tuple(_load_holds(directory))
    except FileNotFoundError:
        return ()


def place_hold(
    home: Path, hold_id: str, *, start: date, end: date, now: datetime | None = None
) -> Hold:
    """Preserva os segmentos de ``start`` a ``end`` (inclusive) até a liberação."""
    moment = _now(now)
    hold = Hold(_hold_id(hold_id), start, end, _iso(moment) or "")
    _check_span(start, end)
    with security_directory(home, create=True, exclusive=True) as directory:
        holds = _load_holds(directory)
        if any(existing.hold_id == hold.hold_id for existing in holds):
            raise ValueError("hold já existe")
        if len(holds) >= _MAX_HOLDS:
            raise ValueError("holds demais")
        _store_holds(directory, [*holds, hold])
    _emit_hold(home, "retention.hold_placed", "placed", hold, moment)
    return hold


def release_hold(home: Path, hold_id: str, *, now: datetime | None = None) -> bool:
    moment = _now(now)
    identifier = _hold_id(hold_id)
    try:
        with security_directory(home, create=False, exclusive=True) as directory:
            holds = _load_holds(directory)
            remaining = [hold for hold in holds if hold.hold_id != identifier]
            if len(remaining) == len(holds):
                return False
            _store_holds(directory, remaining)
    except FileNotFoundError:
        return False
    released = next(hold for hold in holds if hold.hold_id == identifier)
    _emit_hold(home, "retention.hold_released", "released", released, moment)
    return True


def _emit_hold(home: Path, code: str, result: str, hold: Hold, moment: datetime) -> None:
    from kairos_security.events import emit_security_event

    emit_security_event(
        code,
        result=result,
        reason="incident",
        target_ref=f"hold:{hold.hold_id}",
        home=home,
        clock=lambda: moment,
    )
