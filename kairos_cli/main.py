"""Ponto de entrada do `kairos`.

`_reversa_sdd/hermes-cli/` (superfície CLI).

**O fast path vem antes de tudo.** `--version` e a sondagem de modo container
não podem pagar o custo de montar a árvore de argparse inteira — e é
exatamente isso que `startup_fast` existe para evitar. A árvore só é montada
quando o comando pedido precisa dela.
"""

from __future__ import annotations

import sys

__all__ = ["build_parser", "main"]


def _fast_path(argv: list[str]) -> int | None:
    """Responde sem montar a árvore. `None` significa "siga o caminho lento".

    A guarda de leveza (`test_startup_fast_import_weight`) só tem sentido se
    alguém de fato usar o módulo antes dos imports pesados. Este é o uso.
    """
    if not argv:
        return None
    if argv[0] in ("--version", "-V"):
        from kairos_cli.startup_fast import fast_version_line

        print(fast_version_line())
        return 0
    return None


def build_parser():
    """Monta a árvore a partir do registro declarativo."""
    import argparse

    from kairos_cli.commands import COMMANDS

    parser = argparse.ArgumentParser(
        prog="kairos",
        description="Kairos — agente pessoal de IA.",
    )
    parser.add_argument("-V", "--version", action="store_true", help="mostra a versão e sai")
    parser.add_argument("--json", action="store_true", help="saída em JSON, para script")

    sub = parser.add_subparsers(dest="command", metavar="<comando>")

    for cmd in COMMANDS:
        p = sub.add_parser(cmd.name, help=cmd.help)
        p.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help=argparse.SUPPRESS,
        )

        if cmd.name == "runtime":
            _runtime_branch(p, cmd, argparse)
        elif cmd.name == "logs":
            _logs_args(p)
        elif cmd.subcommands:
            # `dest` nomeado por comando: é o que permite ao handler saber
            # qual subcomando veio sem inspecionar o parser.
            dest = f"{cmd.name.replace('-', '_')}_command"
            s = p.add_subparsers(dest=dest, metavar="<subcomando>")
            for scmd in cmd.subcommands:
                sp = s.add_parser(scmd.name, help=scmd.help)
                sp.add_argument(
                    "--json",
                    action="store_true",
                    default=argparse.SUPPRESS,
                    help=argparse.SUPPRESS,
                )
                if cmd.name == "cron":
                    _cron_args(scmd.name, sp)
                elif cmd.name == "security-events":
                    from kairos_cli.security_events import add_arguments

                    add_arguments(scmd.name, sp)
                elif cmd.name == "model":
                    _model_args(scmd.name, sp)
                else:
                    _extra_args(cmd.name, scmd.name, sp)
        else:
            _extra_args(cmd.name, None, p)

    return parser


def _audit_grant_args(parser) -> None:
    """Fontes do grant de leitura que não aparecem na lista de processos."""
    parser.add_argument(
        "--grant",
        help="Recusado: o valor na linha de comando aparece em `ps`; use uma das opções abaixo",
    )
    parser.add_argument(
        "--grant-stdin", action="store_true", help="Lê o grant de leitura da entrada padrão"
    )
    parser.add_argument(
        "--grant-file", help="Lê o grant de um arquivo regular do próprio usuário, modo 0600"
    )


#: Subcomandos do monitor de auditoria (E1.7), tratados por `_cron_audit_args`.
_CRON_AUDIT_SUBCOMMANDS = frozenset({"audit-create", "audit-activate", "audit-status"})


