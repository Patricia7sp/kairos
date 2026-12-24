"""Comando `kairos logout` — encerra a autenticação do provedor."""

from __future__ import annotations

import sys
from pathlib import Path


async def run_logout(home: Path, args) -> int:
    home = Path(home)
    provider = getattr(args, "provider", None)

    from kairos_providers.chatgpt_account import CHATGPT_PROVIDER, ChatGPTAccount
    from kairos_security.credentials import PassphraseFileError, VaultError
    from kairos_security.credentials.profile import ProfileCredentialService

    revoked = None
    try:
        if provider in (None, CHATGPT_PROVIDER):
            revoked = ChatGPTAccount(home).disconnect()
        removed = ProfileCredentialService(home).logout(provider) + (revoked is not None)
    except (PassphraseFileError, VaultError, OSError, ValueError):
        print("Logout não concluído: verifique os metadados e o estado do cofre.", file=sys.stderr)
        return 1
    except Exception as exc:
        raise VaultError("Logout não concluído: falha do backend de credenciais.") from exc
    if removed == 0:
        print("Nenhuma credencial local permanecia no cofre para esse escopo.")
    elif provider:
        print(f"Logout do provedor '{provider}'.")
    else:
        print("Logout de todos os provedores.")

    if revoked is False:
        print(
            "A OpenAI não confirmou o encerramento da conta ChatGPT. "
            "Desconecte o Kairos também em chatgpt.com/settings/usage.",
            file=sys.stderr,
        )
    return 0
