"""Cadeias de diretórios: orçamento fixo de descritores e prova de caminho preservada."""

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from kairos_filesystem.contract import FilesystemError
from kairos_filesystem.descriptors import check_chain, open_directory, open_existing_directory


def open_descriptors():
    return len(os.listdir("/proc/self/fd"))


class DirectoryChainTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.deep = self.root.joinpath(*(f"c{depth:02}" for depth in range(24)))
        self.deep.mkdir(parents=True)

    def test_open_directory_retains_one_descriptor_at_any_depth(self):
        for path in (self.root, self.deep):
            with self.subTest(depth=len(path.parts)), ExitStack() as stack:
                before = open_descriptors()
                fd, chain = open_directory(stack, path)
                self.assertEqual(open_descriptors() - before, 1)
                check_chain(chain)
                self.assertEqual(open_descriptors() - before, 1)
                self.assertEqual(os.fstat(fd).st_ino, path.stat().st_ino)

    def test_created_path_also_retains_one_descriptor(self):
        target = self.deep / "novo" / "mais-novo"
        with ExitStack() as stack:
            before = open_descriptors()
            fd, chain = open_directory(stack, target, create=True)
            self.assertEqual(open_descriptors() - before, 1)
            check_chain(chain)
            self.assertEqual(os.fstat(fd).st_ino, target.stat().st_ino)

    def test_replaced_ancestor_is_refused(self):
        ancestor = self.root / "c00"
        with ExitStack() as stack:
            _fd, chain = open_directory(stack, self.deep)
            ancestor.rename(self.root / "movido")
            ancestor.mkdir()
            with self.assertRaises((FilesystemError, FileNotFoundError)):
                check_chain(chain)

    def test_recreated_ancestor_reusing_the_inode_is_refused(self):
        # Mover o final para fora, apagar o pai, recriá-lo e devolver o final: em ext4
        # o pai novo costuma herdar o inode liberado; (dev, ino) sozinho não distingue.
        parent, leaf = self.deep.parent, self.deep
        refused = reused = 0
        for _attempt in range(10):
            with ExitStack() as stack:
                _fd, chain = open_directory(stack, leaf)
                before = parent.stat().st_ino
                outside = self.root / "fora"
                leaf.rename(outside)
                parent.rmdir()
                parent.mkdir()
                outside.rename(leaf)
                if parent.stat().st_ino != before:
                    continue
                reused += 1
                try:
                    check_chain(chain)
                except FilesystemError as error:
                    self.assertEqual(error.kind, "conflict")
                    refused += 1
        if not reused:
            self.skipTest(
                "o sistema de arquivos do TMPDIR não reusou o inode (ex.: tmpfs); "
                "cenário de reuso não reproduzido"
            )
        self.assertEqual(refused, reused)

    def test_ancestor_swapped_for_symlink_to_same_tree_is_refused(self):
        ancestor = self.deep.parents[5]
        with ExitStack() as stack:
            _fd, chain = open_directory(stack, self.deep)
            moved = self.root / "real"
            ancestor.rename(moved)
            ancestor.symlink_to(moved)
            self.assertTrue(self.deep.is_dir())
            with self.assertRaises(FilesystemError) as caught:
                check_chain(chain)
            self.assertEqual(caught.exception.kind, "conflict")

    def test_symlink_component_is_refused_on_open(self):
        link = self.root / "atalho"
        link.symlink_to(self.deep)
        with ExitStack() as stack, self.assertRaises(OSError):
            open_directory(stack, link / "x", create=True)
        self.assertFalse((self.deep / "x").exists())

    def test_existing_prefix_stops_at_first_missing_component(self):
        with ExitStack() as stack:
            before = open_descriptors()
            link = open_existing_directory(stack, self.deep / "ausente" / "mais")
            self.assertEqual(open_descriptors() - before, 1)
            self.assertEqual(link.parts, self.deep.parts[1:])
            check_chain([link])


_OVERLAY_ATTACK = r"""
import json, os, subprocess, sys
from contextlib import ExitStack
from pathlib import Path
from kairos_filesystem.contract import FilesystemError
from kairos_filesystem.descriptors import check_chain, open_directory

base = Path(sys.argv[1])
for name in ("lower", "upper", "work", "merged"):
    (base / name).mkdir()
options = f"lowerdir={base}/lower,upperdir={base}/upper,workdir={base}/work"
if subprocess.run(["mount", "-t", "overlay", "overlay", "-o", options, str(base / "merged")]).returncode:
    print(json.dumps({"mounted": False}))
    sys.exit(0)
leaf = base / "merged" / "a" / "pai" / "filho"
leaf.mkdir(parents=True)
accepted = reused = 0
for _ in range(10):
    with ExitStack() as stack:
        _fd, chain = open_directory(stack, leaf)
        before = leaf.parent.stat().st_ino
        leaf.rename(base / "merged" / "fora")
        leaf.parent.rmdir()
        leaf.parent.mkdir()
        (base / "merged" / "fora").rename(leaf)
        reused += leaf.parent.stat().st_ino == before
        try:
            check_chain(chain)
        except FilesystemError:
            continue
        accepted += 1
print(json.dumps({"mounted": True, "accepted": accepted, "reused": reused}))
"""


class OverlayAncestorTests(unittest.TestCase):
    """Overlay devolve handle sem geração: o componente precisa ficar retido."""

    def test_recreated_overlay_ancestor_is_refused(self):
        import json
        import shutil
        import subprocess
        import sys

        if shutil.which("unshare") is None:
            self.skipTest("unshare indisponível; o stub de overlay cobre a regra")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        result = subprocess.run(
            ["unshare", "-Urm", sys.executable, "-c", _OVERLAY_ATTACK, str(root)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            self.skipTest(f"namespace de usuário indisponível: {result.stderr.strip()[:200]}")
        outcome = json.loads(result.stdout.strip().splitlines()[-1])
        if not outcome["mounted"]:
            self.skipTest("overlay sem privilégio indisponível neste kernel")
        self.assertEqual(outcome["accepted"], 0, outcome)

    def test_components_without_trusted_generation_are_retained(self):
        from unittest.mock import patch

        from kairos_filesystem import descriptors

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        deep = root.joinpath(*(f"c{depth:02}" for depth in range(6)))
        deep.mkdir(parents=True)
        overlay = 0x794C7630
        with (
            patch.object(descriptors, "_filesystem_type", return_value=overlay),
            ExitStack() as stack,
        ):
            before = open_descriptors()
            _fd, chain = open_directory(stack, deep)
            # Raiz, ancestrais e final: nenhum tem geração confiável, todos retidos.
            self.assertEqual(open_descriptors() - before, len(deep.parts))
            # Outra cadeia pelos mesmos ancestrais divide a retenção: só o final é novo.
            open_directory(stack, deep)
            self.assertEqual(open_descriptors() - before, len(deep.parts) + 1)
            check_chain(chain)
            outside = root / "fora"
            deep.rename(outside)
            deep.parent.rmdir()
            deep.parent.mkdir()
            outside.rename(deep)
            with self.assertRaises(FilesystemError) as caught:
                check_chain(chain)
            self.assertEqual(caught.exception.kind, "conflict")
        self.assertEqual(open_descriptors(), before)
