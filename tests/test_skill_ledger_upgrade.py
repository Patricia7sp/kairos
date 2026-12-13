"""Atualização e reversão do ledger de skills entre o cliente anterior às provas com
handle (schema 18, `a453098`) e o atual, com dados gravados pelo código real da base."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PROVENANCE = REPO / ".superpowers/test-fixtures/skill-client-v18/provenance.json"
SKILL = "---\nname: {name}\ndescription: Skill legada de teste.\n---\n# Corpo\n"


class LedgerUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(
            PROVENANCE.is_file(), "Fixture v18 ausente: execute scripts/prepare-skill-v18-client.sh"
        )
        provenance = json.loads(PROVENANCE.read_text())
        self.assertEqual(provenance["revision"], "a453098caa62889047a963769c4bb49e93f439ee")
        self.assertEqual(
            hashlib.sha256(Path(provenance["wheel"]).read_bytes()).hexdigest(),
            provenance["sha256"],
        )
        self.old_python = provenance["python"]
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "home"

    def legacy(self, name, home=None):
        target = (home or self.home) / "skills" / name
        (target / "references").mkdir(parents=True)
        (target / "SKILL.md").write_text(SKILL.format(name=name), encoding="utf-8")
        (target / "references" / "dado.bin").write_bytes(b"\x00\x01\x02")
        return target

    def run_cli(self, python, *args, home=None):
        return subprocess.run(
            [
                python,
                "-I",
                "-c",
                "from kairos_cli.main import main; raise SystemExit(main())",
                *args,
            ],
            cwd=self.root,
            env={**os.environ, "KAIROS_HOME": str(home or self.home)},
            input="",
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )

    def old(self, *args, home=None):
        return self.run_cli(self.old_python, *args, home=home)

    def new(self, *args, home=None):
        return self.run_cli(sys.executable, *args, home=home)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def old_history(self, home=None):
        """adopt + remove de `legacy-a` pelo cliente anterior; devolve o ID da remoção."""
        self.legacy("legacy-a", home)
        self.legacy("legacy-b", home)
        self.ok(self.old("skills", "adopt", "legacy-a", "--yes", "--json", home=home))
        return self.ok(self.old("skills", "remove", "legacy-a", "--yes", "--json", home=home))[
            "operation_id"
        ]

    def manifests(self, home=None):
        with closing(sqlite3.connect((home or self.home) / "state.db")) as db:
            return [
                row[0]
                for query in (
                    "SELECT manifest_json FROM skill_tree_snapshots",
                    "SELECT proof_json FROM skill_tree_operations",
                )
                for row in db.execute(query)
            ]

    def schema_version(self, home=None):
        with closing(sqlite3.connect((home or self.home) / "state.db")) as db:
            return db.execute("SELECT version FROM schema_version").fetchone()[0]

    def test_manifest_written_by_previous_client_is_read(self):
        from kairos_state.repositories.skill_removals import _manifest

        self.old_history()
        manifests = self.manifests()
        self.assertTrue(manifests)
        for value in manifests:
            self.assertNotIn('"handle"', value)
            capture = _manifest(value)
            self.assertTrue(all(entry.handle is None for entry in capture.entries))

    def test_upgrade_keeps_previous_ledger_usable(self):
        operation = self.old_history()
        self.ok(self.new("skills", "rollback", operation, "--json"))
        self.assertTrue((self.home / "skills" / "legacy-a").is_dir())
        self.ok(self.new("skills", "adopt", "legacy-b", "--yes", "--json"))
        self.ok(self.new("skills", "remove", "legacy-b", "--yes", "--json"))
        self.assertFalse((self.home / "skills" / "legacy-b").exists())

    def test_previous_client_refuses_upgraded_ledger_cleanly(self):
        operation = self.old_history()
        self.ok(self.new("skills", "rollback", operation, "--json"))
        from kairos_state.skill_writer import PROOF_HANDLE_SCHEMA

        self.assertGreaterEqual(self.schema_version(), PROOF_HANDLE_SCHEMA)
        self.assertTrue(any('"handle"' in value for value in self.manifests()))
        before = (self.home / "state.db").read_bytes()
        for args in (
            ("skills", "remove", "legacy-a", "--yes", "--json"),
            ("skills", "adopt", "legacy-b", "--yes", "--json"),
        ):
            with self.subTest(args=args):
                result = self.old(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual((self.home / "state.db").read_bytes(), before)
        self.assertTrue((self.home / "skills" / "legacy-a").is_dir())

    def test_previous_client_still_removes_plugins_after_upgrade(self):
        """A remoção de plugins não passa pelo banco: o registro dela fica no formato v1."""
        for name in ("p-um", "p-dois"):
            plugin = self.home / "plugins" / name
            plugin.mkdir(parents=True)
            (plugin / "plugin.py").write_text("VALOR = 1\n")
        self.ok(self.new("--json", "plugins", "remove", "p-um", "--yes"))
        records = list((self.home / ".plugins-retired").glob("*/metadata.json"))
        self.assertEqual(len(records), 1)
        self.assertEqual(json.loads(records[0].read_text())["version"], 1)
        result = self.old("--json", "plugins", "remove", "p-dois", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / "plugins" / "p-dois").exists())

    def test_backup_from_previous_client_restores_into_current(self):
        import shutil

        operation = self.old_history()
        archive = Path(self.ok(self.old("--json", "backup"))["archive"])
        self.addCleanup(archive.unlink, missing_ok=True)
        for entry in self.home.iterdir():
            shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
        from test_skill_adoption_backup import _extract_public_archive

        _extract_public_archive(archive, self.home)
        self.assertEqual(self.schema_version(), 18)
        self.assertTrue(all('"handle"' not in value for value in self.manifests()))
        self.ok(self.new("skills", "adopt", "legacy-b", "--yes", "--json"))
        self.ok(self.new("skills", "remove", "legacy-b", "--yes", "--json"))
        restored = self.new("skills", "rollback", operation, "--json")
        self.assertNotIn("incoerente", restored.stderr)
        self.assertNotIn("Traceback", restored.stderr)


if __name__ == "__main__":
    unittest.main()


class FutureLedgerTests(unittest.TestCase):
    """O lado atual também confere a versão antes de ler as provas."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "home"
        target = self.home / "skills" / "legacy-a"
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text(SKILL.format(name="legacy-a"), encoding="utf-8")

    def cli(self, *args):
        return LedgerUpgradeTests.run_cli(self, sys.executable, *args)

    def test_ledger_from_a_newer_client_is_refused_by_version(self):
        from kairos_state.schema import SCHEMA_VERSION

        for args in (
            ("skills", "adopt", "legacy-a", "--yes", "--json"),
            ("skills", "remove", "legacy-a", "--yes", "--json"),
        ):
            self.assertEqual(self.cli(*args).returncode, 0)
        with closing(sqlite3.connect(self.home / "state.db")) as db:
            db.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION + 1,))
            db.commit()
        before = (self.home / "state.db").read_bytes()
        for args in (
            ("skills", "history"),
            ("--json", "skills", "history"),
            ("skills", "adopt", "legacy-a", "--yes", "--json"),
        ):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("versão mais nova", result.stderr)
                self.assertNotIn("incoerente", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual((self.home / "state.db").read_bytes(), before)

    def test_repository_read_with_own_connection_refuses_by_version(self):
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_skills.removal_state import read_skill_repository
        from kairos_state import connect
        from kairos_state.migrations import migrate
        from kairos_state.schema import SCHEMA_VERSION

        self.home.mkdir(exist_ok=True)
        with closing(connect(self.home / "state.db")) as db:
            migrate(db)
            db.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION + 1,))
            db.commit()
            with self.assertRaises(SkillMutationError) as caught:
                read_skill_repository(db, self.home)
        self.assertEqual(caught.exception.reason, "ledger_version")
        self.assertIn("versão mais nova", str(caught.exception))

    def mark_version(self, value):
        for args in (
            ("skills", "adopt", "legacy-a", "--yes", "--json"),
            ("skills", "remove", "legacy-a", "--yes", "--json"),
        ):
            self.assertEqual(self.cli(*args).returncode, 0)
        with closing(sqlite3.connect(self.home / "state.db")) as db:
            db.execute("UPDATE schema_version SET version=?", (value,))
            db.commit()
        return (self.home / "state.db").read_bytes()

    def test_textual_schema_version_is_refused_by_version_without_traceback(self):
        before = self.mark_version("vinte")
        for args in (
            ("skills", "history"),
            ("skills", "remove", "legacy-a", "--yes", "--json"),
            ("skills", "adopt", "legacy-a", "--yes", "--json"),
        ):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Versão do ledger inválida", result.stderr)
                self.assertNotIn("ValueError", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual((self.home / "state.db").read_bytes(), before)

    def test_backup_of_a_newer_ledger_journals_ledger_version(self):
        from kairos_observability.service_events import read_service_events
        from kairos_state.schema import SCHEMA_VERSION

        self.mark_version(SCHEMA_VERSION + 1)
        result = LedgerUpgradeTests.run_cli(self, sys.executable, "backup", home=self.home)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("não foi possível atestar os artefatos de publicação", result.stderr)
        events = read_service_events(self.home, service="backup")["events"]
        self.assertEqual(
            [(event["meta"]["stage"], event["meta"]["check"]) for event in events],
            [("database", "ledger_version")],
        )

    def test_require_known_schema_only_decides_readable_versions(self):
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_state.schema import SCHEMA_VERSION
        from kairos_state.skill_writer import require_known_schema

        path = self.root / "probe.db"
        cases = (
            (SCHEMA_VERSION, None),
            (SCHEMA_VERSION + 1, "ledger_version"),
            ("x", "ledger_version"),
        )
        for value, reason in cases:
            with self.subTest(value=value):
                path.unlink(missing_ok=True)
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TABLE schema_version(version INTEGER)")
                    db.execute("INSERT INTO schema_version VALUES (?)", (value,))
                    db.commit()
                    if reason is None:
                        self.assertIsNone(require_known_schema(db))
                    else:
                        with self.assertRaises(SkillMutationError) as caught:
                            require_known_schema(db)
                        self.assertEqual(caught.exception.reason, reason)
        path.write_bytes(b"isto nao e um banco sqlite\n")
        with closing(sqlite3.connect(path)) as db:
            self.assertIsNone(require_known_schema(db))
