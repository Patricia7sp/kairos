"""A identidade da instalação distingue a árvore recriada que reusa o inode da raiz."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

SKILL = "---\nname: {name}\ndescription: Skill legada de teste.\n---\n# {body}\n"


class InstallationFixture(unittest.TestCase):
    """Helpers: home temporário, CLI atual e recriação no mesmo inode."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "home"
        self.target = self.home / "skills" / "legacy-a"

    def cli(self, *args):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "from kairos_cli.main import main; raise SystemExit(main())",
                *args,
            ],
            cwd=self.root,
            env={**os.environ, "KAIROS_HOME": str(self.home)},
            input="",
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )

    def ok(self, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if result.stdout.strip().startswith("{") else result.stdout

    def write(self, target, body):
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text(SKILL.format(name="legacy-a", body=body), encoding="utf-8")

    def recreate_on_same_inode(self, body):
        """Apaga a árvore e recria outra com o mesmo número de inode na raiz.

        O ext4 entrega o inode livre mais baixo; candidatos com outro número ficam
        ocupando o buraco até o alvo voltar. False se não houve reuso.
        """
        wanted = self.target.stat().st_ino
        shutil.rmtree(self.target)
        holders = []
        try:
            for index in range(400):
                self.write(self.target, body)
                if self.target.stat().st_ino == wanted:
                    return True
                holder = self.target.parent / f".ocupante-{index}"
                self.target.rename(holder)
                holders.append(holder)
            return False
        finally:
            for holder in holders:
                shutil.rmtree(holder)

    def adopted_then_replaced(self):
        """Adota, troca a árvore por outra no mesmo inode de raiz; None sem reuso."""
        self.write(self.target, "original")
        self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        if not self.handle_supported():
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        if not self.recreate_on_same_inode("substituta"):
            self.skipTest("o sistema de arquivos não reusou o inode; cenário não reproduzido")

    def handle_supported(self):
        from kairos_filesystem.descriptors import trusted_handle

        fd = os.open(self.target, os.O_PATH)
        try:
            return trusted_handle(fd) is not None
        finally:
            os.close(fd)


class InstallationIdentityTests(InstallationFixture):
    def test_replaced_tree_reusing_the_root_inode_is_not_the_adopted_installation(self):
        self.adopted_then_replaced()
        result = self.cli("skills", "remove", "legacy-a", "--yes", "--json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Origem não comprovada", result.stderr)
        self.assertIn("substituta", (self.target / "SKILL.md").read_text())
        self.ok("skills", "history")

    def test_readoption_of_a_replaced_tree_starts_a_new_installation(self):
        self.write(self.target, "original")
        if not self.handle_supported():
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        first = self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        self.ok("skills", "unadopt", "legacy-a", "--yes", "--json")
        if not self.recreate_on_same_inode("substituta"):
            self.skipTest("o sistema de arquivos não reusou o inode; cenário não reproduzido")
        second = self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        self.assertNotEqual(second["installation_id"], first["installation_id"])
        self.assertEqual(second["installation_id"], second["adoption_id"])

    def test_restored_installation_keeps_the_root_handle_of_its_proof(self):
        self.write(self.target, "original")
        if not self.handle_supported():
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        removed = self.ok("skills", "remove", "legacy-a", "--yes", "--json")
        self.ok("skills", "rollback", removed["operation_id"], "--json")
        if not self.recreate_on_same_inode("substituta"):
            self.skipTest("o sistema de arquivos não reusou o inode; cenário não reproduzido")
        result = self.cli("skills", "remove", "legacy-a", "--yes", "--json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Origem não comprovada", result.stderr)

    def test_readoption_of_the_same_tree_keeps_the_installation(self):
        self.write(self.target, "original")
        first = self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        self.ok("skills", "unadopt", "legacy-a", "--yes", "--json")
        second = self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        self.assertEqual(second["installation_id"], first["installation_id"])


class PublishedInstallationHandleTests(unittest.TestCase):
    def test_published_installation_carries_the_root_handle(self):
        from contextlib import closing

        from test_skill_publication_service import PublicationServiceFixture

        from kairos_skills.catalog import catalog_home_id
        from kairos_skills.publication_files import capture_source
        from kairos_state import connect
        from kairos_state.repositories.skill_mutations import SkillMutationRepository

        class Fixture(PublicationServiceFixture):
            def runTest(self):
                pass

        fixture = Fixture()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with closing(connect(fixture.home / "state.db")) as db:
            from kairos_state.migrations import migrate

            migrate(db)
        fixture.start()
        result = fixture.service.publish(
            fixture.name, acquisition_id=fixture.receipt.acquisition_id
        )
        self.assertTrue(result.complete)
        fixture.live.close()
        root = capture_source(fixture.target).entries[0]
        if root.handle is None:
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        with closing(connect(fixture.home / "state.db")) as db:
            repository = SkillMutationRepository(db, home_id=catalog_home_id(fixture.home))
            current = repository.current_installation(fixture.name)
        self.assertEqual((current.inode, current.root_handle), (root.inode, root.handle))


class InstallationProofPersistenceTests(unittest.TestCase):
    def test_root_handle_is_never_part_of_the_persisted_form(self):
        from dataclasses import asdict

        from kairos_domain.ownership import Provenance
        from kairos_filesystem.contract import persisted_dict_factory
        from kairos_skills.removal_contract import InstallationProof

        proof = InstallationProof(
            uuid.uuid4().hex, Provenance.USER, 1, 2, root_handle="0800000001000000" + "ab" * 8
        )
        stored = asdict(proof, dict_factory=persisted_dict_factory())
        self.assertNotIn("root_handle", stored)
        self.assertEqual(InstallationProof(**stored), proof)
        self.assertIsNone(InstallationProof(**stored).root_handle)


class PreviousClientTests(InstallationFixture):
    """Atualização e reversão com o cliente real da main do FD-2 (schema 20)."""

    def setUp(self):
        super().setUp()
        provenance = Path(__file__).resolve().parents[1] / (
            ".superpowers/test-fixtures/skill-client-v20/provenance.json"
        )
        self.assertTrue(
            provenance.is_file(), "Fixture v20 ausente: execute scripts/prepare-skill-v20-client.sh"
        )
        self.old_python = json.loads(provenance.read_text())["python"]

    def old(self, *args):
        return subprocess.run(
            [
                self.old_python,
                "-I",
                "-c",
                "from kairos_cli.main import main; raise SystemExit(main())",
                *args,
            ],
            cwd=self.root,
            env={**os.environ, "KAIROS_HOME": str(self.home)},
            input="",
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )

    def test_upgrade_keeps_a_ledger_written_by_the_previous_client(self):
        self.write(self.target, "original")
        self.write(self.home / "skills" / "legacy-b", "outra")
        for args in (("skills", "adopt", "legacy-a", "--yes", "--json"),):
            self.assertEqual(self.old(*args).returncode, 0)
        removed = json.loads(self.old("skills", "remove", "legacy-a", "--yes", "--json").stdout)
        self.ok("skills", "rollback", removed["operation_id"], "--json")
        self.ok("skills", "adopt", "legacy-b", "--yes", "--json")
        self.ok("skills", "remove", "legacy-b", "--yes", "--json")
        self.ok("skills", "history")

    def test_previous_client_refuses_a_ledger_with_a_new_root_on_a_reused_inode(self):
        self.write(self.target, "original")
        if not self.handle_supported():
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        self.ok("skills", "unadopt", "legacy-a", "--yes", "--json")
        if not self.recreate_on_same_inode("substituta"):
            self.skipTest("o sistema de arquivos não reusou o inode; cenário não reproduzido")
        self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        before = (self.home / "state.db").read_bytes()
        for args in (("skills", "history"), ("skills", "unadopt", "legacy-a", "--yes", "--json")):
            with self.subTest(args=args):
                result = self.old(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("incoerente", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual((self.home / "state.db").read_bytes(), before)
