"""Forma persistida das provas de árvore: idêntica à anterior até o ledger declarar
suporte a `handle` (`PROOF_HANDLE_SCHEMA`), e recusada de forma limpa pelo código anterior depois."""

import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path

from test_skill_ledger_upgrade import PROVENANCE
from test_skill_publication_service import PublicationServiceFixture

from kairos_filesystem.contract import TreeCapture
from kairos_filesystem.descriptors import open_fd
from kairos_filesystem.tree import MAX_LIMITS, capture_tree
from kairos_state import connect
from kairos_state.migrations import migrate

OLD_SERIALIZER = r"""
import json, sys
from kairos_skills.publication_contract import draft_from_json, receipt_from_json, record_payload
out = []
for kind, payload in json.load(sys.stdin):
    parse = draft_from_json if kind == "draft" else receipt_from_json
    out.append(record_payload(parse(json.loads(payload))))
print(json.dumps(out))
"""


class PublicationPayloadTests(PublicationServiceFixture):
    def publish(self):
        self.start()
        result = self.service.publish(self.name, acquisition_id=self.receipt.acquisition_id)
        self.assertTrue(result.complete)
        self.live.close()

    def payloads(self):
        with closing(sqlite3.connect(self.home / "state.db")) as db:
            return [
                ("receipt", row[0])
                for row in db.execute("SELECT payload FROM skill_acquisition_receipts")
            ] + [
                ("draft", row[0])
                for row in db.execute("SELECT payload FROM skill_publication_operations")
            ]

    def test_ledger_before_handles_keeps_the_previous_payload_byte_for_byte(self):
        self.publish()
        payloads = self.payloads()
        self.assertEqual({kind for kind, _ in payloads}, {"receipt", "draft"})
        self.assertTrue(all('"handle"' not in payload for _, payload in payloads))
        self.assertTrue(PROVENANCE.is_file(), "execute scripts/prepare-skill-v18-client.sh")
        old = json.loads(PROVENANCE.read_text())["python"]
        result = subprocess.run(
            [old, "-I", "-c", OLD_SERIALIZER],
            input=json.dumps(payloads),
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        self.assertEqual(json.loads(result.stdout), [payload for _, payload in payloads])

    def test_ledger_with_handles_persists_and_reads_them_back(self):
        from kairos_state.skill_writer import PROOF_HANDLE_SCHEMA

        with closing(connect(self.home / "state.db")) as db:
            migrate(db)
        self.publish()
        draft = dict(self.payloads())["draft"]
        if '"handle"' not in draft:
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD2)")
        with closing(connect(self.home / "state.db")) as db:
            self.assertGreaterEqual(
                db.execute("SELECT version FROM schema_version").fetchone()[0],
                PROOF_HANDLE_SCHEMA,
            )
            from kairos_skills.catalog import catalog_home_id
            from kairos_state.repositories.skill_publications import SkillPublicationRepository

            repository = SkillPublicationRepository(db, home_id=catalog_home_id(self.home))
            (record,) = repository.history()
            self.assertIsNotNone(record.draft.staged_tree.entries[0].handle)


OLD_PLUGIN_READER = r"""
import json, os, sys
from kairos_filesystem.contract import FilesystemError
from kairos_plugins.removal_records import read_metadata
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
try:
    read_metadata(fd)
except FilesystemError as error:
    print(json.dumps({"refused": error.kind}))
else:
    print(json.dumps({"refused": None}))
"""