def _cron_audit_args(subcommand: str, parser) -> None:
    """Argumentos do monitor de auditoria (E1.7)."""
    if subcommand == "audit-create":
        from kairos_cron.security_monitor import PROPOSALS

        parser.add_argument("--name", required=True)
        parser.add_argument("--prompt", help="Instrução do alerta (padrão: resumo da mudança)")
        parser.add_argument("--project", required=True, help="Projeto cadastrado na autoridade")
        parser.add_argument("--revision", required=True, help="Revisão exportada do projeto")
        _audit_grant_args(parser)
        parser.add_argument(
            "--principal",
            help="Principal do grant (padrão: o operador local da autoridade)",
        )
        parser.add_argument(
            "--deliver",
            required=True,
            help="Destino 'plataforma:destino' do alerta (obrigatório; ex.: telegram:operadora)",
        )
        timing = parser.add_mutually_exclusive_group(required=True)
        # Só as propostas cujos perfis o AuditService executa (SERVICE_PROFILES).
        available = sorted(name for name, item in PROPOSALS.items() if item["available"])
        timing.add_argument("--proposal", choices=available, help="Agenda proposta")
        timing.add_argument("--every", type=int, help="Intervalo em minutos")
        timing.add_argument("--expr", help="Expressão cron de cinco campos, em UTC")
    elif subcommand == "audit-activate":
        parser.add_argument("job_id")
        _audit_grant_args(parser)
    elif subcommand == "audit-status":
        parser.add_argument("job_id")


def _cron_args(subcommand: str, parser) -> None:
    import argparse

    if subcommand in _CRON_AUDIT_SUBCOMMANDS:
        _cron_audit_args(subcommand, parser)
        return
    if subcommand == "create":
        parser.add_argument("--name", required=True)
        parser.add_argument("--prompt", required=True)
        timing = parser.add_mutually_exclusive_group(required=True)
        timing.add_argument("--at", help="Data ISO com fuso horário")
        timing.add_argument("--every", type=int, help="Intervalo em minutos")
        timing.add_argument("--expr", help="Expressão cron de cinco campos, em UTC")
        parser.add_argument(
            "--times",
            type=int,
            help="Limite de ocorrências (1–1000000); falhas também contam. Sem opção: ilimitado em recorrentes",
        )
        monitor_group = parser.add_mutually_exclusive_group()
        monitor_group.add_argument(
            "--monitor",
            help="Comando da fonte que decide se o agente roda (exige agendamento recorrente)",
        )
        monitor_group.add_argument(
            "--monitor-calendar",
            action="store_true",
            help="Monitor de calendário: lembra os eventos que entram na janela (exige agendamento recorrente)",
        )
        parser.add_argument(
            "--window-minutes",
            type=int,
            help="Janela de lembretes em minutos (1–1440; padrão 120), para --monitor-calendar",
        )
        parser.add_argument(
            "--deliver",
            help="Entrega a saída ao destino 'plataforma:destino' (adapter registrado no gateway)",
        )
    elif subcommand == "monitor-set":
        parser.add_argument("job_id")
        parser.add_argument("script", help="Comando da fonte, sem shell")
    elif subcommand == "monitor-calendar-set":
        parser.add_argument("job_id")
        parser.add_argument(
            "--window-minutes",
            type=int,
            help="Janela de lembretes em minutos (1–1440; padrão 120)",
        )
    elif subcommand in (
        "pause",
        "resume",
        "remove",
        "monitor-clear",
        "monitor-show",
        "monitor-run",
    ):
        parser.add_argument("job_id")
    elif subcommand == "notepad":
        parser.add_argument("job_id")
        parser.add_argument(
            "notepad_action",
            nargs="?",
            default="list",
            choices=["get", "set", "delete", "list"],
            help="Ação (padrão: list)",
        )
        parser.add_argument("key", nargs="?", help="Chave (get/set/delete)")
        parser.add_argument("value", nargs="?", help="Valor a guardar (set)")
    elif subcommand == "history":
        parser.add_argument("job_id", nargs="?")
    elif subcommand == "blueprint":
        boo = parser.add_subparsers(dest="blueprint_command", metavar="<subcomando>")
        bp_list = boo.add_parser("list", help="Lista o catálogo de blueprints")
        bp_list.add_argument(
            "--category", help="Filtra por categoria (daily, weekly, email, general)"
        )
        bp_list.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help=argparse.SUPPRESS,
        )
        bp_show = boo.add_parser("show", help="Mostra as quatro superfícies de um blueprint")
        bp_show.add_argument("key")
        bp_show.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help=argparse.SUPPRESS,
        )
        bp_create = boo.add_parser(
            "create", help="Cria um job a partir de um blueprint (slots slot=valor)"
        )
        bp_create.add_argument("key", help="Chave do blueprint; ou um slash command inteiro")
        bp_create.add_argument(
            "sets",
            nargs="*",
            metavar="slot=valor",
            help="Valores dos slots; defaults são usados onde omitidos",
        )
        bp_create.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help=argparse.SUPPRESS,
        )


