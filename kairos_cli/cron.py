"""Operational schedule commands sharing Web's store and executor."""

from __future__ import annotations

import asyncio

from kairos_cron.jobs import JobStore
from kairos_cron.scheduler import Scheduler


def command(  # noqa: PLR0912, PLR0915 - subcomandos de cron são cascata de dispatch; mantidos num handler
    args, home
):
    from kairos_cli.handlers import _emit

    store = JobStore(home)
    sub = getattr(args, "cron_command", None) or ("tick" if args.command == "tick" else "status")
    if sub == "create":
        if args.at:
            schedule = {"kind": "once", "run_at": args.at}
        elif args.every:
            schedule = {"kind": "interval", "minutes": args.every}
        else:
            schedule = {"kind": "cron", "expr": args.expr}
        if getattr(args, "window_minutes", None) is not None and not getattr(
            args, "monitor_calendar", False
        ):
            raise ValueError("--window-minutes só faz sentido com --monitor-calendar")
        if getattr(args, "monitor_calendar", False):
            monitor = {
                "type": "calendar",
                "janela_min": getattr(args, "window_minutes", None),
            }
        elif getattr(args, "monitor", None):
            monitor = {"type": "script", "script": args.monitor}
        else:
            monitor = None
        delivery = {"target": args.deliver} if getattr(args, "deliver", None) else None
        result = store.create(
            name=args.name,
            prompt=args.prompt,
            schedule=schedule,
            times=args.times,
            monitor=monitor,
            delivery=delivery,
        )
    elif sub == "list":
        result = {"jobs": store.list()}
    elif sub in ("pause", "resume"):
        result = store.set_paused(args.job_id, sub == "pause")
    elif sub == "remove":
        store.remove(args.job_id)
        result = {"removed": True}
    elif sub == "history":
        result = {"executions": store.history(args.job_id)}
    elif sub == "monitor-set":
        result = store.set_monitor(args.job_id, args.script)
    elif sub == "monitor-calendar-set":
        result = store.set_calendar_monitor(args.job_id, getattr(args, "window_minutes", None))
    elif sub == "monitor-clear":
        result = store.clear_monitor(args.job_id)
    elif sub in ("audit-create", "audit-activate", "audit-status"):
        result = cmd_audit(sub, args, store)
    elif sub == "monitor-show":
        result = show_monitor(store, args.job_id)
    elif sub == "monitor-run":
        result = run_monitor_now(store, args.job_id, home)
    elif sub == "notepad":
        result = cmd_notepad(args, home)
    elif sub == "blueprint":
        result = cmd_blueprint(args, home, store)
    elif sub == "tick":

        async def run():
            from kairos_integration.composition import build_interaction_service

            async with build_interaction_service(home) as service:
                return await Scheduler(home, service).tick()

        result = asyncio.run(run())
    else:
        from kairos_cron.schedule import croniter_available

        jobs = store.list()
        result = {
            "jobs": len(jobs),
            "enabled": sum(j["enabled"] and not j["paused"] for j in jobs),
            "monitored": sum("monitor" in j for j in jobs),
            "croniter": croniter_available(),
            "ticker": "observado pela API Web; CLI executa um tick por chamada",
        }
    _emit(result, as_json=args.json)
    return 1 if sub == "tick" and (result["failed"] or result["busy"]) else 0


def cmd_notepad(args, home) -> dict:
    """Memória KV durável de um job (não exige que o job ainda exista — o
    bloco é chaveado por id, como no legado)."""
    from kairos_cron.notepad import NotepadStore

    store = NotepadStore(home)
    action = getattr(args, "notepad_action", "list") or "list"
    job_id, key, value = args.job_id, getattr(args, "key", None), getattr(args, "value", None)
    if action == "set":
        if not key or value is None:
            raise ValueError("set exige chave e valor")
        return store.set(job_id, key, value)
    if action == "get":
        if not key:
            raise ValueError("get exige chave")
        return {"job_id": job_id, "key": key, "value": store.get(job_id, key)}
    if action == "delete":
        if not key:
            raise ValueError("delete exige chave")
        return {"job_id": job_id, "key": key, "deleted": store.delete(job_id, key)}
    return {"job_id": job_id, "notes": store.list(job_id)}


def cmd_blueprint(args, home, store) -> dict:
    """`kairos cron blueprint list|show|create` — catálogo tipado sem segundo
    motor de jobs: o create preenche o blueprint e reusa o mesmo `JobStore`."""
    from kairos_cron.blueprints import (
        CATALOG,
        blueprint_catalog_entry,
        fill_blueprint,
        get_blueprint,
        parse_blueprint_slash,
    )

    action = getattr(args, "blueprint_command", "list") or "list"
    if action == "list":
        entries = [blueprint_catalog_entry(bp) for bp in CATALOG]
        category = getattr(args, "category", None)
        if category:
            entries = [e for e in entries if e["category"] == category]
        return {"blueprints": entries}

    if action == "show":
        bp = get_blueprint(args.key)
        if bp is None:
            raise KeyError("blueprint não encontrado")
        return blueprint_catalog_entry(bp)

    # create
    key = args.key.strip()
    values = {}

    def apply_pairs(pairs):
        for raw in pairs:
            name, _, value = raw.partition("=")
            if not name:
                raise ValueError(f"par de slot inválido: {raw!r} (esperado slot=valor)")
            values[name] = value

    if key.startswith("/blueprint"):
        key, slash_values = parse_blueprint_slash(key)
        values.update(slash_values)
    apply_pairs(args.sets or ())
    bp = get_blueprint(key)
    if bp is None:
        raise KeyError("blueprint não encontrado")
    return store.create(**fill_blueprint(bp, values))


