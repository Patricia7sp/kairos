"""A prova de uma árvore distingue o inode físico, não só o número de inode."""

import os
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from kairos_filesystem.contract import TreeCapture, TreeEntry
from kairos_filesystem.descriptors import open_fd
from kairos_filesystem.tree import MAX_LIMITS, capture_tree


def entry(handle):
    return TreeEntry("", "directory", 0o700, 0, None, 1, 2, 3, handle)


class TreeEntryIdentityTests(unittest.TestCase):
    def test_reused_inode_number_with_another_handle_is_another_entry(self):
        self.assertNotEqual(
            entry("08000000010000000200000011111111"), entry("08000000010000000200000022222222")
        )

    def test_legacy_proof_without_handle_keeps_matching_on_device_and_inode(self):
        current = entry("08000000010000000200000011111111")
        self.assertEqual(entry(None), current)
        self.assertEqual(current, entry(None))
        self.assertEqual(hash(entry(None)), hash(current))
        self.assertNotEqual(replace(entry(None), inode=9), current)


class RecreatedTreeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def capture(self):
        with ExitStack() as stack:
            parent = open_fd(stack, str(self.root), os.O_RDONLY | os.O_DIRECTORY)
            return capture_tree(parent, "arvore", limits=MAX_LIMITS, include_contents=False)

    def build(self):
        tree = self.root / "arvore"
        (tree / "sub").mkdir(parents=True)
        (tree / "SKILL.md").write_bytes(b"conteudo")
        (tree / "sub" / "dado.bin").write_bytes(b"\x00\x01")

    def test_recreated_tree_reusing_inode_numbers_is_another_capture(self):
        reused = 0
        for _attempt in range(10):
            self.build()
            proof = self.capture()
            shutil.rmtree(self.root / "arvore")
            self.build()
            current = self.capture()
            numbers = [(item.device, item.inode) for item in proof.entries]
            if numbers != [(item.device, item.inode) for item in current.entries]:
                shutil.rmtree(self.root / "arvore")
                continue
            reused += 1
            if proof.entries[0].handle is None:
                self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
            self.assertNotEqual(current.entries, proof.entries)
            shutil.rmtree(self.root / "arvore")
        if not reused:
            self.skipTest("o sistema de arquivos não reusou os inodes; cenário não reproduzido")