def _model_args(subcommand: str, parser) -> None:
    if subcommand == "list":
        parser.add_argument("--provider", help="Filtra pelo provedor")
        parser.add_argument("--free", action="store_true", help="Somente modelos gratuitos")
    elif subcommand in ("refresh", "test", "set"):
        parser.add_argument("provider", help="Identificador do provedor")
        if subcommand == "set":
            parser.add_argument("model", help="Identificador exato do modelo")


def _extra_args(  # noqa: PLR0912, PLR0915 - dispatcher de argumentos por comando; cascata objetiva, não (de)codificável em tabela
    command: str, subcommand: str | None, parser
) -> None:
    """Argumentos específicos, onde o comando os exige."""
    import argparse

    if command == "plugins" and subcommand == "remove":
        parser.description = "Remove instalação sem importar código; preserva plugin-data. Callbacks ativos exigem reinício. Erro parcial informa residuo_id; não retoma limpeza."
        parser.add_argument("name", metavar="NOME", help="filho imediato em plugins/")
        parser.add_argument(
            "--yes", action="store_true", help="Confirma a remoção irreversível da instalação"
        )
    elif command == "mcp" and subcommand in {"test", "remove"}:
        parser.add_argument("name", metavar="NOME", help="nome do servidor configurado")
    elif command == "config" and subcommand == "show":
        parser.add_argument("key", nargs="?", help="chave pontilhada")
    elif command == "skills" and subcommand == "add":
        parser.add_argument("--file", required=True, help="SKILL.md local (sem stdin ou URL)")
    elif command == "skills" and subcommand == "identify":
        parser.description = (
            "Consulta evidências da instalação, somente leitura. removivel é diagnóstico "
            "do instante observado; remove revalida as provas e os guards disponíveis. "
            "Cobertura organizacional limitada ao namespace e às proteções registradas."
        )
        parser.add_argument("name", metavar="NOME", help="filho imediato em skills/, kebab-case")
    elif command == "skills" and subcommand == "remove":
        parser.description = (
            "Remove uma instalação com snapshot reversível. Exige origem comprovada por "
            "autoria vigente ou bundle instalado íntegro; origem desconhecida, bundled "
            "editada sem prova e hub sem identificação anterior são recusados."
        )
        parser.add_argument("name", metavar="NOME", help="filho imediato em skills/, kebab-case")
        parser.add_argument("--yes", action="store_true", help="Confirma a remoção reversível")
    elif command == "skills" and subcommand in {"adopt", "unadopt"}:
        action = "A adoção" if subcommand == "adopt" else "A revogação"
        parser.description = (
            f"{action} altera somente a autoridade local da instalação; os arquivos e seu "
            "histórico permanecem preservados. Exige usuário em primeiro plano e --yes."
        )
        parser.add_argument("name", metavar="NOME", help="filho imediato em skills/, kebab-case")
        parser.add_argument("--yes", action="store_true", help="Confirma a alteração de autoridade")
        if subcommand == "unadopt":
            parser.add_argument(
                "--expect-adoption",
                metavar="ID",
                help="Revoga somente se este ainda for o ID da adoção vigente",
            )
    elif command == "skills" and subcommand == "history":
        parser.add_argument("--name", help="Nome da skill")
        parser.add_argument(
            "--limit", type=_skill_history_limit, default=20, help="1 a 100 (padrão 20)"
        )
    elif command == "skills" and subcommand == "rollback":
        parser.add_argument(
            "operation_id", metavar="ID", help="ID de criação ou remoção concluída no histórico"
        )
    elif command == "config" and subcommand == "set":
        parser.add_argument("key")
        parser.add_argument("value")
    elif command == "monitoring" and subcommand == "test":
        parser.add_argument("job_id", help="ID do agendamento monitorado")
    elif command == "approvals" and subcommand == "test":
        # `cmdline`, não `command`: o parser de topo já usa `dest="command"`,
        # e um positional homônimo o SOBRESCREVE — o despacho passaria a ver
        # a linha de comando avaliada como se fosse o comando pedido.
        parser.add_argument("cmdline", help="o comando a avaliar")
        parser.add_argument("--yolo", action="store_true")
        parser.add_argument("--deny", action="append", metavar="GLOB")
        parser.add_argument("--allow", action="append", metavar="GLOB")
        parser.add_argument(
            "--isolated-backend",
            action="store_true",
            help="avalia como se o comando rodasse em backend atestado (Camada 1: o sandbox é a fronteira)",
        )
    elif command in ("run", "chat"):
        parser.add_argument("prompt", nargs="*", help="a mensagem")
        parser.add_argument("-q", "--quiet", action="store_true")
        if command == "chat":
            parser.add_argument(
                "--session",
                required=True,
                type=_nonblank_session,
                metavar="ID",
                help="ID não vazio da conversa persistida",
            )
        else:
            parser.add_argument(
                "--session",
                default="cli-default",
                type=_nonblank_session,
                metavar="ID",
                help="ID da conversa persistida (padrão: cli-default)",
            )
        parser.add_argument("--provider", help="provider do override deste turno")
        parser.add_argument("--model", help="modelo do override deste turno")
        parser.add_argument(
            "--web-search",
            action="store_true",
            help="habilita busca web no Chat; consultas são enviadas ao DuckDuckGo",
        )
        parser.add_argument(
            "--workspace", help="Diretório autorizado para ferramentas (padrão: diretório atual)"
        )
        parser.add_argument(
            "--tools",
            action="store_true",
            help="habilita ferramentas do Chat; mutações exigem aprovação no terminal",
        )
        parser.add_argument(
            "--allow-tool",
            action="append",
            default=[],
            metavar="NOME",
            help="autoriza uma ferramenta mutadora neste turno; exige --tools, --workspace e mensagem",
        )
        parser.add_argument(
            "--experiences",
            action=argparse.BooleanOptionalAction,
            default=True,
            help="injeta experiências ativas como referência no turno atual (padrão: ligado)",
        )
        parser.add_argument(
            "--skills-catalog",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="catálogo automático por padrão; exige quando ligado ou desliga índice e leitura",
        )
        parser.add_argument(
            "--skill",
            action="append",
            default=[],
            metavar="NOME",
            help="envia uma skill instalada como contexto; repetível, exige mensagem única",
        )
        parser.add_argument(
            "--idempotency-key",
            help="chave durável para repetir manualmente o mesmo turno de runtime",
        )
    elif command == "memory" and subcommand == "experiences":
        parser.add_argument(
            "experience_action",
            choices=("list", "add", "confirm", "reject", "invalidate", "record"),
            help="Ação sobre as experiências aprendidas",
        )
        parser.add_argument(
            "experience_id", nargs="?", help="ID da experiência (exceto em list/add)"
        )
        parser.add_argument("--trigger", help="Gatilho textual (add)")
        parser.add_argument("--observation", default="", help="Observação/erro observado (add)")
        parser.add_argument("--correction", help="Correção a aplicar (add)")
        parser.add_argument("--scope", default="global", help="Escopo da experiência (add)")
        parser.add_argument("--confidence", type=float, default=0.9, help="Confiança inicial (add)")
        parser.add_argument(
            "--status",
            choices=("candidata", "ativa", "invalida"),
            default="ativa",
            help="Estado inicial da experiência (add)",
        )
        parser.add_argument(
            "--all", action="store_true", help="Inclui candidatas e inválidas na listagem (list)"
        )
        parser.add_argument(
            "--success", action="store_true", help="Registra sucesso no record (senão, falha)"
        )
    elif command == "gateway" and subcommand in ("run", None):
        parser.add_argument("--once", action="store_true", help="Roda um único tick e sai")
        parser.add_argument(
            "--interval", type=float, default=5.0, help="Segundos entre ticks (padrão: 5)"
        )
    elif command == "gateway" and subcommand == "stop":
        parser.add_argument("--reason", default="manual", help="Motivo registrado no marcador")
    elif command == "telegram" and subcommand == "config":
        parser.add_argument(
            "--enabled", choices=("true", "false"), help="ativa/desativa envio (outbound)"
        )
        parser.add_argument(
            "--inbound-enabled", choices=("true", "false"), help="ativa/desativa canal de entrada"
        )
        parser.add_argument("--allowed-ids", help="IDs Telegram autorizados, separados por vírgula")
        parser.add_argument("--poll-interval", type=float, help="segundos entre polls (0.5–300)")
        parser.add_argument(
            "--mode",
            choices=("poll", "webhook"),
            help="transporte do canal: poll (long-poll) ou webhook (POST público)",
        )
        parser.add_argument("--chat-default", help="chat_id padrão para envio")
    elif command == "telegram" and subcommand == "webhook":
        parser.add_argument(
            "url", help="URL HTTPS pública do webhook (ex.: https://host/api/inbound/telegram)"
        )
    elif command == "telegram" and subcommand == "webhook-off":
        parser.add_argument(
            "--drop-pending", action="store_true", help="descarta updates pendentes"
        )
    elif command == "slack" and subcommand == "config":
        parser.add_argument(
            "--enabled", choices=("true", "false"), help="ativa/desativa envio (outbound)"
        )
        parser.add_argument("--channel-default", help="canal padrão de envio (#canal)")
    elif command == "whatsapp" and subcommand == "config":
        parser.add_argument(
            "--enabled", choices=("true", "false"), help="ativa/desativa envio (outbound)"
        )
        parser.add_argument("--phone-number-id", help="Phone Number ID (Meta Cloud API)")
        parser.add_argument("--number-default", help="número padrão de envio (E.164)")
    elif command == "telegram" and subcommand == "stop":
        parser.add_argument("--reason", default="manual", help="Motivo registrado no marcador")
    elif command == "import" and subcommand is None:
        parser.add_argument("--data", help="Dados JSON a importar")
    elif command == "verify" and subcommand is None:
        parser.add_argument(
            "--path", help="Raiz do projeto a verificar (padrão: diretório corrente)"
        )
        parser.add_argument(
            "--save",
            action="store_true",
            help="Grava a receita detectada no manifesto e continua",
        )
        parser.add_argument(
            "--detect-only",
            action="store_true",
            help="Apenas detecta/imprime a receita e sai (não executa fases)",
        )
        parser.add_argument(
            "--phase",
            action="append",
            choices=("bootstrap", "build", "test", "start"),
            help="Seleciona fases (repetível); sem isto, roda bootstrap/build/test + start",
        )
        parser.add_argument(
            "--timeout",
            type=float,
            default=600.0,
            help="Segundos por fase de comando (padrão: 600)",
        )
        parser.add_argument(
            "--ready-timeout",
            type=float,
            default=60.0,
            help="Segundos de espera pela readiness (padrão: 60)",
        )
        parser.add_argument(
            "--skip-start", action="store_true", help="Não sobe o app nem testa a readiness"
        )
        parser.add_argument(
            "--port", type=int, help="Override da porta do start (padrão: a da receita ou 8000)"
        )
    elif command == "import-agent" and subcommand is None:
        parser.add_argument("--data", help="Dados JSON do agente a importar")
    elif command == "login" and subcommand is None:
        parser.add_argument("--provider", required=True, help="Identificador do provedor")
        parser.add_argument(
            "--api-key", help="Chave de API do provedor (padrão: prompt oculto no terminal)"
        )
    elif command == "logout" and subcommand is None:
        parser.add_argument("--provider", help="Provedor a desconectar (padrão: todos)")
    elif command == "prompt-size" and subcommand == "set":
        parser.add_argument("--size", type=int, required=True, help="Tamanho do prompt")
    elif command == "console" and subcommand == "eval":
        parser.add_argument("--expression", required=True, help="Expressão a avaliar")
    elif command == "skin" and subcommand == "use":
        parser.add_argument("--theme", required=True, help="Tema a aplicar")
    elif command == "hooks" and subcommand == "use":
        parser.add_argument("--hook", required=True, help="Hook a ativar")
    elif command in ("pairing", "peer") and subcommand in ("revoke", "remove", "add"):
        parser.add_argument("--target", required=True, help="Identificador do alvo")
    elif command == "token" and subcommand in ("show", None):
        parser.add_argument(
            "--reveal", action="store_true", help="Imprime o token inteiro (pense antes)"
        )
    elif command == "user" and subcommand == "create":
        parser.add_argument("--email", required=True, help="E-mail que recebe o código")
        parser.add_argument("--name", required=True, help="Nome da pessoa")
    elif command == "auth" and subcommand == "migrate":
        parser.add_argument(
            "--confirm-remove-plaintext",
            action="store_true",
            help="Confirma a remoção dos segredos legados após verificação",
        )
    elif command == "security":
        parser.add_argument(
            "--target", help="Diretório de runtime a auditar (padrão: $KAIROS_HOME)"
        )
        parser.add_argument(
            "--source", help="Raiz do código-fonte a auditar (padrão: detecta o repositório)"
        )
        parser.add_argument(
            "--no-source", action="store_true", help="Audita só o runtime, sem ler o código-fonte"
        )
        parser.add_argument(
            "--fail-on",
            choices=["critical", "high", "medium", "low"],
            default="high",
            help="Endurece o limiar padrão high com medium/low; critical não dispensa achado high",
        )
    elif command == "dashboard":
        parser.add_argument("--port", type=int, default=9119, help="Porta HTTP (padrão: 9119)")
        parser.add_argument(
            "--host",
            default="127.0.0.1",
            help="Host de escuta (padrão: 127.0.0.1; use 0.0.0.0 para expor na rede)",
        )
        parser.add_argument(
            "--no-browser", action="store_true", help="Não abre o navegador automaticamente"
        )
    elif command == "email" and subcommand in ("config", "status", "test"):
        if subcommand == "config":
            parser.add_argument(
                "--enabled", choices=("true", "false"), help="ativa/desativa o canal de saída"
            )
            parser.add_argument("--smtp-host", help="servidor SMTP (ex.: smtp.gmail.com)")
            parser.add_argument("--smtp-port", type=int, help="porta SMTP (padrão: 587)")
            parser.add_argument(
                "--tls", choices=("true", "false"), help="usa STARTTLS (padrão: true)"
            )
            parser.add_argument("--from-addr", help="remetente (e usuário SMTP)")
            parser.add_argument("--address-default", help="destino padrão (alvo home)")
            parser.add_argument("--subject-default", help="assunto padrão das mensagens")
        elif subcommand == "test":
            parser.add_argument(
                "destinatario", nargs="?", help="destino do teste (padrão: alvo home)"
            )
    elif command == "remind":
        parser.add_argument("quando", help="quando: '30m', '2h', '1d', '14:00' ou ISO com fuso")
        parser.add_argument(
            "mensagem",
            nargs="+",
            help="texto do lembrete (junta-se os termos com espaço)",
        )
        parser.add_argument(
            "-d",
            "--deliver",
            nargs="?",
            const="__email_home__",
            metavar="TARGET",
            help="entrega ao alvo plataforma:destino; sem valor, usa o alvo home do email",
        )
    elif command == "gateway" and subcommand == "send":
        parser.add_argument("target", help="alvo plataforma:destino (ex.: email:o@x.com)")
        parser.add_argument(
            "texto",
            nargs="+",
            help="mensagem a enviar (junta-se os termos com espaço)",
        )
    elif command == "uninstall" and subcommand is None:
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Confirma a remoção do home (sem isto, o uninstall é recusa)",
        )


