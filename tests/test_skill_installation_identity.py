"""A identidade da instalação distingue a árvore recriada que reusa o inode da raiz."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from inode_reuse import recreate_on_same_inode, run_with_reuse

SKILL = "---\nname: {name}\ndescription: Skill legada de teste.\n---\n# {body}\n"


class InstallationFixture(unittest.TestCase):
    """Helpers: home temporário, CLI atual e recriação no mesmo inode."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.homes = 0
        self.fresh_home()

    def fresh_home(self):
        """Home novo: o anterior fica para o tempdir apagar."""
        self.homes += 1
        self.home = self.root / f"home-{self.homes}"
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

    def recreate_on_same_inode(self, body, *, birthplace=None):
        """Troca a árvore por outra com o mesmo número de inode na raiz (ou NoReuse)."""
        recreate_on_same_inode(
            self.target, lambda target: self.write(target, body), birthplace=birthplace
        )

    def with_reuse(self, scenario):
        """Roda `scenario` até reproduzir o reuso; falha onde o FS reusa e não reproduziu."""
        if not self.handle_supported():
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        run_with_reuse(self, scenario, fresh_home=self.fresh_home, root=self.root)

    def handle_supported(self):
        from kairos_filesystem.descriptors import trusted_handle

        fd = os.open(self.root, os.O_PATH)
        try:
            return trusted_handle(fd) is not None
        finally:
            os.close(fd)


class InstallationIdentityTests(InstallationFixture):
    def test_replaced_tree_reusing_the_root_inode_is_not_the_adopted_installation(self):
        def scenario():
            self.write(self.target, "original")
            self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
            self.recreate_on_same_inode("substituta")
            result = self.cli("skills", "remove", "legacy-a", "--yes", "--json")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Origem não comprovada", result.stderr)
            self.assertIn("substituta", (self.target / "SKILL.md").read_text())
            self.ok("skills", "history")

        self.with_reuse(scenario)

    def test_readoption_of_a_replaced_tree_starts_a_new_installation(self):
        def scenario():
            self.write(self.target, "original")
            first = self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
            self.ok("skills", "unadopt", "legacy-a", "--yes", "--json")
            self.recreate_on_same_inode("substituta")
            second = self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
            self.assertNotEqual(second["installation_id"], first["installation_id"])
            self.assertEqual(second["installation_id"], second["adoption_id"])

        self.with_reuse(scenario)

    def test_restored_installation_keeps_the_root_handle_of_its_proof(self):
        """Asserção direta, sem depender do alocador: a raiz restaurada nasce no
        staging, e a escolha de grupo do ext4 ali varia com a ocupação do disco (no
        runner do CI o reuso não reproduzia). O efeito do handle sobre a remoção já
        é exercitado de ponta a ponta pelos outros cenários."""
        from contextlib import closing

        from kairos_skills.catalog import catalog_home_id
        from kairos_skills.publication_files import capture_source
        from kairos_state import connect
        from kairos_state.repositories.skill_mutations import SkillMutationRepository

        self.write(self.target, "original")
        if not self.handle_supported():
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
        removed = self.ok("skills", "remove", "legacy-a", "--yes", "--json")
        self.ok("skills", "rollback", removed["operation_id"], "--json")
        root = capture_source(self.target).entries[0]
        with closing(connect(self.home / "state.db")) as db:
            repository = SkillMutationRepository(db, home_id=catalog_home_id(self.home))
            current = repository.current_installation("legacy-a")
        self.assertEqual((current.inode, current.root_handle), (root.inode, root.handle))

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
        def scenario():
            self.write(self.target, "original")
            self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
            self.ok("skills", "unadopt", "legacy-a", "--yes", "--json")
            self.recreate_on_same_inode("substituta")
            self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
            before = (self.home / "state.db").read_bytes()
            for args in (
                ("skills", "history"),
                ("skills", "unadopt", "legacy-a", "--yes", "--json"),
            ):
                with self.subTest(args=args):
                    result = self.old(*args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("incoerente", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
            self.assertEqual((self.home / "state.db").read_bytes(), before)

        self.with_reuse(scenario)


class PreHandleInstallationTests(InstallationFixture):
    """Instalação adotada antes do schema 20 (prova sem handle): unadopt + adopt a
    restabelece com handle, e a árvore recriada no mesmo inode deixa de herdá-la."""

    def setUp(self):
        super().setUp()
        provenance = Path(__file__).resolve().parents[1] / (
            ".superpowers/test-fixtures/skill-client-v18/provenance.json"
        )
        self.assertTrue(
            provenance.is_file(), "Fixture v18 ausente: execute scripts/prepare-skill-v18-client.sh"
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

    def test_unadopt_and_adopt_reestablish_the_installation_with_a_handle(self):
        def scenario():
            self.write(self.target, "original")
            adopted = self.old("skills", "adopt", "legacy-a", "--yes", "--json")
            self.assertEqual(adopted.returncode, 0, adopted.stderr)
            first = json.loads(adopted.stdout)
            self.ok("skills", "unadopt", "legacy-a", "--yes", "--json")
            again = self.ok("skills", "adopt", "legacy-a", "--yes", "--json")
            self.assertEqual(again["installation_id"], first["installation_id"])
            self.recreate_on_same_inode("substituta")
            result = self.cli("skills", "remove", "legacy-a", "--yes", "--json")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Origem não comprovada", result.stderr)

        self.with_reuse(scenario)
