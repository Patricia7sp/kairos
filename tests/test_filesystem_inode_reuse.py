"""O helper de reuso falha (não pula) onde o sistema de arquivos reusa inodes."""

import tempfile
import unittest
from pathlib import Path

import inode_reuse


class Probe:
    """Alvo mínimo de run_with_reuse: registra fail/skipTest como exceções."""

    def id(self):
        return "probe"

    def fail(self, message):
        raise AssertionError(message)

    def skipTest(self, reason):
        raise unittest.SkipTest(reason)


class RunWithReuseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.kind = inode_reuse.filesystem_type(self.root)

    def test_unreproduced_reuse_fails_where_inodes_are_reused(self):
        homes = []

        def never():
            raise inode_reuse.NoReuse

        if self.kind in inode_reuse.REUSING:
            with self.assertRaises(AssertionError) as caught:
                inode_reuse.run_with_reuse(
                    Probe(), never, fresh_home=lambda: homes.append(1), root=self.root
                )
            self.assertEqual(len(homes), inode_reuse.HOMES)
            self.assertIn("não reproduziu", str(caught.exception))
        elif self.kind in inode_reuse.NOT_REUSING:
            with self.assertRaises(unittest.SkipTest):
                inode_reuse.run_with_reuse(
                    Probe(), never, fresh_home=lambda: homes.append(1), root=self.root
                )
            self.assertEqual(homes, [])
        else:
            self.skipTest(f"sistema de arquivos 0x{self.kind or 0:x} fora das duas listas")

    def test_reuse_on_a_later_home_passes(self):
        calls = []

        def second_time():
            calls.append(1)
            if len(calls) < 2:
                raise inode_reuse.NoReuse

        if self.kind not in inode_reuse.REUSING:
            self.skipTest("só se aplica onde inodes são reusados")
        inode_reuse.run_with_reuse(Probe(), second_time, fresh_home=lambda: None, root=self.root)
        self.assertEqual(len(calls), 2)

    def test_recreation_returns_the_same_inode(self):
        if self.kind not in inode_reuse.REUSING:
            self.skipTest("só se aplica onde inodes são reusados")
        target = self.root / "arvore"
        target.mkdir()
        before = target.stat().st_ino
        inode_reuse.recreate_on_same_inode(target, lambda path: path.mkdir())
        self.assertEqual(target.stat().st_ino, before)
        self.assertEqual([p.name for p in self.root.iterdir()], ["arvore"])