def _runtime_branch(parser, command, argparse) -> None:
    """Build the sole three-level CLI branch without changing legacy dispatch."""
    subparsers = parser.add_subparsers(dest="runtime_command", metavar="<subcomando>")
    for child in command.subcommands:
        child_parser = subparsers.add_parser(child.name, help=child.help)
        child_parser.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS
        )
        if child.name == "session":
            session_parsers = child_parser.add_subparsers(
                dest="runtime_session_command", metavar="<subcomando>"
            )
            for leaf in child.subcommands:
                leaf_parser = session_parsers.add_parser(leaf.name, help=leaf.help)
                leaf_parser.add_argument(
                    "--json",
                    action="store_true",
                    default=argparse.SUPPRESS,
                    help=argparse.SUPPRESS,
                )
                _runtime_args(leaf.name, leaf_parser, session=True)
        else:
            _runtime_args(child.name, child_parser, session=False)


def _runtime_args(command: str, parser, *, session: bool) -> None:
    if command in {"project-export", "changes", "apply", "publish"}:
        required = {
            "project-export": ("repo", "revision", "catalog"),
            "changes": ("session", "output"),
            "apply": ("repo", "bundle", "approve", "branch", "worktree", "receipt"),
            "publish": ("receipt", "title", "base"),
        }
        for name in required[command]:
            parser.add_argument("--" + name, required=True)
        if command == "apply":
            parser.add_argument("--test", action="append", required=True)
    elif session and command == "create":
        parser.add_argument("--cwd", required=True)
        parser.add_argument(
            "--sandbox",
            required=True,
            choices=["read_only", "workspace_write", "broad_access"],
        )
        parser.add_argument("--consent", action="store_true")
        parser.add_argument("--session", dest="session_id")
        parser.add_argument("--parent-session")
    elif session and command == "end":
        parser.add_argument("--session", required=True, type=_nonblank_session)
    elif command == "login":
        parser.add_argument(
            "--method", required=True, choices=["apiKey", "chatgpt", "chatgptDeviceCode"]
        )
    elif command == "approve":
        parser.add_argument("--session", required=True, type=_nonblank_session)
        parser.add_argument("--approval", required=True)
        parser.add_argument("--decision", required=True, choices=["accept", "decline"])
    elif command == "cancel":
        parser.add_argument("--session", required=True, type=_nonblank_session)
        parser.add_argument("--turn", required=True)
    elif command == "watch":
        parser.add_argument("--session", required=True, type=_nonblank_session)
        parser.add_argument("--cursor")


