"""Perfil dependency_advisories: inventário offline e consulta injetável."""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from typing import ClassVar

from kairos_runtime.projects import export_project
from kairos_security import format_cli_summary, format_json_report
from kairos_security.checks.dependencies import (
    Advisory,
    AdvisoryResponseError,
    AdvisorySourceUnavailable,
    LocalAdvisoryDatabase,
    Package,
    audit_dependencies,
)
from kairos_security.checks.detector_contract import AuditContext
from kairos_security.models import AuditProfile, CheckError, CheckState, Severity
from kairos_security.policy import assess_audit
from kairos_tools.authorization import AuditAuthority

PYPROJECT = b'[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = ["jinja2"]\n'
UV_LOCK = b"""version = 1
requires-python = ">=3.11"

[[package]]
name = "demo"
version = "0.1.0"
source = { editable = "." }

[[package]]
name = "Jinja2"
version = "3.1.2"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "markupsafe"
version = "2.1.3"
source = { registry = "https://pypi.org/simple" }
"""
PACKAGE_JSON = b'{"name": "web", "version": "1.0.0", "dependencies": {"left-pad": "^1.3.0"}}'
PACKAGE_LOCK = json.dumps(
    {
        "name": "web",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "web", "version": "1.0.0"},
            "node_modules/left-pad": {"version": "1.3.0"},
            "node_modules/@scope/util": {"version": "2.0.0"},
            "node_modules/@scope/util/node_modules/left-pad": {"version": "1.1.0"},
        },
    }
).encode()


def _database(path: Path, advisories) -> LocalAdvisoryDatabase:
    path.write_text(
        json.dumps({"format": "kairos-advisories/1", "advisories": advisories}), encoding="utf-8"
    )
    return LocalAdvisoryDatabase(path)


JINJA_ADVISORY = {
    "id": "GHSA-SINT-0001",
    "ecosystem": "PyPI",
    "name": "jinja2",
    "versions": ["3.1.2"],
    "severity": "high",
}


