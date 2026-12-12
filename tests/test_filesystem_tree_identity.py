"""A prova de uma árvore distingue o inode físico, não só o número de inode."""

import os
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from kairos_filesystem.contract import TreeEntry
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