def _logs_args(parser) -> None:
    parser.add_argument("--limit", type=_logs_limit, default=50, help="Máximo de eventos (1–200)")
    parser.add_argument("--service", choices=("web", "chat", "search", "cron", "backup"))
    parser.add_argument("--level", choices=("info", "warning", "error"))


def _logs_limit(value: str) -> int:
    import argparse

    try:
        limit = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--limit deve ser um inteiro entre 1 e 200") from exc
    if not 1 <= limit <= 200:
        raise argparse.ArgumentTypeError("--limit deve estar entre 1 e 200")
    return limit


def _skill_history_limit(value: str) -> int:
    from argparse import ArgumentTypeError

    try:
        limit = int(value)
    except ValueError:
        raise ArgumentTypeError("limite deve ser um inteiro de 1 a 100") from None
    if not 1 <= limit <= 100:
        raise ArgumentTypeError("limite deve ser um inteiro de 1 a 100")
    return limit


def _nonblank_session(value: str) -> str:
    session_id = value.strip()
    if not session_id:
        from argparse import ArgumentTypeError

        raise ArgumentTypeError("--session exige um ID não vazio")
    return session_id


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)

    rapido = _fast_path(args_list)
    if rapido is not None:
        return rapido

    from kairos_cli.commands import find_command
    from kairos_cli.handlers import HANDLERS, ExitCode

    parser = build_parser()
    args = parser.parse_args(args_list)

    if getattr(args, "version", False):
        from kairos_cli.startup_fast import fast_version_line

        print(fast_version_line())
        return ExitCode.OK

    if not args.command:
        if not getattr(args, "json", False):
            from kairos_cli.shell import run_shell, should_open_shell

            if should_open_shell():
                return run_shell()
        parser.print_help()
        return ExitCode.USAGE

    handler = HANDLERS.get(args.command)
    if handler is None:
        cmd = find_command(args.command)
        # A regra do projeto: um comando que reporta sucesso sem efeito é
        # pior que um comando ausente. Sair com 0 aqui faria script acreditar
        # que a operação aconteceu.
        print(
            f"kairos: '{args.command}' está declarado na superfície mas ainda não "
            f"foi implementado.",
            file=sys.stderr,
        )
        if cmd and cmd.unit:
            print(
                f"kairos: a unit '{cmd.unit}' já existe; falta a ligação do comando.",
                file=sys.stderr,
            )
        return ExitCode.NOT_IMPLEMENTED

    try:
        return handler(args)
    except KeyboardInterrupt:
        print("\ninterrompido", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        # DELIBERADO: o CLI é a superfície do usuário final. Traceback aqui é
        # ruído; o diagnóstico completo é trabalho do `doctor`.
        print(f"kairos: {type(exc).__name__}: {exc}", file=sys.stderr)
        return ExitCode.ERROR


if __name__ == "__main__":
    raise SystemExit(main())
