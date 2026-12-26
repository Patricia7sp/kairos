"""Conta Claude da pessoa, usada pelo Claude Code oficial instalado na máquina.

A pessoa entra pelo próprio Claude Code (`claude auth login`). O Kairos não
inicia o login, não lê o arquivo de credenciais e não recebe token: ele só
executa o programa e lê a resposta. No cofre fica apenas a marca de que a
pessoa ativou o uso.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from kairos_container import in_container
from kairos_security.credentials.profile import ProfileCredentialService

__all__ = [
    "CLAUDE_AUTH_METHOD",
    "CLAUDE_FOLDER",
    "CLAUDE_PROVIDER",
    "ClaudeAccount",
    "ClaudeAccountError",
]

CLAUDE_PROVIDER = "claude"
CLAUDE_AUTH_METHOD = "claude_account"
#: Pasta do Claude Code dentro do perfil. Guarda o login dele: fica fora do backup
#: e das ferramentas de arquivo.
CLAUDE_FOLDER = "claude-account"
#: Versões anteriores ignoram `client_composed` e abririam arquivos citados com
#: `@caminho` no texto de uma mensagem.
MINIMUM_VERSION = (2, 1, 248)
_TIMEOUT = 30
#: O resto do ambiente não passa: uma chave de API ali trocaria a assinatura por
#: cobrança avulsa, e os demais segredos do Kairos não dizem respeito ao programa.
_INHERITED = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "TZ",
        "TMPDIR",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS",
    }
)
_SETTINGS = {
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_ARTIFACT": "1",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
    "DISABLE_AUTO_COMPACT": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_UPDATES": "1",
    "ENABLE_TOOL_SEARCH": "false",
}
ISOLATED = (
    "--no-session-persistence",
    "--strict-mcp-config",
    "--setting-sources",
    "",
    "--tools",
    "",
)
_versions: dict[tuple[str, int], bool] = {}


class ClaudeAccountError(Exception):
    """Motivo, em texto próprio, para a conta não poder ser usada."""


class ClaudeAccount:
    def __init__(self, home: Path) -> None:
        self._home = Path(home)
        self.folder = self._home.absolute() / CLAUDE_FOLDER

    # --- o programa -------------------------------------------------------

    def program(self) -> str:
        """Caminho do Claude Code, se existir em versão que trata o texto como texto."""
        path = shutil.which("claude")
        if path is None:
            raise ClaudeAccountError("O Claude Code não está instalado nesta máquina.")
        key = (path, os.stat(path).st_mtime_ns)
        if key not in _versions:
            found = re.match(r"(\d+)\.(\d+)\.(\d+)", self._run([path, "--version"]))
            if found is None:
                raise ClaudeAccountError("O Claude Code não informou a versão.")
            _versions[key] = tuple(map(int, found.groups())) >= MINIMUM_VERSION
        if not _versions[key]:
            wanted = ".".join(map(str, MINIMUM_VERSION))
            raise ClaudeAccountError(
                f"Atualize o Claude Code: é preciso a versão {wanted} ou mais."
            )
        return path

    def environment(self) -> dict[str, str]:
        inherited = {name: value for name, value in os.environ.items() if name in _INHERITED}
        return {
            **inherited,
            **_SETTINGS,
            "HOME": str(self.folder),
            "CLAUDE_CONFIG_DIR": str(self.folder),
        }

    def workspace(self) -> Path:
        """Pasta vazia e fixa: o programa anota cada pasta em que roda."""
        self.folder.mkdir(mode=0o700, exist_ok=True)
        path = self.folder / "vazio"
        path.mkdir(mode=0o700, exist_ok=True)
        return path

    def _run(self, command: list[str]) -> str:
        try:
            return subprocess.run(  # noqa: S603 -- programa resolvido, argumentos fixos
                command,
                cwd=self.workspace(),
                env=self.environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_TIMEOUT,
                check=False,
            ).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired):
            raise ClaudeAccountError("O Claude Code não respondeu.") from None

    # --- estado -----------------------------------------------------------

    def login_command(self) -> str:
        folder = shlex.quote(str(self.folder))
        if in_container():
            # Com outro usuário, o login ficaria ilegível para os serviços do Kairos.
            return (
                f"docker exec -it --user kairos -e CLAUDE_CONFIG_DIR={folder} "
                "kairos claude auth login"
            )
        return f"CLAUDE_CONFIG_DIR={folder} claude auth login"

    def _login(self) -> dict[str, Any]:
        """A situação do login segundo o próprio Claude Code. Sem segredos."""
        with suppress(ValueError):
            data = json.loads(self._run([self.program(), "auth", "status", "--json"]))
            if isinstance(data, dict):
                return data
        raise ClaudeAccountError("O Claude Code não informou a situação da conta.")

    def status(self, *, enabled: bool) -> dict[str, Any]:
        result: dict[str, Any] = {
            "state": "unavailable",
            "enabled": enabled,
            "account": None,
            "plan": None,
            "reason": None,
            "login_command": self.login_command(),
        }
        try:
            login = self._login()
        except ClaudeAccountError as exc:
            return {**result, "reason": str(exc)}
        if login.get("loggedIn") is not True:
            return {**result, "state": "signed_out"}
        if not _is_subscription(login):
            return {
                **result,
                "state": "not_subscription",
                "reason": "Este login cobra por uso. Entre com a assinatura do Claude.",
            }
        return {
            **result,
            "state": "connected" if enabled else "ready",
            "account": _text(login.get("email")),
            "plan": _text(login.get("subscriptionType")),
        }

    def enable(self) -> None:
        """Ativa o uso, só com uma assinatura já conectada pela pessoa."""
        login = self._login()
        if login.get("loggedIn") is not True or not _is_subscription(login):
            raise ClaudeAccountError("Entre primeiro com a sua assinatura do Claude.")
        ProfileCredentialService(self._home).save_primary(
            CLAUDE_PROVIDER, {"account": "Claude Code"}, auth_method=CLAUDE_AUTH_METHOD
        )

    # --- consumo ----------------------------------------------------------

    def usage(self) -> list[dict[str, Any]]:
        """Percentual usado de cada limite do plano. Não gasta o plano."""
        output = self._run(
            [
                self.program(),
                *("-p", "/usage", "--output-format", "stream-json", "--verbose"),
                *ISOLATED,
            ]
        )
        for line in output.splitlines():
            with suppress(ValueError):
                event = json.loads(line)
                report = event.get("usage_report") if isinstance(event, dict) else None
                limits = report.get("rate_limits") if isinstance(report, dict) else None
                rows = limits.get("limits") if isinstance(limits, dict) else None
                if isinstance(rows, list):
                    return [window for row in rows if (window := _window(row)) is not None]
        raise ClaudeAccountError("O Claude Code não informou o consumo desta conta.")


def _is_subscription(login: Mapping[str, Any]) -> bool:
    return login.get("authMethod") == "claude.ai" and login.get("apiProvider") == "firstParty"


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _window(row: object) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    percent = row.get("percent")
    if isinstance(percent, bool) or not isinstance(percent, int | float):
        return None
    scope = row.get("scope")
    model = scope.get("model") if isinstance(scope, dict) else None
    return {
        "group": "session" if row.get("group") == "session" else "weekly",
        "model": _text(model.get("display_name")) if isinstance(model, dict) else None,
        "percent": min(max(float(percent), 0.0), 100.0),
        "resets_at": _text(row.get("resets_at")),
    }
