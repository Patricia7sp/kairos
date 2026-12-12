"""Investigação somente leitura sobre o diário de segurança.

Regras determinísticas produzem **hipóteses** com confiança em (0, 1) — nunca
"invasão confirmada". A ausência de eventos não prova ausência de atividade:
diário ausente ou inválido devolve ``unavailable``/``error`` sem hipóteses e
com a limitação explícita, nunca um "nada encontrado" verde.

Este módulo só lê. Não grava, não aplica retenção, não remove eventos e não
executa nada: corrigir é proposta para a superfície autorizada, não ação do
investigador.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from kairos_security.events import (
    CATALOG,
    CORRUPTION_LIMITATION,
    degradation_snapshot,
    load_security_events,
    valid_project_id,
)

__all__ = ["Hypothesis", "InvestigationReport", "investigate", "project_timeline"]

BURST_WINDOW = timedelta(minutes=10)
BURST_MEDIUM = 5
BURST_HIGH = 15
SCOPE_REPEAT = 3
CHANGE_FOLLOW_WINDOW = timedelta(hours=1)
CHANGE_FOLLOW_DENIALS = 3
_MAX_EVENT_IDS = 50
_MAX_TIMELINE = 2000

_SCOPE_REASONS = frozenset(
    {"outside_root", "protected_location", "link_or_special_file", "escape_attempt"}
)
_CHANGES = frozenset(code for code, spec in CATALOG.items() if spec.action.endswith("_change"))
_SUMMARIES = {
    "denial_burst": "Possível sondagem: rajada de negações concentrada em poucos minutos.",
    "out_of_scope": "Possível tentativa de acesso fora do escopo autorizado do projeto.",
    "change_then_denial": "Mudança de política, credencial ou skill a revisar; "
    "negações posteriores elevam a suspeita.",
}
_LIMITATIONS = (
    "Hipóteses derivadas de regras fixas; não confirmam intrusão.",
    "Ausência de eventos não prova ausência de atividade: só pontos instrumentados emitem.",
)

Level = Literal["low", "medium", "high"]


@dataclass(frozen=True, slots=True)
class Hypothesis:
    rule: str
    confidence: float
    level: Level
    summary: str
    event_ids: tuple[str, ...]
    first_seen: str
    last_seen: str
    project_id: str | None
    status: Literal["hypothesis"] = "hypothesis"

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "status": self.status,
            "confidence": self.confidence,
            "level": self.level,
            "summary": self.summary,
            "event_ids": list(self.event_ids),
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "project_id": self.project_id,
        }


@dataclass(frozen=True, slots=True)
class InvestigationReport:
    state: Literal["ready", "unavailable", "error"]
    hypotheses: tuple[Hypothesis, ...]
    events_considered: int
    window_start: str
    window_end: str
    project_id: str | None
    limitations: tuple[str, ...]
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "error": self.error,
            "project_id": self.project_id,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "events_considered": self.events_considered,
            "hypotheses": [hypothesis.as_dict() for hypothesis in self.hypotheses],
            "limitations": list(self.limitations),
        }


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("horário sem fuso")
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def _level(confidence: float) -> Level:
    if confidence >= 0.75:
        return "high"
    if confidence >= 0.45:
        return "medium"
    return "low"


def _hypothesis(rule: str, confidence: float, events: list[dict], project: str | None):
    return Hypothesis(
        rule=rule,
        confidence=confidence,
        level=_level(confidence),
        summary=_SUMMARIES[rule],
        event_ids=tuple(event["event_id"] for event in events[:_MAX_EVENT_IDS]),
        first_seen=events[0]["timestamp"],
        last_seen=events[-1]["timestamp"],
        project_id=project,
    )


def _is_denial(event: dict) -> bool:
    return CATALOG[event["code"]].denial


def _burst_key(event: dict) -> tuple[str, ...]:
    if event["project_id"] is not None:
        return ("project", event["project_id"])
    return ("global", event["code"], event["target_ref"])


def _densest(events: list[dict]) -> list[dict]:
    best: list[dict] = []
    start = 0
    for end, event in enumerate(events):
        moment = _parse(event["timestamp"])
        while moment - _parse(events[start]["timestamp"]) > BURST_WINDOW:
            start += 1
        if end - start + 1 > len(best):
            best = events[start : end + 1]
    return best


def _denial_bursts(events: list[dict]) -> list[Hypothesis]:
    groups: dict[tuple[str, ...], list[dict]] = defaultdict(list)
    for event in events:
        if _is_denial(event):
            groups[_burst_key(event)].append(event)
    found = []
    for key, group in sorted(groups.items()):
        dense = _densest(group)
        if len(dense) < BURST_MEDIUM:
            continue
        confidence = 0.8 if len(dense) >= BURST_HIGH else 0.5
        project = key[1] if key[0] == "project" else None
        found.append(_hypothesis("denial_burst", confidence, dense, project))
    return found


def _scope_escapes(events: list[dict]) -> list[Hypothesis]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        if _is_denial(event) and event["project_id"] and event["reason"] in _SCOPE_REASONS:
            groups[event["project_id"]].append(event)
    return [
        _hypothesis("out_of_scope", 0.6 if len(group) >= SCOPE_REPEAT else 0.3, group, project)
        for project, group in sorted(groups.items())
    ]


def _changes_then_denials(events: list[dict], project: str | None) -> list[Hypothesis]:
    found = []
    denials = [event for event in events if _is_denial(event)]
    for change in (event for event in events if event["code"] in _CHANGES):
        start = _parse(change["timestamp"])
        following = [
            event
            for event in denials
            if start < _parse(event["timestamp"]) <= start + CHANGE_FOLLOW_WINDOW
        ]
        confidence = 0.6 if len(following) >= CHANGE_FOLLOW_DENIALS else 0.2
        found.append(_hypothesis("change_then_denial", confidence, [change, *following], project))
    return found


def _persisted_degradation(home: Path) -> bool:
    from kairos_observability.security_journal import read_degradation

    try:
        counts = read_degradation(home)["counts"]
    except (OSError, ValueError, TypeError):
        return False
    return any(counts.values())


def _in_scope(event: dict, project: str | None) -> bool:
    if project is None:
        return True
    if event["project_id"] == project:
        return True
    return event["project_id"] is None and CATALOG[event["code"]].timeline


def investigate(
    home: Path,
    *,
    project_id: str | None = None,
    now: datetime | None = None,
    window: timedelta = timedelta(hours=24),
    tolerate_corruption: bool = False,
) -> InvestigationReport:
    """Aplica as regras de suspeita aos eventos da janela; somente leitura."""
    moment = now if now is not None else datetime.now(UTC)
    lower, upper = _stamp(moment - window), _stamp(moment)
    limitations = list(_LIMITATIONS)
    if degradation_snapshot()["degraded"] or _persisted_degradation(home):
        limitations.append("Houve falha ou supressão de emissão; o diário pode estar incompleto.")

    def report(state, hypotheses=(), considered=0, error=None):
        if state != "ready":
            limitations.append("Diário indisponível ou inválido: nenhuma conclusão é possível.")
        return InvestigationReport(
            state=state,
            hypotheses=tuple(hypotheses),
            events_considered=considered,
            window_start=lower,
            window_end=upper,
            project_id=project_id,
            limitations=tuple(limitations),
            error=error,
        )

    if project_id is not None and not valid_project_id(project_id):
        return report("error", error="invalid_project")
    loaded = load_security_events(home, tolerate_corruption=tolerate_corruption)
    if loaded.state != "ready":
        return report(loaded.state, error=loaded.error)
    if loaded.skipped_lines:
        limitations.append(CORRUPTION_LIMITATION)
    events = loaded.events
    selected = [
        event
        for event in events
        if lower <= event["timestamp"] <= upper and _in_scope(event, project_id)
    ]
    hypotheses = [
        *_denial_bursts(selected),
        *_scope_escapes(selected),
        *_changes_then_denials(selected, project_id),
    ]
    hypotheses.sort(key=lambda item: (-item.confidence, item.first_seen, item.rule))
    return report("ready", hypotheses, len(selected))


_TIMELINE_FIELDS = (
    "event_id",
    "timestamp",
    "code",
    "component",
    "action",
    "result",
    "policy_decision",
    "reason",
    "count",
    "target_ref",
    "session_id",
    "task_id",
    "parent_task_id",
    "policy_revision",
    "config_revision",
    "tool_call_id",
)


def project_timeline(
    home: Path,
    project_id: str,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 500,
    tolerate_corruption: bool = False,
) -> dict[str, Any]:
    """Eventos do projeto e eventos globais declarados no catálogo, em ordem."""

    def response(state, entries=None, error=None):
        payload: dict[str, Any] = {
            "state": state,
            "project_id": None if error == "invalid_filters" else project_id,
            "entries": entries or [],
            "source": "security-events",
        }
        if error is not None:
            payload["error"] = error
        return payload

    try:
        if not valid_project_id(project_id):
            raise ValueError
        if type(limit) is not int or not 1 <= limit <= _MAX_TIMELINE:
            raise ValueError
        lower = None if since is None else _stamp(since)
        upper = None if until is None else _stamp(until)
    except (ValueError, TypeError):
        return response("error", error="invalid_filters")
    loaded = load_security_events(home, tolerate_corruption=tolerate_corruption)
    if loaded.state != "ready":
        return response(loaded.state, error=loaded.error)
    events = loaded.events
    entries = []
    for event in events:
        if not _in_scope(event, project_id):
            continue
        if (lower is not None and event["timestamp"] < lower) or (
            upper is not None and event["timestamp"] > upper
        ):
            continue
        entry = {name: event.get(name) for name in _TIMELINE_FIELDS}
        entry["scope"] = "project" if event["project_id"] == project_id else "global"
        entries.append(entry)
    payload = response("ready", entries[-limit:])
    if tolerate_corruption:
        payload["skipped_lines"] = loaded.skipped_lines
        payload["limitations"] = [CORRUPTION_LIMITATION] if loaded.skipped_lines else []
    return payload
