"""Manutenção local do registro de aprovações protegidas do Chat."""

import argparse
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

from kairos_state.repositories.chat_approvals import ChatApprovalLedger


def _private_database(path: Path) -> Path:
    if not path.is_absolute() or path != path.resolve(strict=True):
        raise PermissionError
    directory, database = path.parent.stat(), path.stat()
    if (
        not stat.S_ISDIR(directory.st_mode)
        or not stat.S_ISREG(database.st_mode)
        or database.st_nlink != 1
        or any(
            info.st_uid != os.geteuid() or info.st_mode & 0o077 for info in (directory, database)
        )
    ):
        raise PermissionError
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True, help="caminho absoluto e privado")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("history", help="exporta o histórico sanitizado em JSON")
    commands.add_parser("prepare-restore", help="invalida a autoridade numa cópia offline")
    args = parser.parse_args(argv)
    try:
        ledger = ChatApprovalLedger(_private_database(args.database))
        result = ledger.local_history() if args.action == "history" else ledger.prepare_restore()
        output = json.dumps(result, allow_nan=False)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        sys.stderr.write("Manutenção das aprovações do Chat indisponível.\n")
        return 1
    sys.stdout.write(output + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
