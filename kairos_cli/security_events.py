"""`kairos security-events`: leitura, investigação, retenção e hold do diário de segurança.

Leitura (`list`, `timeline`, `investigate`, `retention` sem `--apply`) não cria
estado. Só `retention --apply`, `hold` e `release` alteram o diário, e cada um
registra o próprio evento.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path


def _moment(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("informe o fuso horário (ex.: 2026-12-01T00:00:00Z)")
    return parsed.astimezone(UTC)


def _emit(args, payload: dict, lines: list[str]) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for line in lines:
            print(line)


def _event_line(event: dict) -> str:
    scope = event.get("project_id") or "global"
    return (
        f"{event['timestamp']} {event['code']} {event['result']} "
        f"motivo={event['reason']} alvo={event['target_ref']} projeto={scope}"
    )


def _state_line(state: str) -> str:
    if state == "unavailable":
        return "O diário de segurança ainda não existe."
    return "Não foi possível ler o diário de segurança com segurança."


def run_security_events(home: Path, args) -> int:
    command = getattr(args, "security_events_command", None) or "list"
    try:
        if command == "list":
            return _list(home, args)
        if command == "status":
            return _status(home, args)
        if command == "timeline":
            return _timeline(home, args)
        if command == "investigate":
            return _investigate(home, args)
        if command == "retention":
            return _retention(home, args)
        if command == "hold":
            return _hold(home, args)
        if command == "release":
            return _release(home, args)
    except ValueError as exc:
        print(f"Erro: {exc}")
        return 2
    print(f"Subcomando desconhecido: {command}")
    return 2


def _list(home: Path, args) -> int:
    from kairos_security.events import read_security_events

    result = read_security_events(
        home,
        limit=args.limit,
        project_id=args.project,
        tolerate_corruption=args.tolerate_corruption,
    )
    lines = [_event_line(event) for event in result["events"]]
    if result["state"] != "ready":
        lines = [_state_line(result["state"])]
    elif not lines:
        lines = ["Nenhum evento corresponde aos filtros."]
    _emit(args, result, lines)
    return 0 if result["state"] == "ready" else 1


def _status(home: Path, args) -> int:
    from kairos_observability.security_journal import (
        RetentionPolicy,
        journal_status,
        load_retention_policy,
        read_degradation,
    )

    reset_from = None
    if getattr(args, "reset_degradation", False):
        from kairos_security.events import reset_degradation

        try:
            reset_from = reset_degradation(home)["previous"]
        except FileNotFoundError:
            reset_from = None
        except (OSError, ValueError, TypeError):
            payload = {"state": "error", "error": "reset_failed"}
            _emit(args, payload, ["Não foi possível zerar a degradação."])
            return 1
    config_invalid = False
    try:
        policy = load_retention_policy(home)
    except ValueError:
        policy, config_invalid = RetentionPolicy(), True
    try:
        journal = journal_status(home, policy)
        degradation = read_degradation(home)
    except FileNotFoundError:
        payload = {"state": "unavailable"}
        _emit(args, payload, [_state_line("unavailable")])
        return 1
    except (OSError, ValueError, TypeError):
        payload = {"state": "error", "error": "unsafe_or_invalid_journal"}
        _emit(args, payload, [_state_line("error")])
        return 1
    payload = {
        "state": "ready",
        "config_invalid": config_invalid,
        "journal": journal,
        "degradation": degradation,
    }
    if reset_from is not None:
        payload["reset_from"] = reset_from
    counts = " ".join(f"{key}={value}" for key, value in degradation["counts"].items())
    lines = [
        f"Uso: {journal['total_bytes']}/{journal['max_bytes']} B "
        f"({journal['usage_ratio']:.0%}); anônimo {journal['anonymous_bytes']}/"
        f"{journal['anonymous_budget_bytes']} B",
        f"Degradação acumulada: {counts}",
    ]
    if journal["at_ceiling"]:
        lines.append("Aviso: diário no teto; novos eventos são recusados (storage_full).")
    elif journal["near_ceiling"]:
        lines.append("Aviso: diário próximo do teto; aplique a retenção.")
    if config_invalid:
        lines.append("Aviso: security_events inválido no config.yaml; usando os padrões.")
    _emit(args, payload, lines)
    return 0


def _timeline(home: Path, args) -> int:
    from kairos_security.investigation import project_timeline

    result = project_timeline(
        home,
        args.project,
        since=_moment(args.since),
        until=_moment(args.until),
        limit=args.limit,
        tolerate_corruption=args.tolerate_corruption,
    )
    lines = [f"[{entry['scope']}] {_event_line(entry)}" for entry in result["entries"]]
    if result["state"] != "ready":
        lines = [_state_line(result["state"])]
    elif not lines:
        lines = ["Nenhum evento no período."]
    _emit(args, result, lines)
    return 0 if result["state"] == "ready" else 1


def _investigate(home: Path, args) -> int:
    from kairos_security.investigation import investigate

    report = investigate(
        home,
        project_id=args.project,
        window=timedelta(hours=args.hours),
        tolerate_corruption=args.tolerate_corruption,
    )
    lines = [
        f"[{item.level} {item.confidence:.1f}] {item.rule}: {item.summary} "
        f"({len(item.event_ids)} eventos, {item.first_seen} → {item.last_seen})"
        for item in report.hypotheses
    ]
    if report.state != "ready":
        lines = [_state_line(report.state)]
    elif not lines:
        lines = ["Nenhuma regra de suspeita disparou na janela."]
    lines.extend(f"Limitação: {text}" for text in report.limitations)
    _emit(args, report.as_dict(), lines)
    return 0 if report.state == "ready" else 1


def _retention(home: Path, args) -> int:
    from kairos_observability.security_retention import apply_retention, retention_status

    report = apply_retention(home) if args.apply else retention_status(home)
    payload = report.as_dict()
    lines = [
        f"{segment['day']} {segment['bytes']}B {segment['state']}"
        + (f" causa={segment['cause']}" if segment["cause"] else "")
        + (
            f" descarte_a_partir_de={segment['discard_not_before']}"
            if segment["discard_not_before"]
            else ""
        )
        for segment in payload["segments"]
    ]
    if report.state == "error":
        lines = [f"Retenção não aplicada: {report.error}."]
    elif report.state == "unavailable":
        lines = [_state_line("unavailable")]
    lines.extend(f"Descartado: {day}" for day in payload["discarded"])
    _emit(args, payload, lines)
    return 0 if report.state == "ready" else 1


def _hold(home: Path, args) -> int:
    from kairos_observability.security_retention import place_hold

    hold = place_hold(
        home, args.id, start=date.fromisoformat(args.start), end=date.fromisoformat(args.end)
    )
    payload = {
        "state": "placed",
        "hold_id": hold.hold_id,
        "start": hold.start.isoformat(),
        "end": hold.end.isoformat(),
    }
    _emit(args, payload, [f"Hold {hold.hold_id} ativo de {hold.start} a {hold.end}."])
    return 0


def _release(home: Path, args) -> int:
    from kairos_observability.security_retention import release_hold

    released = release_hold(home, args.id)
    payload = {"state": "released" if released else "not_found", "hold_id": args.id}
    _emit(args, payload, [f"Hold {args.id} liberado." if released else "Hold não encontrado."])
    return 0 if released else 1


def _hours(value: str) -> int:
    from argparse import ArgumentTypeError

    try:
        hours = int(value)
    except ValueError:
        raise ArgumentTypeError("--hours deve ser inteiro") from None
    if not 1 <= hours <= 24 * 90:
        raise ArgumentTypeError("--hours deve estar entre 1 e 2160")
    return hours


def add_arguments(subcommand: str, parser) -> None:
    """Argumentos de cada subcomando; registrado por `kairos_cli.main`."""
    if subcommand in {"list", "timeline", "investigate"}:
        parser.add_argument(
            "--tolerate-corruption",
            action="store_true",
            help="Isola linhas inválidas (com limitação explícita) em vez de recusar a leitura",
        )
    if subcommand == "status":
        parser.add_argument(
            "--reset-degradation",
            action="store_true",
            help="Zera a degradação acumulada (registra o reset no diário)",
        )
    if subcommand == "list":
        parser.add_argument("--project")
        parser.add_argument("--limit", type=int, default=50)
    elif subcommand == "timeline":
        parser.add_argument("--project", required=True)
        parser.add_argument("--since", help="Início ISO com fuso")
        parser.add_argument("--until", help="Fim ISO com fuso")
        parser.add_argument("--limit", type=int, default=500)
    elif subcommand == "investigate":
        parser.add_argument("--project")
        parser.add_argument("--hours", type=_hours, default=24, help="Janela (1–2160 h)")
    elif subcommand == "retention":
        parser.add_argument(
            "--apply", action="store_true", help="Avisa e descarta conforme a política"
        )
    elif subcommand == "hold":
        parser.add_argument("--id", required=True)
        parser.add_argument("--start", required=True, help="Primeiro dia UTC (AAAA-MM-DD)")
        parser.add_argument("--end", required=True, help="Último dia UTC (AAAA-MM-DD)")
    elif subcommand == "release":
        parser.add_argument("--id", required=True)