class PluginMetadataFormatTests(unittest.TestCase):
    """`metadata.json`: versão 1 idêntica à anterior; versão 2 só com handle."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tree = self.root / "plugin"
        tree.mkdir()
        (tree / "plugin.json").write_text("{}")
        with ExitStack() as stack:
            parent = open_fd(stack, str(self.root), os.O_RDONLY | os.O_DIRECTORY)
            self.capture = capture_tree(parent, "plugin", limits=MAX_LIMITS, include_contents=False)

    def roundtrip(self, capture, operation_id):
        from kairos_plugins.removal_records import read_metadata, write_metadata

        directory = self.root / operation_id
        directory.mkdir(mode=0o700)
        with ExitStack() as stack:
            fd = open_fd(stack, str(directory), os.O_RDONLY | os.O_DIRECTORY)
            write_metadata(fd, "plugin", operation_id, capture)
            stored = json.loads((directory / "metadata.json").read_text())
            return directory, stored, read_metadata(fd)[2]

    def old_reader(self, directory):
        self.assertTrue(PROVENANCE.is_file(), "execute scripts/prepare-skill-v18-client.sh")
        old = json.loads(PROVENANCE.read_text())["python"]
        result = subprocess.run(
            [old, "-I", "-c", OLD_PLUGIN_READER, str(directory)],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return json.loads(result.stdout)["refused"]

    def test_proof_without_handles_is_version_1_and_previous_client_reads_it(self):
        legacy = TreeCapture(
            tuple(replace(entry, handle=None) for entry in self.capture.entries), None
        )
        directory, stored, read = self.roundtrip(legacy, str(uuid.uuid4()))
        self.assertEqual(stored["version"], 1)
        self.assertTrue(all("handle" not in entry for entry in stored["entries"]))
        self.assertTrue(all(entry.handle is None for entry in read.entries))
        self.assertIsNone(self.old_reader(directory))

    def test_proof_with_handles_is_still_written_as_version_1(self):
        if self.capture.entries[0].handle is None:
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD2)")
        directory, stored, read = self.roundtrip(self.capture, str(uuid.uuid4()))
        self.assertEqual(stored["version"], 1)
        self.assertTrue(all("handle" not in entry for entry in stored["entries"]))
        self.assertTrue(all(entry.handle is None for entry in read.entries))
        self.assertIsNone(self.old_reader(directory))

    def stored_metadata(self, version, *, handles):
        """metadata.json escrito à mão: a versão 2 é a que esta branch chegou a gravar."""
        from kairos_filesystem.contract import entry_dict
        from kairos_plugins.removal_records import read_metadata

        operation_id = str(uuid.uuid4())
        directory = self.root / operation_id
        directory.mkdir(mode=0o700)
        entries = [entry_dict(entry, handles=handles) for entry in self.capture.entries]
        path = directory / "metadata.json"
        path.write_text(
            json.dumps(
                {
                    "version": version,
                    "operation_id": operation_id,
                    "name": "plugin",
                    "entries": entries,
                }
            )
        )
        path.chmod(0o600)
        with ExitStack() as stack:
            fd = open_fd(stack, str(directory), os.O_RDONLY | os.O_DIRECTORY)
            return read_metadata(fd)[2]

    def test_version_2_already_written_is_still_read(self):
        if self.capture.entries[0].handle is None:
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD2)")
        read = self.stored_metadata(2, handles=True)
        self.assertEqual(
            [entry.handle for entry in read.entries],
            [entry.handle for entry in self.capture.entries],
        )

    def test_version_1_with_handle_is_refused(self):
        from kairos_filesystem.contract import FilesystemError

        if self.capture.entries[0].handle is None:
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD2)")
        with self.assertRaises(FilesystemError) as caught:
            self.stored_metadata(1, handles=True)
        self.assertEqual(caught.exception.kind, "corrupt")


class RemovalManifestVersionTests(unittest.TestCase):
    """O repositório de remoções não grava `handle` num ledger abaixo de PROOF_HANDLE_SCHEMA.

    Os caminhos atuais migram antes de escrever; a guarda fica na fronteira de
    persistência para qualquer chamador que não migre.
    """

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.source = self.root / "source.md"

    def removal_manifests(self, target):
        from skill_mutation_fixtures import creation_text
        from skill_org_fixtures import personal_policy

        from kairos_domain.ownership import Actor
        from kairos_skills.catalog import catalog_home_id
        from kairos_skills.mutations import SkillMutationService
        from kairos_skills.removal_state import database_connection
        from kairos_state.repositories.skill_mutations import SkillMutationRepository

        self.source.write_text(creation_text())
        with database_connection(self.home, write=True) as connection:
            migrate(connection, target=target)
            repository = SkillMutationRepository(connection, home_id=catalog_home_id(self.home))
            service = SkillMutationService(
                self.home, repository, policy=personal_policy(self, self.home)
            )
            service.add(self.source, actor=Actor.USER_FOREGROUND)
            service.remove("revisar-docs", actor=Actor.USER_FOREGROUND, confirmed=True)
        with closing(sqlite3.connect(self.home / "state.db")) as db:
            self.assertEqual(db.execute("SELECT version FROM schema_version").fetchone()[0], target)
            return [
                row[0]
                for query in (
                    "SELECT proof_json FROM skill_tree_operations",
                    "SELECT manifest_json FROM skill_tree_snapshots",
                )
                for row in db.execute(query)
            ]

    def test_ledger_below_handles_gets_the_previous_manifest_format(self):
        from kairos_state.skill_writer import PROOF_HANDLE_SCHEMA

        manifests = self.removal_manifests(PROOF_HANDLE_SCHEMA - 1)
        self.assertEqual(len(manifests), 2)
        self.assertTrue(all('"handle"' not in value for value in manifests))

    def test_ledger_with_handles_records_them(self):
        from kairos_state.skill_writer import PROOF_HANDLE_SCHEMA

        manifests = self.removal_manifests(PROOF_HANDLE_SCHEMA)
        if not any('"handle"' in value for value in manifests):
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD2)")
        self.assertTrue(all('"handle"' in value for value in manifests))
