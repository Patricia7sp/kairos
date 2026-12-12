from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from kairos_runtime import RuntimeCapabilities, RuntimeSession
from kairos_runtime.supervisor import EXPECTED_CODEX_VERSION
from kairos_state import connect, initialize_schema


def open_runtime_db(path: Path):
    connection = connect(path)
    initialize_schema(connection)
    return connection


def runtime_session(project: Path, session_id: str = "runtime-1") -> RuntimeSession:
    return RuntimeSession(
        session_id=session_id,
        runtime_kind="codex",
        cwd=str(project),
        sandbox="workspace_write",
    )


def capabilities(*features: str) -> RuntimeCapabilities:
    return RuntimeCapabilities(protocol_version=1, features=frozenset(features or ("text",)))


def pinned_codex_skip_reason() -> str | None:
    """Motivo para pular testes que exigem o Codex fixado; ``None`` se ele está no PATH.

    O runtime recusa qualquer versão diferente de ``EXPECTED_CODEX_VERSION``
    (fail closed). Um ``codex`` de outra versão no PATH não exercita o caminho
    que esses testes afirmam cobrir; ele só reproduz a recusa, já coberta em
    outro lugar. O motivo do pulo nomeia a versão encontrada para que a lacuna
    fique visível no relatório.
    """
    executable = shutil.which("codex")
    if executable is None:
        return "codex fixado indisponível no PATH"
    try:
        found = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=10, check=False
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"codex do PATH não respondeu à versão: {type(exc).__name__}"
    if found != EXPECTED_CODEX_VERSION:
        return f"codex do PATH é {found or 'desconhecido'!r}; os testes exigem {EXPECTED_CODEX_VERSION!r}"
    return None
