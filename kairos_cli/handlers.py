"""Handlers dos comandos implementados.

Cada um usa as units já reconstruídas. Um comando **declarado sem
implementação** não chega aqui: `main` o intercepta e sai com código próprio,
em vez de sair com 0 em silêncio.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

__all__ = ["HANDLERS", "ExitCode"]


class ExitCode:
    OK = 0
    ERROR = 1
    USAGE = 2
    AUDIT_INCONCLUSIVE = 3
    #: Comando existe na superfície mas ainda não faz nada. Código próprio,
    #: para script conseguir distinguir "falhou" de "não existe ainda".
    NOT_IMPLEMENTED = 69


def _home() -> Path:
    from kairos_cli.startup_fast import resolve_kairos_home

    return Path(resolve_kairos_home())


def _emit(data: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    elif isinstance(data, list):
        for linha in data:
            print(linha)
    elif isinstance(data, dict):
        largura = max((len(k) for k in data), default=0)
        for k, v in data.items():
            print(f"{k:<{largura}}  {v}")
    else:
        print(data)


# ---------------------------------------------------------------------------


def cmd_version(args) -> int:
    from kairos_cli.startup_fast import fast_version_line

    print(fast_version_line())
    return ExitCode.OK


def cmd_status(args) -> int:
    from kairos_container import in_container, read_container_mode
    from kairos_i18n import get_language

    modo = read_container_mode() if in_container() else None
    _emit(
        {
            "home": str(_home()),
            "idioma": get_language(),
            "container": "sim" if modo else "não",
            "supervisionado": ("não" if modo and modo.degraded else "sim") if modo else "—",
        },
        as_json=args.json,
    )
    return ExitCode.OK


def cmd_doctor(args) -> int:
    """Diagnóstico. **Sai com erro quando encontra problema** — um doctor que
    sempre sai 0 não serve para script nem para CI."""
    from kairos_state import connect, read_schema_version
    from kairos_state.contention import get_write_contention_stats
    from kairos_state.migrations import migrate
    from kairos_state.writes import write_with_retry

    achados: list[str] = []
    db_path = _home() / "state.db"

    try:
        conn = connect(db_path)
        try:
            versao = read_schema_version(conn)
            if versao is None:
                write_with_retry(lambda: migrate(conn), detail="doctor: inicializar schema")
                versao = read_schema_version(conn)
            modo = conn.execute("PRAGMA journal_mode").fetchone()[0]
            fks = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            integridade = conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        # DELIBERADO: o doctor existe para relatar o que está quebrado. Uma
        # exceção aqui É o achado — propagá-la daria traceback em vez de
        # diagnóstico.
        _emit({"state.db": f"ERRO: {exc}"}, as_json=args.json)
        return ExitCode.ERROR

    if fks != 1:
        achados.append("PRAGMA foreign_keys desligado: as FKs são decorativas")
    if integridade != "ok":
        achados.append(f"integrity_check: {integridade}")
    if modo.lower() != "wal":
        achados.append(f"journal_mode={modo} (WAL indisponível neste sistema de arquivos)")

    contencao = get_write_contention_stats()
    desistencias = contencao["by_budget"]["transcript"]["gaveup_total"]
    if desistencias:
        achados.append(
            f"{desistencias} escrita(s) de transcript desistiram por banco ocupado — "
            "turno destruído"
        )

    relatorio = {
        "state.db": str(db_path),
        "schema_version": versao,
        "journal_mode": modo,
        "foreign_keys": "on" if fks == 1 else "OFF",
        "integrity_check": integridade,
        "contenção (esperas)": contencao["waits_total"],
        "achados": achados or ["nenhum"],
    }
    _emit(relatorio, as_json=args.json)
    return ExitCode.ERROR if achados else ExitCode.OK


def cmd_config(args) -> int:
    from kairos_cli.config import ConfigResolver

    sub = args.config_command
    caminho = _home() / "config.yaml"

    if sub == "path":
        print(caminho)
        return ExitCode.OK
    if sub == "env-path":
        print(_home() / ".env")
        return ExitCode.OK
    if sub == "show":
        import yaml

        try:
            cfg = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
        except OSError:
            cfg = {}
        resolver = ConfigResolver(env=dict(os.environ), profile_config=cfg)
        if args.key:
            valor, camada = resolver.resolve(args.key)
            # A camada vai junto: "por que este valor?" tem resposta sem o
            # usuário adivinhar em qual dos cinco lugares olhar.
            _emit({args.key: valor, "camada": camada.name if camada else "—"}, as_json=args.json)
        else:
            _emit(cfg, as_json=args.json)
        return ExitCode.OK
    if sub == "check":
        import yaml

        try:
            yaml.safe_load(caminho.read_text(encoding="utf-8"))
        except OSError:
            print(f"config.yaml ausente em {caminho} (os defaults valem)")
            return ExitCode.OK
        except yaml.YAMLError as exc:
            print(f"config.yaml inválido: {exc}")
            return ExitCode.ERROR
        print("config.yaml válido")
        return ExitCode.OK
    if sub == "set":
        return _config_set(args, caminho)
    if sub == "edit":
        return _config_edit(caminho)

    return ExitCode.NOT_IMPLEMENTED


def _config_set(args, caminho: Path) -> int:
    from kairos_cli.config import load_config, parse_cli_value, save_config, set_config_value

    if not args.key or not args.value:
        print("kairos: config set exige KEY e VALUE", file=sys.stderr)
        return ExitCode.USAGE
    valor = parse_cli_value(args.value)
    cfg = load_config()
    set_config_value(cfg, args.key, valor)
    save_config(cfg)
    _emit(
        {
            args.key: valor,
            "config.yaml": str(caminho),
        },
        as_json=args.json,
    )
    return ExitCode.OK


def _config_edit(caminho: Path) -> int:
    from kairos_cli.config import open_in_editor

    try:
        open_in_editor(caminho, spawn=None)
    except OSError as exc:
        print(f"kairos: {exc}", file=sys.stderr)
        return ExitCode.ERROR
    print(f"config.yaml em {caminho}")
    return ExitCode.OK


def cmd_context(args) -> int:
    import json as _json

    from kairos_cli.context import build_context, render_context

    contexto = build_context()
    if args.json:
        print(_json.dumps(contexto, ensure_ascii=False, indent=2, default=str))
    else:
        for linha in render_context(contexto):
            print(linha)
    return ExitCode.OK


def cmd_tools(args) -> int:
    from kairos_tools import registry
    from kairos_tools.policy import DELEGATE_BLOCK_REASONS, SANDBOX_ALLOWED_TOOLS

    nomes = registry.get_all_tool_names()
    if args.json:
        _emit(
            {
                "registradas": nomes,
                "sandbox_allowlist": sorted(SANDBOX_ALLOWED_TOOLS),
                "delegate_blocklist": DELEGATE_BLOCK_REASONS,
            },
            as_json=True,
        )
        return ExitCode.OK

    print(f"registradas: {len(nomes)}")
    for n in nomes:
        print(f"  {n}")
    print(f"\nallowlist de sandbox ({len(SANDBOX_ALLOWED_TOOLS)}):")
    for n in sorted(SANDBOX_ALLOWED_TOOLS):
        print(f"  {n}")
    print(f"\nbloqueadas na delegação ({len(DELEGATE_BLOCK_REASONS)}):")
    for n, motivo in sorted(DELEGATE_BLOCK_REASONS.items()):
        print(f"  {n}: {motivo}")
    return ExitCode.OK


def cmd_approvals(args) -> int:
    from kairos_tools.approval import ApprovalContext, resolve

    if args.approvals_command != "test":
        return ExitCode.NOT_IMPLEMENTED

    d = resolve(
        ApprovalContext(
            command=args.cmdline,
            yolo=args.yolo,
            user_deny=tuple(args.deny or ()),
            allowlist=tuple(args.allow or ()),
            isolated_backend=args.isolated_backend,
        )
    )
    _emit(
        {
            "veredito": d.verdict.value,
            "camada": f"{int(d.layer)} — {d.layer.name}",
            "contornável por --yolo": "sim" if d.bypassable else "NÃO",
            "casou": d.matched or "—",
            "motivo": d.reason,
        },
        as_json=args.json,
    )
    # Códigos amigáveis a script, como no legado.
    return {"allow": 0, "ask": 2, "deny": 3}[d.verdict.value]


def cmd_skills(args) -> int:
    sub = args.skills_command
    if sub == "identify":
        from kairos_cli.skill_identification import run_skill_identification

        return run_skill_identification(_home(), args)
    if sub in ("adopt", "unadopt"):
        from kairos_cli.skill_adoptions import run_skill_adoption

        return run_skill_adoption(_home(), args)
    if sub in ("add", "history", "rollback", "remove"):
        from kairos_cli.skill_mutations import run_skill_mutation

        return run_skill_mutation(_home(), args)
    user_dir = _home() / "skills"

    if sub == "list":
        if not user_dir.is_dir():
            print("nenhuma skill instalada")
            return ExitCode.OK
        nomes = sorted(p.name for p in user_dir.iterdir() if (p / "SKILL.md").is_file())
        _emit(nomes or ["nenhuma skill instalada"], as_json=args.json)
        return ExitCode.OK

    if sub == "sync":
        from kairos_cli.skill_mutations import publication_exit_code, publication_result_metadata
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_skills.org_policy import observe_org_policy, org_policy_context
        from kairos_skills.publication_sources import observe_bundled_source
        from kairos_skills.sync import SyncResult, sync_bundled_skills

        try:
            with (
                observe_org_policy(org_policy_context(os.environ), user_dir.parent) as policy,
                observe_bundled_source(user_dir.parent, policy=policy) as context,
            ):
                r = sync_bundled_skills(context.root, user_dir, policy=policy, context=context)
        except SkillMutationError as error:
            r = SyncResult(
                failed=True,
                error_kinds=[error.kind],
                errors=[
                    {
                        "name": None,
                        "kind": error.kind,
                        "operation_id": error.operation_id,
                    }
                ],
            )
            if not args.json:
                print("kairos: " + str(error), file=sys.stderr)
        except (OSError, ValueError):
            print(
                "kairos: sincronização não pôde ser concluída; versões preservadas.",
                file=sys.stderr,
            )
            return 1
        _emit(
            {
                "copiadas": r.copied,
                "atualizadas": r.updated,
                "preservadas (editadas pelo usuário)": r.user_modified,
                "respeitadas (apagadas pelo usuário)": r.user_deleted,
                "blocked": r.blocked,
                "failed": r.failed,
                "publicacoes": [publication_result_metadata(p) for p in r.publications],
                "pendentes": r.pending,
                "erros": r.errors,
            },
            as_json=args.json,
        )
        return publication_exit_code(r)

    return ExitCode.NOT_IMPLEMENTED


def cmd_mcp(args) -> int:
    if args.mcp_command == "serve":
        # Import tardio: o servidor carrega o gateway (adapters de plataforma);
        # `mcp list` não deve pagar esse custo.
        from kairos_mcp.serve import serve_stdio

        return serve_stdio(_home())
    if args.mcp_command in {"list", "test", "remove"}:
        from kairos_mcp.admin import McpAdminError, list_servers, remove_server, test_server

        home = _home()
        try:
            if args.mcp_command == "list":
                result = list_servers(home)
            elif args.mcp_command == "test":
                tools = test_server(home, args.name)
                result = {"nome": args.name, "ferramentas": [tool["name"] for tool in tools]}
            else:
                cache_removed = remove_server(home, args.name)
                result = {"nome": args.name, "removido": True, "cache_removido": cache_removed}
        except McpAdminError as exc:
            print(f"kairos: mcp: {exc}", file=sys.stderr)
            return ExitCode.ERROR
        _emit(result, as_json=args.json)
        return ExitCode.OK
    return ExitCode.NOT_IMPLEMENTED


def cmd_plugins(args) -> int:
    if args.plugins_command == "remove":
        from kairos_cli.plugin_mutations import run_plugin_removal

        return run_plugin_removal(_home(), args)
    if args.plugins_command == "list":
        from kairos_cli.config import load_config
        from kairos_plugins import EMITTED_HOOKS, VALID_HOOKS, disabled_from_config, load_plugins

        home = _home()
        try:
            disabled = disabled_from_config(load_config())
        except ValueError as exc:
            print(f"kairos: config.yaml inválido: {exc}", file=sys.stderr)
            return ExitCode.USAGE

        plugins = load_plugins(home, disabled=disabled)
        if args.json:
            _emit(
                {
                    "home": str(home),
                    "plugins": [_linha_de_plugin(p) for p in plugins.plugins],
                    "hooks no registro": len(plugins.registry.hooks_with_callbacks()),
                    "hooks com emissor": sorted(EMITTED_HOOKS),
                    "hooks declarados no total": len(VALID_HOOKS),
                },
                as_json=True,
            )
            return ExitCode.OK

        print(f"home  {home}")
        if not plugins.plugins:
            print("nenhum plugin em plugins/")
        for p in plugins.plugins:
            print(f"\n{p.name}  {p.version or '-'}  [{p.kind.value}]  {p.state.value}")
            print(f"  declarados   {', '.join(p.declared_hooks) or '-'}")
            print(f"  registrados  {', '.join(p.registered_hooks) or '-'}")
            if p.missing_env:
                print(f"  env faltando {', '.join(p.missing_env)}")
            if p.error:
                print(f"  erro         {p.error}")
        hooked = plugins.registry.hooks_with_callbacks()
        print(f"\nhooks com callback  {len(hooked)} de {len(VALID_HOOKS)} declarados")
        print(f"hooks com emissor    {', '.join(sorted(EMITTED_HOOKS))}")
        return ExitCode.OK
    return ExitCode.NOT_IMPLEMENTED


def _linha_de_plugin(plugin) -> dict:
    """Um plugin no formato do `--json`: mesmo dado, sem `repr` de enum."""
    return {
        "nome": plugin.name,
        "versão": plugin.version,
        "kind": plugin.kind.value,
        "estado": plugin.state.value,
        "hooks declarados": list(plugin.declared_hooks),
        "hooks registrados": list(plugin.registered_hooks),
        "env faltando": list(plugin.missing_env),
        **({"erro": plugin.error} if plugin.error else {}),
    }


def cmd_profile(args) -> int:
    from kairos_cli.startup_fast import profile_name

    if args.profile_command == "show":
        _emit({"perfil": profile_name() or "default", "home": str(_home())}, as_json=args.json)
        return ExitCode.OK
    if args.profile_command == "list":
        raiz = _home().parent / "profiles"
        nomes = sorted(p.name for p in raiz.iterdir() if p.is_dir()) if raiz.is_dir() else []
        _emit(["default", *nomes], as_json=args.json)
        return ExitCode.OK
    return ExitCode.NOT_IMPLEMENTED


def cmd_auth(args) -> int:  # noqa: PLR0912 - subcomandos independentes mantidos num handler
    import getpass

    from kairos_cli.auth import AuthStore
    from kairos_security.credentials import (
        LegacyCredentialMigration,
        VaultState,
        build_credential_service,
    )

    home = _home()
    caminho = home / "auth.json"
    vault = build_credential_service(home)
    if args.auth_command == "vault-status":
        _emit({"backend": vault.backend_name, "estado": vault.state}, as_json=args.json)
        return ExitCode.OK
    if args.auth_command == "vault-init":
        if vault.state == VaultState.KEYRING:
            _emit({"backend": "keyring", "estado": vault.state}, as_json=args.json)
            return ExitCode.OK
        if vault.state != VaultState.NOT_CONFIGURED:
            _emit({"erro": "cofre já configurado"}, as_json=args.json)
            return ExitCode.ERROR
        password = getpass.getpass("Senha-mestra: ")
        confirmation = getpass.getpass("Confirme a senha-mestra: ")
        if password != confirmation:
            _emit({"erro": "confirmação não confere"}, as_json=args.json)
            return ExitCode.ERROR
        vault.initialize(password)
        vault.lock()
        _emit({"estado": vault.state}, as_json=args.json)
        return ExitCode.OK
    if args.auth_command == "vault-unlock":
        if vault.state == VaultState.KEYRING:
            _emit({"backend": "keyring", "estado": vault.state}, as_json=args.json)
            return ExitCode.OK
        vault.unlock(getpass.getpass("Senha-mestra: "))
        _emit(
            {"estado": vault.state, "escopo": "senha verificada somente nesta execução"},
            as_json=args.json,
        )
        return ExitCode.OK
    if args.auth_command == "migrate":
        migration = LegacyCredentialMigration(caminho, vault)
        report = migration.scan()
        if not args.confirm_remove_plaintext:
            _emit(
                {
                    "credenciais encontradas": report.credentials_found,
                    "ação": "confirmação necessária: use --confirm-remove-plaintext",
                },
                as_json=args.json,
            )
            return ExitCode.OK
        if vault.state == VaultState.NOT_CONFIGURED:
            _emit({"erro": "inicialize o cofre antes da migração"}, as_json=args.json)
            return ExitCode.ERROR
        if vault.state == VaultState.LOCKED:
            vault.unlock(getpass.getpass("Senha-mestra: "))
        imported = migration.import_and_verify()
        finalized = migration.finalize(confirm=True)
        _emit(
            {
                "verificadas": imported.credentials_verified,
                "finalizadas": finalized.credentials_finalized,
            },
            as_json=args.json,
        )
        return ExitCode.OK
    if args.auth_command != "list":
        return ExitCode.NOT_IMPLEMENTED

    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        dados = {}
    store = AuthStore(profile=dados.get("credential_pool", {}))
    # Nunca imprime o segredo: `auth list` é o comando que mais aparece em
    # captura de tela e em log de suporte.
    _emit(
        {p: f"{len(c)} credencial(is)" for p, c in store.profile.items()}
        or {"—": "nenhuma credencial"},
        as_json=args.json,
    )
    return ExitCode.OK


def cmd_cron(args) -> int:
    from kairos_cli.cron import command

    return command(args, _home())


def cmd_monitoring(args) -> int:
    from kairos_cli.monitoring import command

    return command(args, _home())


def cmd_tick(args) -> int:
    from kairos_cli.cron import command

    return command(args, _home())


def cmd_sync(args) -> int:
    if args.sync_command == "now":
        from argparse import Namespace

        return cmd_skills(Namespace(skills_command="sync", json=args.json))
    if args.sync_command == "status":
        manifesto = _home() / "skills" / ".bundled_manifest"
        from kairos_skills.sync import read_manifest

        m = read_manifest(manifesto)
        _emit({"manifesto": str(manifesto), "skills rastreadas": len(m)}, as_json=args.json)
        return ExitCode.OK
    return ExitCode.NOT_IMPLEMENTED


def _gateway_send(args, as_json: bool) -> int:
    """`kairos gateway send TARGET TEXTO` — standalone sender (o `hermes send`
    do legado): a mesma cadeia durável do painel, recusa honesta (69) quando a
    plataforma não está entregável em vez de fingir envio."""
    from kairos_gateway.direct_send import DeliveryTargetError, send_now

    alvo = getattr(args, "target", "").strip()
    bruto = getattr(args, "texto", "")
    texto = " ".join(bruto).strip() if isinstance(bruto, (list, tuple)) else str(bruto).strip()
    if not alvo or not texto:
        _emit({"erro": "gateway send exige TARGET (plataforma:destino) e TEXTO"}, as_json=as_json)
        return ExitCode.USAGE
    try:
        resultado = send_now(_home(), alvo, texto)
    except DeliveryTargetError as exc:
        _emit({"erro": str(exc)}, as_json=as_json)
        print(f"kairos gateway send: {exc}", file=sys.stderr)
        return ExitCode.NOT_IMPLEMENTED
    except (ValueError, OSError) as exc:
        _emit({"erro": f"envio inválido: {exc}"}, as_json=as_json)
        return ExitCode.USAGE
    _emit(resultado, as_json=as_json)
    return ExitCode.OK if resultado["delivered"] else ExitCode.ERROR


def cmd_gateway(args) -> int:
    """O serviço longo. É ele que define a vida do container."""
    import logging

    from kairos_gateway.service import GatewayService

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    as_json = getattr(args, "json", False)
    sub = getattr(args, "gateway_command", None)

    if sub == "send":
        return _gateway_send(args, as_json)

    if sub == "stop":
        # Não há canal HTTP de controle (design.md): a drenagem é um arquivo.
        from kairos_gateway.service import write_drain_request

        marker = write_drain_request(_home(), getattr(args, "reason", "manual"))
        _emit({"drenagem solicitada": str(marker)}, as_json=as_json)
        return ExitCode.OK

    svc = GatewayService(_home(), poll_interval=getattr(args, "interval", 5.0) or 5.0)

    from kairos_gateway.adapters import build_platform_adapters

    for adapter in build_platform_adapters(_home()).values():
        svc.register_adapter(adapter)

    if sub == "status":
        svc.boot()
        _emit(svc.status(), as_json=as_json)
        return ExitCode.OK

    if sub == "list":
        _emit({"adapters": svc.status()["adapters"] or ["nenhum registrado"]}, as_json=as_json)
        return ExitCode.OK

    if sub == "setup":
        return ExitCode.NOT_IMPLEMENTED

    if getattr(args, "once", False):
        svc.boot()
        entregues = svc.tick()
        svc.shutdown()
        _emit({"entregues": entregues, **svc.status()}, as_json=as_json)
        return ExitCode.OK

    return svc.run()


def cmd_token(args) -> int:
    """O token de acesso do painel — sem nunca imprimi-lo por acidente.

    Três decisões deliberadas aqui:

    - `show` exige `--reveal`. Sem a flag ele imprime só um prefixo. Comandos
      são executados dentro de sessões gravadas, colados em tíquetes e ficam no
      histórico do shell; revelar por padrão é como um segredo vaza sem que
      ninguém tenha decidido revelá-lo.
    - `new` escreve o arquivo e imprime a linha de `export` — nunca o valor
      solto —, para que o caminho natural de uso seja o que não deixa rastro.
    - O arquivo nasce `0600`. Um token legível por todo o sistema não protege
      de nada.
    """
    import os
    import secrets
    import stat

    home = _home()
    arquivo = home / "web-token"
    as_json = getattr(args, "json", False)
    sub = getattr(args, "token_command", None) or "show"

    if sub == "path":
        _emit({"arquivo": str(arquivo), "existe": arquivo.exists()}, as_json=as_json)
        return ExitCode.OK

    if sub == "new":
        home.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(32)
        # Cria com 0600 desde o primeiro byte: escrever e só depois ajustar a
        # permissão deixa uma janela em que o arquivo está legível por todos.
        fd = os.open(arquivo, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        if as_json:
            _emit({"arquivo": str(arquivo), "criado": True}, as_json=True)
        else:
            print(f"token gravado em {arquivo} (0600)")
            print("\npara usar nesta sessão, sem deixá-lo no histórico:")
            print(f'  export KAIROS_WEB_TOKEN="$(cat {arquivo})"')
        return ExitCode.OK

    # show
    do_ambiente = os.environ.get("KAIROS_WEB_TOKEN")
    if do_ambiente:
        token, origem = do_ambiente, "KAIROS_WEB_TOKEN"
    elif arquivo.exists():
        token, origem = arquivo.read_text(encoding="utf-8").strip(), str(arquivo)
    else:
        _emit(
            {
                "erro": "nenhum token configurado",
                "como resolver": "kairos token new",
                "nota": "sem token fixo o servidor gera um por processo, e ele muda a cada restart",
            },
            as_json=as_json,
        )
        return ExitCode.NOT_FOUND if hasattr(ExitCode, "NOT_FOUND") else ExitCode.OK

    if getattr(args, "reveal", False):
        _emit({"origem": origem, "token": token}, as_json=as_json)
    else:
        _emit(
            {
                "origem": origem,
                "token": f"{token[:4]}…{token[-2:]} ({len(token)} caracteres)",
                "para ver inteiro": "kairos token show --reveal",
            },
            as_json=as_json,
        )
    return ExitCode.OK


def cmd_web(args) -> int:
    import webbrowser

    import uvicorn

    host = getattr(args, "host", "127.0.0.1") or "127.0.0.1"
    port = getattr(args, "port", 9119) or 9119
    no_browser = getattr(args, "no_browser", False)

    try:
        from kairos_web.dashboard_transport import DashboardTransport
        from kairos_web.server import app

        dashboard = DashboardTransport(
            app,
            protected_proxy=os.environ.get("KAIROS_WEB_PROTECTED_PROXY_IP", ""),
            legacy_proxies=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        )
    except Exception as exc:  # noqa: BLE001 - diagnóstico na fronteira do comando
        print(f"Erro ao configurar servidor web: {exc}", file=sys.stderr)
        return ExitCode.ERROR

    print(f"🚀 Servidor Web do Kairos ouvindo em http://{host}:{port}")
    print(f"   • Local: http://127.0.0.1:{port}")
    print(f"   • Localhost: http://localhost:{port}")
    if not no_browser:
        try:
            webbrowser.open(f"http://127.0.0.1:{port}")
        except Exception:  # noqa: BLE001, S110
            pass

    try:
        uvicorn.run(dashboard, host=host, port=port, log_level="info", proxy_headers=False)
        return ExitCode.OK
    except KeyboardInterrupt:
        print("\nServidor web encerrado.")
        return ExitCode.OK
    except Exception as exc:  # noqa: BLE001
        print(f"Erro ao iniciar servidor web: {exc}")
        return ExitCode.ERROR


def cmd_run(args) -> int:
    import asyncio

    from kairos_cli.chat import ChatUsageError, run_chat

    prompt_words = getattr(args, "prompt", []) or []
    prompt = " ".join(prompt_words).strip()
    session_id = getattr(args, "session", None)
    if args.command == "run" and session_id is None:
        session_id = "cli-default"
    try:
        return asyncio.run(
            run_chat(
                home=_home(),
                session_id=session_id,
                prompt=prompt,
                provider=getattr(args, "provider", None),
                model=getattr(args, "model", None),
                as_json=getattr(args, "json", False),
                quiet=getattr(args, "quiet", False),
                idempotency_key=getattr(args, "idempotency_key", None),
                web_search=getattr(args, "web_search", False),
                tools=getattr(args, "tools", False),
                workspace=getattr(args, "workspace", None),
                allow_tools=getattr(args, "allow_tool", ()),
                skill_names=getattr(args, "skill", ()),
                skills_catalog=getattr(args, "skills_catalog", False),
                experiences=getattr(args, "experiences", True),
            )
        )
    except ChatUsageError as exc:
        print(f"kairos: {exc}", file=sys.stderr)
        return ExitCode.USAGE


def cmd_runtime(args) -> int:
    import asyncio

    from kairos_cli.runtime import run_runtime

    return asyncio.run(run_runtime(home=_home(), args=args))


def cmd_security(args) -> int:
    from kairos_security import Severity, format_cli_summary, format_json_report, run_full_audit
    from kairos_security.policy import PolicyOutcome, assess_audit

    as_json = getattr(args, "json", False)
    target = getattr(args, "target", None)
    target_path = Path(target) if target else _home()

    source = getattr(args, "source", None)
    scan_source = not getattr(args, "no_source", False)
    report = run_full_audit(
        target_path,
        source_root=Path(source) if source else None,
        scan_source=scan_source,
    )

    threshold = Severity(getattr(args, "fail_on", "high") or "high")
    result = assess_audit(report, threshold=threshold)
    formatter = format_json_report if as_json else format_cli_summary
    print(formatter(report, threshold=threshold))
    if result.policy_outcome is PolicyOutcome.FAIL:
        return ExitCode.ERROR
    if result.policy_outcome is PolicyOutcome.UNKNOWN:
        return ExitCode.AUDIT_INCONCLUSIVE
    return ExitCode.OK


def cmd_model(args) -> int:
    import asyncio

    from kairos_cli.model import run_model_command

    return asyncio.run(run_model_command(_home(), args))


def cmd_security_events(args) -> int:
    from kairos_cli.security_events import run_security_events

    return run_security_events(_home(), args)


def cmd_logs(args) -> int:
    from kairos_cli.logs import run_logs

    return run_logs(_home(), args)


def cmd_insights(args) -> int:
    from kairos_cli.insights import run_insights

    return run_insights(_home(), args)


def cmd_debug(args) -> int:
    import asyncio

    from kairos_cli.debug import run_debug

    return asyncio.run(run_debug(_home(), args))


def cmd_dump(args) -> int:
    import asyncio

    from kairos_cli.dump import run_dump

    return asyncio.run(run_dump(_home(), args))


def cmd_setup(args) -> int:
    import asyncio

    from kairos_cli.setup import run_setup

    return asyncio.run(run_setup(_home(), args))


def cmd_backup(args) -> int:
    from kairos_cli.backup import run_backup

    return run_backup(_home(), args)


def cmd_import_agent(args) -> int:
    import asyncio

    from kairos_cli.import_agent_data import run_import_agent

    return asyncio.run(run_import_agent(_home(), args))


def cmd_import(args) -> int:
    import asyncio

    from kairos_cli.import_data import run_import

    return asyncio.run(run_import(_home(), args))


def cmd_webhook(args) -> int:
    import asyncio

    from kairos_cli.webhook import run_webhook

    return asyncio.run(run_webhook(_home(), args))


def cmd_whatsapp(args) -> int:
    import asyncio

    from kairos_cli.whatsapp import run_whatsapp

    return asyncio.run(run_whatsapp(_home(), args))


def cmd_telegram(args) -> int:
    import asyncio

    from kairos_cli.telegram import run_telegram

    return asyncio.run(run_telegram(_home(), args))


def cmd_acp(args) -> int:
    import asyncio

    from kairos_cli.acp import run_acp

    return asyncio.run(run_acp(_home(), args))


def cmd_claw(args) -> int:
    import asyncio

    from kairos_cli.claw import run_claw

    return asyncio.run(run_claw(_home(), args))


def cmd_console(args) -> int:
    import asyncio

    from kairos_cli.console import run_console

    return asyncio.run(run_console(_home(), args))


def cmd_gui(args) -> int:
    import asyncio

    from kairos_cli.gui import run_gui

    return asyncio.run(run_gui(_home(), args))


def cmd_uninstall(args) -> int:
    import asyncio

    from kairos_cli.uninstall import run_uninstall

    return asyncio.run(run_uninstall(_home(), args))


def cmd_update(args) -> int:
    import asyncio

    from kairos_cli.update import run_update

    return asyncio.run(run_update(_home(), args))


def cmd_verify(args) -> int:
    from kairos_cli.verify import run_verify

    return run_verify(args)


def cmd_pairing(args) -> int:
    import asyncio

    from kairos_cli.pairing import run_pairing

    return asyncio.run(run_pairing(_home(), args))


def cmd_slack(args) -> int:
    import asyncio

    from kairos_cli.slack import run_slack

    return asyncio.run(run_slack(_home(), args))


def cmd_pause(args) -> int:
    import asyncio

    from kairos_cli.pause import run_pause

    return asyncio.run(run_pause(_home(), args))


def cmd_peer(args) -> int:
    import asyncio

    from kairos_cli.peer import run_peer

    return asyncio.run(run_peer(_home(), args))


def cmd_prompt_size(args) -> int:
    import asyncio

    from kairos_cli.prompt_size import run_prompt_size

    return asyncio.run(run_prompt_size(_home(), args))


def cmd_skin(args) -> int:
    import asyncio

    from kairos_cli.skin import run_skin

    return asyncio.run(run_skin(_home(), args))


def cmd_hooks(args) -> int:
    import asyncio

    from kairos_cli.hooks import run_hooks

    return asyncio.run(run_hooks(_home(), args))


def cmd_login(args) -> int:
    import asyncio

    from kairos_cli.login import run_login

    return asyncio.run(run_login(_home(), args))


def cmd_logout(args) -> int:
    import asyncio

    from kairos_cli.logout import run_logout

    return asyncio.run(run_logout(_home(), args))


def cmd_memory(args) -> int:
    import asyncio

    from kairos_cli.memory import run_memory

    return asyncio.run(run_memory(_home(), args))


def cmd_email(args) -> int:
    from kairos_cli.email import run_email

    return run_email(_home(), args)


def cmd_remind(args) -> int:
    from kairos_cli.remind import run_remind

    return run_remind(_home(), args)


def cmd_user(args) -> int:
    from kairos_cli.user import run_user

    return run_user(_home(), args)


HANDLERS = {
    "user": cmd_user,
    "backup": cmd_backup,
    "debug": cmd_debug,
    "dump": cmd_dump,
    "setup": cmd_setup,
    "insights": cmd_insights,
    "logs": cmd_logs,
    "security-events": cmd_security_events,
    "model": cmd_model,
    "run": cmd_run,
    "chat": cmd_run,
    "runtime": cmd_runtime,
    "version": cmd_version,
    "status": cmd_status,
    "doctor": cmd_doctor,
    "config": cmd_config,
    "context": cmd_context,
    "tools": cmd_tools,
    "approvals": cmd_approvals,
    "skills": cmd_skills,
    "mcp": cmd_mcp,
    "plugins": cmd_plugins,
    "profile": cmd_profile,
    "auth": cmd_auth,
    "cron": cmd_cron,
    "monitoring": cmd_monitoring,
    "tick": cmd_tick,
    "sync": cmd_sync,
    "dashboard": cmd_web,
    "gateway": cmd_gateway,
    "security": cmd_security,
    "token": cmd_token,
    "import": cmd_import,
    "import-agent": cmd_import_agent,
    "webhook": cmd_webhook,
    "whatsapp": cmd_whatsapp,
    "telegram": cmd_telegram,
    "acp": cmd_acp,
    "claw": cmd_claw,
    "console": cmd_console,
    "gui": cmd_gui,
    "uninstall": cmd_uninstall,
    "update": cmd_update,
    "verify": cmd_verify,
    "pairing": cmd_pairing,
    "slack": cmd_slack,
    "pause": cmd_pause,
    "peer": cmd_peer,
    "prompt-size": cmd_prompt_size,
    "skin": cmd_skin,
    "hooks": cmd_hooks,
    "login": cmd_login,
    "logout": cmd_logout,
    "memory": cmd_memory,
    "email": cmd_email,
    "remind": cmd_remind,
}
