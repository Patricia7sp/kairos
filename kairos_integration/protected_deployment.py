"""Configuração da composição dedicada. A autoridade continua no ledger."""

import os
import re
from pathlib import Path

from kairos_filesystem.protected_workspaces import load_protected_inventory
from kairos_integration.protected_chat import valid_session

EXECUTOR_UID = 12001
COORDINATOR_UID = 12002
PROTECTED_GID = 12003
DATABASE = Path("/protected-state/chat.db")
CHANNEL = Path("/protected-channel/executor.sock")
CATALOG = Path("/catalog")
KEY = Path("/protected-key/key")


def environment(uid: int) -> tuple[str, str]:
    if (
        (os.getuid(), os.getgid()) != (uid, PROTECTED_GID)
        or Path("/run/docker.sock").exists()
        or Path("/var/run/docker.sock").exists()
        or load_protected_inventory() is None
    ):
        raise PermissionError("Isolamento da composição protegida indisponível.")
    session = os.environ.get("KAIROS_E14B_SESSION", "")
    filename = os.environ.get("KAIROS_E14B_FILENAME", "")
    if not valid_session(session) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", filename):
        raise ValueError("Destino da composição protegida inválido.")
    return session, filename
