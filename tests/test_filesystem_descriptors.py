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


def handle_stub(*outcomes):
    """Substitui name_to_handle_at: cada chamada devolve um errno ou (tipo, bytes, montagem)."""
    import ctypes

    calls = []

    def function(_fd, _path, buffer, mount, flags):
        calls.append(flags)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, int):
            ctypes.set_errno(outcome)
            return -1
        kind, payload, mount_id = outcome
        ctypes.c_uint.from_buffer(buffer).value = len(payload)
        ctypes.c_int.from_buffer(buffer, 4).value = kind
        ctypes.memmove(ctypes.addressof(buffer) + 8, payload, len(payload))
        mount._obj.value = mount_id
        return 0

    return function, calls


class FileHandleErrorTests(unittest.TestCase):
    def setUp(self):
        from kairos_filesystem import descriptors

        self.descriptors = descriptors
        self.fd = os.open("/", os.O_PATH)
        self.addCleanup(os.close, self.fd)

    def handle(self, *outcomes):
        from unittest.mock import patch

        function, calls = handle_stub(*outcomes)
        with patch.object(self.descriptors, "_HANDLE_FUNCTION", function):
            return self.descriptors.file_handle(self.fd), calls

    def test_permission_and_unexpected_errors_refuse(self):
        import errno

        for number in (errno.EPERM, errno.EACCES, errno.EBADF, errno.EOVERFLOW):
            with self.subTest(errno=errno.errorcode[number]):
                with self.assertRaises(FilesystemError) as caught:
                    self.handle(number)
                self.assertEqual(
                    (caught.exception.kind, caught.exception.reason),
                    ("unavailable", "inode_identity"),
                )

    def test_unsupported_falls_back_to_identity_without_generation(self):
        import errno

        for number in (errno.EOPNOTSUPP, errno.ENOSYS):
            with self.subTest(errno=errno.errorcode[number]):
                self.assertEqual(self.handle(number)[0], None)

    def test_einval_retries_without_handle_fid_once(self):
        import errno

        empty_path, handle_fid = 0x1000, 0x200
        result, calls = self.handle(errno.EINVAL, (1, b"\x01\x02\x03\x04", 7))
        self.assertEqual(calls, [empty_path | handle_fid, empty_path])
        self.assertEqual(result[1], 7)
        with self.assertRaises(FilesystemError):
            self.handle(errno.EINVAL, errno.EINVAL)

    def test_handle_carries_type_and_size(self):
        payload = b"\x05\x06\x07\x08"
        first = self.handle((1, payload, 9))[0]
        other_type = self.handle((0x81, payload, 9))[0]
        longer = self.handle((1, payload + b"\x00", 9))[0]
        self.assertEqual(
            first, (len(payload).to_bytes(4, "little") + bytes([1, 0, 0, 0]) + payload, 9)
        )
        self.assertNotEqual(first[0], other_type[0])
        self.assertNotEqual(first[0], longer[0])

    def test_anchor_identity_is_compared(self):
        with ExitStack() as stack:
            _fd, chain = open_directory(stack, Path(tempfile.gettempdir()))
            (link,) = chain
            forged = self.descriptors.PathLink(
                link.anchor,
                link.parts,
                ((-1, -1, -1, None), *link.identities[1:]),
                link.fd,
            )
            with self.assertRaises(FilesystemError) as caught:
                check_chain([forged])
            self.assertEqual(caught.exception.kind, "conflict")


_BIND_ATTACK = r"""
import json, subprocess, sys
from contextlib import ExitStack
from pathlib import Path
from kairos_filesystem.contract import FilesystemError
from kairos_filesystem.descriptors import check_chain, open_directory

leaf = Path(sys.argv[1]) / "a" / "b" / "c"
leaf.mkdir(parents=True)
with ExitStack() as stack:
    _fd, chain = open_directory(stack, leaf)
    ancestor = str(leaf.parent.parent)
    if subprocess.run(["mount", "--bind", ancestor, ancestor]).returncode:
        print(json.dumps({"mounted": False}))
        sys.exit(0)
    try:
        check_chain(chain)
    except FilesystemError as error:
        print(json.dumps({"mounted": True, "refused": error.kind}))
    else:
        print(json.dumps({"mounted": True, "refused": None}))
"""