def _audit_authority():
    from kairos_tools.authorization import configured_project_authority

    authority = configured_project_authority()
    if authority is None:
        raise ValueError(
            "autoridade de projetos não configurada (KAIROS_PROJECT_AUTHORITY_HOME absoluto)"
        )
    return authority


GRANT_ENV = "KAIROS_AUDIT_GRANT"


def read_grant(args) -> str:
    """Grant de leitura por stdin, arquivo ``0600`` ou ambiente — nunca por argv.

    Exatamente uma fonte; sem nenhuma e com terminal, pergunta sem eco.
    """
    import os
    import re
    import stat
    import sys

    if getattr(args, "grant", None) is not None:
        raise ValueError(
            "grant recusado na linha de comando (fica visível em `ps`): "
            f"use --grant-stdin, --grant-file ou {GRANT_ENV}"
        )
    from_stdin = bool(getattr(args, "grant_stdin", False))
    path = getattr(args, "grant_file", None)
    env = os.environ.get(GRANT_ENV)
    if sum((from_stdin, path is not None, bool(env))) > 1:
        raise ValueError(f"informe o grant por uma fonte só (stdin, arquivo ou {GRANT_ENV})")
    if from_stdin:
        value = sys.stdin.read(256)
    elif path is not None:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ValueError("arquivo do grant ilegível ou link simbólico") from exc
        try:
            observed = os.fstat(descriptor)
            if (
                not stat.S_ISREG(observed.st_mode)
                or observed.st_uid != os.geteuid()
                or stat.S_IMODE(observed.st_mode) & 0o077
            ):
                raise ValueError(
                    "arquivo do grant deve ser regular, do próprio usuário e com modo 0600"
                )
            value = os.read(descriptor, 256).decode("ascii", "replace")
        finally:
            os.close(descriptor)
    elif env:
        value = env
    elif sys.stdin.isatty():
        import getpass

        value = getpass.getpass("Grant de leitura: ")
    else:
        raise ValueError(f"informe o grant por --grant-stdin, --grant-file ou {GRANT_ENV}")
    value = value.strip()
    if not re.fullmatch(r"gr_[a-f0-9]{64}", value):
        raise ValueError("grant de leitura em formato inválido")
    return value


def cmd_audit(sub: str, args, store) -> dict:
    """Monitor de auditoria (E1.7): criação desativada, ativação autorizada, estado."""
    from kairos_cron.security_monitor import (
        DEFAULT_PROMPT,
        activate_security_audit_job,
        create_security_audit_job,
        security_status,
    )

    if sub == "audit-status":
        return security_status(store.get(args.job_id))
    authority = _audit_authority()
    if sub == "audit-activate":
        return activate_security_audit_job(store, authority, args.job_id, grant=read_grant(args))
    from kairos_tools.authorization import WEB_PROJECT_OPERATOR

    if args.every:
        schedule = {"kind": "interval", "minutes": args.every}
    elif args.expr:
        schedule = {"kind": "cron", "expr": args.expr}
    else:
        schedule = None
    return create_security_audit_job(
        store,
        authority,
        principal=args.principal or WEB_PROJECT_OPERATOR,
        project=args.project,
        revision=args.revision,
        grant=read_grant(args),
        name=args.name,
        prompt=args.prompt or DEFAULT_PROMPT,
        schedule=schedule,
        proposal=args.proposal,
        delivery={"target": args.deliver},
    )


def show_monitor(store, job_id: str) -> dict:
    job = store.get(job_id)
    if "monitor" not in job:
        raise KeyError("agendamento não monitorado")
    monitor = dict(job["monitor"])
    state = job.get("monitor_state") or {}
    monitor.update(
        {
            "ultima_verificacao": state.get("last_checked_at"),
            "ultima_mudanca": state.get("last_changed_at"),
            "agenda_proxima": job.get("next_run_at"),
        }
    )
    return monitor


def run_monitor_now(store, job_id: str, home):
    """Executa a fonte de um monitor uma vez, sem tocar em agenda nem estado.

    Usa `JobStore` apenas para ler a configuração; a execução é isolada (ver
    `kairos_cron.source`). Para o monitor de calendário, a leitura final (decisão
    de janela) é o teste da fonte, sem persistir nada. Resultado conta como
    teste da fonte, não como tick.
    """
    from datetime import UTC, datetime

    job = store.get(job_id)
    if "monitor" not in job:
        raise KeyError("agendamento não monitorado")
    if job["monitor"].get("type") == "security_audit":
        raise ValueError(
            "monitor de auditoria não tem execução avulsa: a coleta só roda no tick devido"
        )

    if job["monitor"].get("type") == "calendar":
        from kairos_cron.calendar_monitor import check_calendar_monitor

        decision = check_calendar_monitor(
            home, job["monitor"], job.get("monitor_state"), datetime.now(UTC)
        )
        return {
            "ok": decision.outcome.value != "source_error",
            "erro": ""
            if decision.outcome.value != "source_error"
            else "fonte de calendário indisponível",
            "detalhe": "",
            "bytes_saida": 0,
            "decisao": decision.outcome.value,
            "eventos_na_janela": len(decision.window_events),
        }

    import asyncio

    from kairos_cron.monitor import decide_for_source, monitor_state_from_job
    from kairos_cron.source import run_script

    def source_result():
        return run_script(job["monitor"]["script"], home=home)

    result = asyncio.run(asyncio.to_thread(source_result))
    decision = decide_for_source(monitor_state_from_job(job), result)
    return {
        "ok": result.ok,
        "erro": result.error,
        "detalhe": result.detail,
        "bytes_saida": len(result.output or ""),
        "decisao": decision.outcome.value,
    }