class RecreatedTreeConsumerTests(unittest.TestCase):
    """Consumidores da prova recusam a árvore recriada que reusa os números de inode."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.home / "skills" / "exemplo"

    def build(self):
        (self.target / "sub").mkdir(parents=True)
        (self.target / "SKILL.md").write_bytes(b"conteudo")
        (self.target / "sub" / "dado.bin").write_bytes(b"\x00\x01")

    def recreated(self, capture):
        """Prova da árvore, recriada no mesmo lugar; None se nenhum inode foi reusado."""
        self.build()
        proof = capture()
        if proof.entries[0].handle is None:
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")
        shutil.rmtree(self.target)
        self.build()
        current = capture()
        if [(e.device, e.inode) for e in current.entries] != [
            (e.device, e.inode) for e in proof.entries
        ]:
            shutil.rmtree(self.target)
            return None
        return proof

    def attempts(self, capture, check):
        reused = 0
        for _attempt in range(10):
            proof = self.recreated(capture)
            if proof is not None:
                reused += 1
                check(proof)
                shutil.rmtree(self.target)
        if not reused:
            self.skipTest("o sistema de arquivos não reusou os inodes; cenário não reproduzido")

    def test_publication_observation_refuses_recreated_tree(self):
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_skills.publication_files import capture_source, observe_publication_trees

        def check(proof):
            with (
                self.assertRaises(SkillMutationError) as caught,
                observe_publication_trees([(self.target, replace(proof, contents=None))]),
            ):
                pass
            self.assertEqual(caught.exception.kind, "conflict")

        self.attempts(lambda: capture_source(self.target), check)

    def test_identification_fallback_sees_recreated_installation_as_changed(self):
        from unittest.mock import patch

        from kairos_skills import identification
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_skills.publication_files import capture_source

        def check(proof):
            with patch.object(
                identification,
                "read_installation_capture",
                side_effect=SkillMutationError("io", "falha"),
            ):
                self.assertTrue(
                    identification._installation_changed_after_io(self.home, "exemplo", proof)
                )

        self.attempts(lambda: capture_source(self.target), check)

    def test_backup_root_identity_distinguishes_recreated_root(self):
        from kairos_skills.publication_backup import _same_root
        from kairos_skills.publication_files import capture_source

        def check(proof):
            current = capture_source(self.target)
            self.assertFalse(_same_root(current, proof))
            self.assertTrue(_same_root(current, current))

        self.attempts(lambda: capture_source(self.target), check)


class SameInodeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "arvore").mkdir()
        (self.root / "arvore" / "SKILL.md").write_bytes(b"x")
        self.fd = os.open(self.root / "arvore", os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)
        value = os.fstat(self.fd)
        self.value = value
        self.base = TreeEntry("", "directory", 0o700, 0, None, value.st_dev, value.st_ino, 1)

    def test_proof_with_handle_against_descriptor_without_one_is_different(self):
        from unittest.mock import patch

        from kairos_filesystem import tree

        proven = replace(self.base, handle="0800000001000000" + "00" * 8)
        with patch.object(tree, "entry_handle", return_value=None):
            self.assertFalse(tree.same_inode(self.fd, self.value, proven))

    def test_legacy_proof_without_handle_still_matches(self):
        from kairos_filesystem.tree import same_inode

        self.assertTrue(same_inode(self.fd, self.value, self.base))


def forged(proof, index=0):
    """Mesma prova com o handle de uma entrada trocado: mesmo (dev, ino), outro inode."""
    entries = list(proof.entries)
    handle = entries[index].handle
    entries[index] = replace(
        entries[index], handle=handle[:-2] + ("00" if handle[-2:] != "00" else "01")
    )
    return replace(proof, entries=tuple(entries))


class HandleValidationTests(unittest.TestCase):
    def test_only_hex_handles_with_header_are_valid(self):
        from kairos_filesystem.contract import valid_handle

        self.assertTrue(valid_handle(None))
        self.assertTrue(valid_handle("08000000" + "01000000" + "ab" * 8))
        for value in ("", "zz" * 9, "ab" * 8, "abc" * 7, "ab" * 137, 1234, b"ab" * 9, "AB" * 9):
            with self.subTest(value=value):
                self.assertFalse(valid_handle(value))

    def test_captures_with_invalid_handles_are_refused(self):
        from kairos_filesystem.contract import FilesystemError
        from kairos_filesystem.tree import validate_capture
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_skills.removal_contract import validate_capture as validate_skill_capture

        capture = TreeCapture(
            (
                TreeEntry("", "directory", 0o700, 0, None, 1, 2, 3, "nao-hex"),
                TreeEntry("SKILL.md", "file", 0o600, 0, "0" * 64, 1, 3, 3),
            ),
            None,
        )
        with self.assertRaises(FilesystemError):
            validate_capture(capture)
        with self.assertRaises(SkillMutationError):
            validate_skill_capture(capture)


class HandleComparatorTests(unittest.TestCase):
    """Cada comparador por descritor recusa o mesmo (dev, ino) com outro handle."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.root / "skills" / "exemplo"
        (self.target / "sub").mkdir(parents=True)
        (self.target / "SKILL.md").write_bytes(b"conteudo")
        (self.target / "sub" / "dado.bin").write_bytes(b"\x00\x01")
        from kairos_skills.publication_files import capture_source

        self.proof = replace(capture_source(self.target), contents=None)
        if self.proof.entries[0].handle is None:
            self.skipTest("sistema de arquivos sem geração de inode confiável (ver D-FS.FD1)")

    def index(self, path):
        return [entry.path for entry in self.proof.entries].index(path)

    def test_file_read_in_capture_compares_the_handle(self):
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_skills.removal_io import read_skill_file

        entry = forged(self.proof, self.index("SKILL.md")).entries[self.index("SKILL.md")]
        with ExitStack() as stack:
            parent = open_fd(stack, str(self.target), os.O_RDONLY | os.O_DIRECTORY)
            with self.assertRaises(SkillMutationError):
                read_skill_file(parent, "SKILL.md", entry.size, identity=entry)

    def test_capture_root_and_directories_compare_the_handle(self):
        from unittest.mock import patch

        from kairos_skills import removal_io
        from kairos_skills.mutation_contract import SkillMutationError

        for path in ("", "sub"):
            with self.subTest(path=path):
                fake = forged(self.proof, self.index(path))
                with (
                    patch.object(removal_io, "capture_tree", return_value=fake),
                    ExitStack() as stack,
                ):
                    parent = open_fd(stack, str(self.target.parent), os.O_RDONLY | os.O_DIRECTORY)
                    with self.assertRaises(SkillMutationError):
                        removal_io.capture_skill(parent, "exemplo")

    def test_publication_observation_compares_the_handle(self):
        from unittest.mock import patch

        from kairos_skills import publication_files
        from kairos_skills.mutation_contract import SkillMutationError

        for path in ("", "SKILL.md"):
            with self.subTest(path=path):
                fake = forged(self.proof, self.index(path))
                with (
                    patch.object(publication_files, "capture_source", return_value=fake),
                    self.assertRaises(SkillMutationError),
                    publication_files.observe_publication_trees([(self.target, fake)]),
                ):
                    pass

    def test_source_observation_compares_the_handle(self):
        from unittest.mock import patch

        from kairos_skills import publication_sources
        from kairos_skills.mutation_contract import SkillMutationError
        from kairos_skills.org_policy import observe_org_policy
        from kairos_skills.org_policy_contract import OrgPolicyContext

        home = self.root / "home"
        home.mkdir(mode=0o700)
        bundle = self.root / "skills"
        with (
            observe_org_policy(OrgPolicyContext("none", None), home) as policy,
            patch.object(publication_sources, "trusted_bundle_root", return_value=bundle),
            publication_sources.observe_bundled_source(home, policy=policy) as context,
        ):
            for path in ("", "SKILL.md"):
                with self.subTest(path=path):
                    fake = forged(self.proof, self.index(path))
                    with (
                        patch.object(publication_sources, "capture_source", return_value=fake),
                        self.assertRaises(SkillMutationError),
                    ):
                        context._track_source(self.target, fake)
