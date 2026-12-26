"""Comando `kairos user` — quem pode entrar no painel com código por e-mail."""

from __future__ import annotations

from pathlib import Path

from kairos_cli.handlers import ExitCode
from kairos_security.web_identity import IdentityStore


def run_user(home: Path, args) -> int:
    subcommand = getattr(args, "user_command", None) or "show"
    store = IdentityStore(home)
    user = store.active_user()
    if subcommand == "create":
        try:
            user = store.create_user(args.email, args.name, "owner")
        except ValueError as error:
            print(error)
            return ExitCode.ERROR
        print(f"{user.name} já pode entrar no painel com um código enviado a {user.email}.")
        print("O envio usa o canal E-mail da tela Mensageria; sem ele, o acesso segue pelo token.")
        return ExitCode.OK
    if user is None:
        print("Ninguém cadastrado. Use: kairos user create --email <e-mail> --name <nome>")
        return ExitCode.OK if subcommand == "show" else ExitCode.ERROR
    if subcommand == "show":
        print(f"{user.name} <{user.email}> · {len(store.sessions(user.id))} sessão(ões) aberta(s)")
    elif subcommand == "revoke":
        print(f"{store.revoke_sessions(user.id)} sessão(ões) encerrada(s).")
    elif subcommand == "deactivate":
        store.deactivate_user(user.id)
        print(f"{user.email} não entra mais, e as sessões abertas foram encerradas.")
    return ExitCode.OK