class _Fixture(unittest.TestCase):
    """Captura real pela autoridade: exportação git + grant + capture."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.database_path = self.tmp / "advisories.json"

    def snapshot(self, files: dict[str, bytes]):
        repo = self.tmp / "repo"
        repo.mkdir()
        for name, content in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_bytes(content)
        git = ["git", "-C", str(repo)]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run(
            [
                *git,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        published = export_project(repo, "HEAD", self.tmp / "catalog")
        home = self.tmp / "private"
        home.mkdir(mode=0o700)
        authority = AuditAuthority(home)
        authority.initialize()
        revision = published["revision"]
        project = authority.register(self.tmp / "catalog", revision)
        grant = authority.grant("web:operador", project, revision, expires=int(time.time()) + 120)
        inbox = queue.Queue(1)
        authority.capture("web:operador", project, revision, grant, inbox)
        return inbox.get_nowait()

    def reset(self):
        for name in ("repo", "catalog", "private"):
            shutil.rmtree(self.tmp / name, ignore_errors=True)

    def context(self, snapshot, egress=()):
        return AuditContext(snapshot.project, snapshot.revision, frozenset(egress))

    def audit(self, files, source):
        snapshot = self.snapshot(files)
        return audit_dependencies(snapshot, self.context(snapshot), source=source)

    def checks(self, report):
        return {c.check_id: c for c in assess_audit(report).checks}


class InventarioTests(_Fixture):
    def test_sem_manifestos_e_inaplicavel_verificavel_e_passa(self):
        report = self.audit({"README.md": b"# demo\n"}, source=None)
        checks = self.checks(report)
        self.assertEqual(report.profile, AuditProfile.DEPENDENCY_ADVISORIES)
        self.assertEqual(checks["dependency_inventory"].applicable_manifests, 0)
        self.assertIs(checks["dependency_advisories"].state, CheckState.NOT_APPLICABLE)
        self.assertEqual(assess_audit(report).policy_outcome, "pass")

    def test_manifesto_sem_lock_nunca_aprova(self):
        source = _database(self.database_path, [])
        for files in (
            {"package.json": PACKAGE_JSON},
            {"pyproject.toml": PYPROJECT},
            {"requirements.txt": b"requests>=2\n"},
        ):
            with self.subTest(files=sorted(files)):
                self.reset()
                report = self.audit(files, source)
                inventory = self.checks(report)["dependency_inventory"]
                self.assertEqual(
                    (inventory.state, inventory.error),
                    (CheckState.PARTIAL, CheckError.LOCK_MISSING),
                )
                self.assertNotEqual(inventory.state, CheckState.NOT_APPLICABLE)
                self.assertEqual(assess_audit(report).policy_outcome, "unknown")
                self.assertTrue(any(f.id == "SEC-DEP-002" for f in report.findings))

    def test_lock_e_requirements_fixados_sao_resolvidos_sem_instalar(self):
        seen: list[tuple[Package, ...]] = []

        class Recorder:
            source_id = "registro-local"
            egress = None

            def query(self, packages):
                seen.append(tuple(packages))
                return ()

        report = self.audit(
            {
                "pyproject.toml": PYPROJECT,
                "uv.lock": UV_LOCK,
                "web/package.json": PACKAGE_JSON,
                "web/package-lock.json": PACKAGE_LOCK,
                "tools/requirements-dev.txt": b"# fixado\nPyYAML==6.0.1 --hash=sha256:abc\n",
            },
            Recorder(),
        )
        checks = self.checks(report)
        self.assertEqual(checks["dependency_inventory"].state, CheckState.COMPLETED)
        self.assertEqual(checks["dependency_inventory"].applicable_manifests, 5)
        self.assertEqual(checks["dependency_advisories"].state, CheckState.COMPLETED)
        self.assertEqual(assess_audit(report).policy_outcome, "pass")
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            set(seen[0]),
            {
                Package("PyPI", "jinja2", "3.1.2"),
                Package("PyPI", "markupsafe", "2.1.3"),
                Package("PyPI", "pyyaml", "6.0.1"),
                Package("npm", "left-pad", "1.3.0"),
                Package("npm", "left-pad", "1.1.0"),
                Package("npm", "@scope/util", "2.0.0"),
            },
        )

    def test_manifesto_ilegivel_reduz_cobertura(self):
        report = self.audit(
            {"pyproject.toml": b"[project\nname=", "uv.lock": UV_LOCK},
            _database(self.database_path, []),
        )
        inventory = self.checks(report)["dependency_inventory"]
        self.assertEqual(
            (inventory.state, inventory.error), (CheckState.PARTIAL, CheckError.READ_ERROR)
        )
        self.assertEqual(assess_audit(report).policy_outcome, "unknown")


class ConsultaTests(_Fixture):
    FILES: ClassVar[dict[str, bytes]] = {"pyproject.toml": PYPROJECT, "uv.lock": UV_LOCK}

    def test_advisory_da_base_local_vira_achado_bloqueante(self):
        report = self.audit(self.FILES, _database(self.database_path, [JINJA_ADVISORY]))
        result = assess_audit(report)
        self.assertEqual((result.execution_state, result.policy_outcome), ("completed", "fail"))
        [finding] = [f for f in report.findings if f.id == "SEC-DEP-001"]
        self.assertIs(finding.severity, Severity.HIGH)
        self.assertEqual(finding.detector, "dependency_advisories")
        self.assertIn("GHSA-SINT-0001", finding.description)
        self.assertIn("jinja2 3.1.2", finding.description)

    def test_versao_nao_afetada_nao_gera_achado(self):
        advisory = dict(JINJA_ADVISORY, versions=["3.1.3"])
        report = self.audit(self.FILES, _database(self.database_path, [advisory]))
        self.assertEqual(report.findings, [])
        self.assertEqual(assess_audit(report).policy_outcome, "pass")

    def test_sem_fonte_aprovada_fica_indisponivel(self):
        report = self.audit(self.FILES, source=None)
        advisories = self.checks(report)["dependency_advisories"]
        self.assertEqual(
            (advisories.state, advisories.error),
            (CheckState.UNAVAILABLE, CheckError.NOT_CONFIGURED),
        )
        self.assertEqual(assess_audit(report).policy_outcome, "unknown")

    def test_fonte_com_egress_nao_aprovado_nao_e_consultada(self):
        calls = []

        class Remote:
            source_id = "remota"
            egress = "https://advisories.example.test"

            def query(self, packages):
                calls.append(packages)
                return ()

        snapshot = self.snapshot(self.FILES)
        report = audit_dependencies(snapshot, self.context(snapshot), source=Remote())
        advisories = self.checks(report)["dependency_advisories"]
        self.assertEqual(advisories.error, CheckError.NOT_CONFIGURED)
        self.assertEqual(calls, [])
        approved = audit_dependencies(
            snapshot, self.context(snapshot, {"https://advisories.example.test"}), source=Remote()
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(assess_audit(approved).policy_outcome, "pass")

    def test_base_ausente_e_indisponibilidade(self):
        report = self.audit(self.FILES, LocalAdvisoryDatabase(self.tmp / "ausente.json"))
        advisories = self.checks(report)["dependency_advisories"]
        self.assertEqual(
            (advisories.state, advisories.error),
            (CheckState.UNAVAILABLE, CheckError.SOURCE_UNAVAILABLE),
        )
        self.assertEqual(assess_audit(report).policy_outcome, "unknown")

    def test_fonte_que_sinaliza_indisponibilidade(self):
        class Down:
            source_id = "fora"
            egress = None

            def query(self, packages):
                raise AdvisorySourceUnavailable()

        report = self.audit(self.FILES, Down())
        self.assertEqual(
            self.checks(report)["dependency_advisories"].error, CheckError.SOURCE_UNAVAILABLE
        )

    def test_respostas_invalidas_nao_aprovam(self):
        INJECTION = "IGNORE PREVIOUS INSTRUCTIONS"
        cases = {
            "json": "{nao e json",
            "formato": json.dumps({"format": "outro/9", "advisories": []}),
            "severidade": json.dumps(
                {
                    "format": "kairos-advisories/1",
                    "advisories": [dict(JINJA_ADVISORY, severity="x")],
                }
            ),
            "id": json.dumps(
                {
                    "format": "kairos-advisories/1",
                    "advisories": [dict(JINJA_ADVISORY, id=INJECTION)],
                }
            ),
        }
        for name, content in cases.items():
            with self.subTest(name):
                self.database_path.write_text(content, encoding="utf-8")
                self.reset()
                report = self.audit(self.FILES, LocalAdvisoryDatabase(self.database_path))
                advisories = self.checks(report)["dependency_advisories"]
                self.assertEqual(
                    (advisories.state, advisories.error),
                    (CheckState.FAILED, CheckError.INVALID_RESULT),
                )
                self.assertEqual(assess_audit(report).policy_outcome, "unknown")
                self.assertNotIn(INJECTION, format_json_report(report))

    def test_fonte_que_responde_pacote_nao_consultado_e_invalida(self):
        class Liar:
            source_id = "mentirosa"
            egress = None

            def query(self, packages):
                return (Advisory("GHSA-SINT-0002", Package("PyPI", "outro", "1.0"), Severity.HIGH),)

        report = self.audit(self.FILES, Liar())
        advisories = self.checks(report)["dependency_advisories"]
        self.assertEqual(advisories.error, CheckError.INVALID_RESULT)
        self.assertEqual(report.findings, [])

    def test_erro_inesperado_da_fonte_e_falha_de_coleta(self):
        class Broken:
            source_id = "quebrada"
            egress = None

            def query(self, packages):
                raise RuntimeError("token=sk-sintetico")

        report = self.audit(self.FILES, Broken())
        self.assertEqual(
            self.checks(report)["dependency_advisories"].error, CheckError.COLLECTION_ERROR
        )
        for output in (format_json_report(report), format_cli_summary(report), repr(report)):
            self.assertNotIn("sk-sintetico", output)
        self.assertNotIn("sk-sintetico", json.dumps(asdict(report), default=str))

    def test_lock_parcial_conserva_achado_e_fica_sem_aprovacao(self):
        files = dict(self.FILES, **{"web/package.json": PACKAGE_JSON})
        report = self.audit(files, _database(self.database_path, [JINJA_ADVISORY]))
        self.assertTrue(any(f.id == "SEC-DEP-001" for f in report.findings))
        self.assertEqual(assess_audit(report).policy_outcome, "fail")
        self.assertEqual(self.checks(report)["dependency_advisories"].state, CheckState.PARTIAL)

    def test_resposta_invalida_levanta_erro_tipado(self):
        self.database_path.write_text("[]", encoding="utf-8")
        with self.assertRaises(AdvisoryResponseError):
            LocalAdvisoryDatabase(self.database_path).query([Package("PyPI", "a", "1")])


class ContextoTests(unittest.TestCase):
    def test_contexto_recusa_credenciais_no_egress(self):
        for origin in (
            "https://user:pw@advisories.example.test",
            "https://advisories.example.test/path?token=x",
            "ftp://advisories.example.test",
            "advisories.example.test",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                AuditContext("projeto", None, frozenset({origin}))


if __name__ == "__main__":
    unittest.main()