class RetentionTests(unittest.TestCase):
    """Retenção compartilhada: uma cadeia solta só o que reteve, uma vez."""

    overlay = 0x794C7630

    def setUp(self):
        from unittest.mock import patch

        from kairos_filesystem import descriptors

        self.descriptors = descriptors
        self.patch = patch
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.deep = self.root.joinpath(*(f"c{depth:02}" for depth in range(4)))
        self.deep.mkdir(parents=True)

    def untrusted(self):
        return self.patch.object(self.descriptors, "_filesystem_type", return_value=self.overlay)

    def test_retain_closes_the_descriptor_when_it_cannot_identify_it(self):
        import errno

        fd = os.open(self.root, os.O_PATH)
        with (
            self.patch.object(
                self.descriptors.os, "fstat", side_effect=OSError(errno.EIO, "falha")
            ),
            self.assertRaises(OSError),
        ):
            self.descriptors._retain(fd)
        with self.assertRaises(OSError) as closed:
            os.fstat(fd)
        self.assertEqual(closed.exception.errno, errno.EBADF)

    def test_failed_walk_releases_what_it_retained(self):
        before = open_descriptors()
        with self.untrusted(), ExitStack() as stack, self.assertRaises(FileNotFoundError):
            open_directory(stack, self.deep / "ausente" / "mais")
        self.assertEqual(open_descriptors(), before)
        self.assertEqual(self.descriptors._RETAINED, {})

    def test_one_chain_released_twice_keeps_the_other_alive(self):
        before = open_descriptors()
        with self.untrusted():
            first, second = ExitStack(), ExitStack()
            _fd, chain_a = open_directory(first, self.deep)
            _fd, chain_b = open_directory(second, self.deep)
            shared = open_descriptors() - before
            self.assertEqual(shared, len(self.deep.parts) + 1)
            chain_a[0].close()
            chain_a[0].close()
            first.close()
            self.assertEqual(open_descriptors() - before, len(self.deep.parts))
            check_chain(chain_b)
            outside = self.root / "fora"
            self.deep.rename(outside)
            self.deep.parent.rmdir()
            self.deep.parent.mkdir()
            outside.rename(self.deep)
            with self.assertRaises(FilesystemError):
                check_chain(chain_b)
            second.close()
        self.assertEqual(open_descriptors(), before)

    def test_fstatfs_failure_is_not_presumed_trustworthy(self):
        def failing(_fd, _buffer):
            return -1

        before = open_descriptors()
        with (
            self.patch.object(self.descriptors, "_FSTATFS_FUNCTION", failing),
            ExitStack() as stack,
        ):
            open_directory(stack, self.deep)
            self.assertEqual(open_descriptors() - before, len(self.deep.parts))

    def test_pool_is_only_touched_under_the_lock(self):
        descriptors = self.descriptors

        class Guarded(dict):
            def _held(self):
                if not descriptors._RETAINED_LOCK.locked():
                    raise AssertionError("conjunto retido acessado sem a trava")

            def get(self, *args):
                self._held()
                return super().get(*args)

            def __getitem__(self, key):
                self._held()
                return super().__getitem__(key)

            def __setitem__(self, key, value):
                self._held()
                super().__setitem__(key, value)

            def __delitem__(self, key):
                self._held()
                super().__delitem__(key)

        with (
            self.untrusted(),
            self.patch.object(descriptors, "_RETAINED", Guarded()),
            ExitStack() as stack,
        ):
            open_directory(stack, self.deep)
            open_directory(stack, self.deep)

    def fake_identity(self, values, handles):
        """fstat e handle falsos por fd, para chaves que o disco não reproduz."""
        from types import SimpleNamespace

        real_fstat = os.fstat

        def fstat(fd):
            if fd in values:
                return SimpleNamespace(st_dev=values[fd][0], st_ino=values[fd][1])
            return real_fstat(fd)

        return (
            self.patch.object(self.descriptors.os, "fstat", fstat),
            self.patch.object(self.descriptors, "file_handle", side_effect=handles.get),
        )

    def kept(self, values, handles):
        fds = list(values)
        fstat, handle = self.fake_identity(values, handles)
        with fstat, handle:
            keys = [self.descriptors._retain(fd) for fd in fds]
        try:
            return [self.is_open(fd) for fd in fds]
        finally:
            for key in keys:
                self.descriptors._release(key)

    @staticmethod
    def is_open(fd):
        try:
            os.fstat(fd)
        except OSError:
            return False
        return True

    def test_retention_key_includes_the_device(self):
        a = os.open(self.root, os.O_PATH)
        b = os.open(self.deep, os.O_PATH)
        self.assertEqual(self.kept({a: (1, 7), b: (2, 7)}, {}), [True, True])

    def test_retention_key_includes_an_available_handle(self):
        a = os.open(self.root, os.O_PATH)
        b = os.open(self.deep, os.O_PATH)
        handles = {
            a: (b"\x08" + b"\x00" * 7 + b"a" * 8, 1),
            b: (b"\x08" + b"\x00" * 7 + b"b" * 8, 1),
        }
        self.assertEqual(self.kept({a: (1, 7), b: (1, 7)}, handles), [True, True])

    def test_bind_mount_over_an_ancestor_is_refused(self):
        import json
        import shutil
        import subprocess
        import sys

        if shutil.which("unshare") is None:
            self.skipTest("unshare indisponível")
        result = subprocess.run(
            ["unshare", "-Urm", sys.executable, "-c", _BIND_ATTACK, str(self.root)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            self.skipTest(f"namespace de usuário indisponível: {result.stderr.strip()[:200]}")
        outcome = json.loads(result.stdout.strip().splitlines()[-1])
        if not outcome["mounted"]:
            self.skipTest("bind mount sem privilégio indisponível")
        self.assertEqual(outcome["refused"], "conflict")
