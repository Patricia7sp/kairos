"""Anúncio honesto: só perfis ligados ao AuditService aparecem como ativos.

`SERVICE_PROFILES` é a fonte única dos perfis que o serviço executa. Cada
superfície que oferece ou aceita um perfil é conferida contra ela por
invariante, não por lista congelada.
"""

from __future__ import annotations

import contextlib
import io
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from test_audit_service import PRINCIPAL, audit_service
from test_security_snapshot import register

from kairos_cli.main import build_parser
from kairos_cron.security_monitor import PROPOSALS, validate_security_monitor
from kairos_security.models import AuditProfile
from kairos_security.policy import SERVICE_PROFILES
from kairos_state import connect, initialize_schema

PROJECT = str(uuid.uuid4())
REVISION = "a" * 40


def _monitor(profile: str) -> dict:
    return {
        "type": "security_audit",
        "principal": PRINCIPAL,
        "project": PROJECT,
        "revision": REVISION,
        "profile": profile,
    }


def _served(profiles) -> bool:
    return all(AuditProfile(profile) in SERVICE_PROFILES for profile in profiles)


class CronTests(unittest.TestCase):
    def test_proposta_so_fica_disponivel_com_todos_os_perfis_servidos(self):
        for name, proposal in PROPOSALS.items():
            with self.subTest(proposal=name):
                self.assertIs(proposal["available"], _served(proposal["profiles"]))

    def test_monitor_recusa_perfil_que_o_servico_nao_executa(self):
        for profile in AuditProfile:
            with self.subTest(profile=profile.value):
                if profile in SERVICE_PROFILES:
                    validate_security_monitor(_monitor(profile.value))
                else:
                    with self.assertRaises(ValueError):
                        validate_security_monitor(_monitor(profile.value))


class CliTests(unittest.TestCase):
    def argv(self, proposal: str) -> list[str]:
        return [
            "cron",
            "audit-create",
            "--name",
            "Auditoria",
            "--project",
            PROJECT,
            "--revision",
            REVISION,
            "--proposal",
            proposal,
            "--deliver",
            "telegram:operadora",
        ]

    def test_cli_so_oferece_propostas_disponiveis(self):
        for name, proposal in PROPOSALS.items():
            with self.subTest(proposal=name):
                stderr = io.StringIO()
                if proposal["available"]:
                    args = build_parser().parse_args(self.argv(name))
                    self.assertEqual(args.proposal, name)
                    continue
                with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
                    build_parser().parse_args(self.argv(name))
                self.assertIn("invalid choice", stderr.getvalue())

    def test_ajuda_nao_anuncia_proposta_indisponivel(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit):
            build_parser().parse_args(["cron", "audit-create", "--help"])
        help_text = stdout.getvalue()
        for name, proposal in PROPOSALS.items():
            with self.subTest(proposal=name):
                self.assertIs(name in help_text, proposal["available"])


class ServicoTests(unittest.TestCase):
    def test_execucao_registrada_usa_perfil_servido(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        authority, selectors, _ = register(tmp, {"app.py": b"print('ok')\n"})
        state = tmp / "live" / "state.db"
        with closing(connect(state)) as db:
            initialize_schema(db)
        (tmp / "admin").mkdir(mode=0o700)
        service = audit_service(authority, state)
        service.provision()
        run_id = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid.uuid4()), **selectors)
        with closing(sqlite3.connect(state)) as db:
            [(profile,)] = db.execute("SELECT profile FROM audit_runs WHERE id = ?", (run_id,))
        self.assertIn(AuditProfile(profile), SERVICE_PROFILES)


if __name__ == "__main__":
    unittest.main()
