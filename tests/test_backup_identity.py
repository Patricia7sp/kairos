"""O backup leva o banco de login inteiro e coerente, ou recusa em voz alta."""

from __future__ import annotations

import argparse
import sqlite3
import stat
import subprocess
import sys
import tarfile
from contextlib import closing

import pytest

from kairos_cli.backup import run_backup
from kairos_security.web_identity import IdentityStore
from kairos_state.spending import SpendingStore

EMAIL = "pessoa@example.com"

#: Morre no meio de uma transação que já escreveu páginas no arquivo principal.
_CRASH = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size=1")
db.execute("BEGIN IMMEDIATE")
db.execute("DELETE FROM access_log")
db.executemany(
    "INSERT INTO access_log(at, event) VALUES (?, ?)",
    ((n, "nao-confirmado" + "x" * 500) for n in range(500)),
)
os._exit(0)
"""


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    IdentityStore(path).create_user(EMAIL, "Pessoa", "owner")
    return path


def backup(home, output):
    return run_backup(home, argparse.Namespace(output=str(output), json=True))


def restore(archive, destination):
    destination.mkdir()
    with tarfile.open(archive) as tar:
        tar.extractall(destination, filter="data")
    return destination


def test_restored_home_keeps_the_user_and_private_modes(home, tmp_path):
    IdentityStore(home).request_code(EMAIL, source="teste")
    assert backup(home, tmp_path / "b.tar.gz") == 0
    restored = restore(tmp_path / "b.tar.gz", tmp_path / "restored")
    assert stat.S_IMODE((restored / "identity.db").stat().st_mode) == 0o600
    assert (restored / "identity.key").read_bytes() == (home / "identity.key").read_bytes()
    assert IdentityStore(restored).active_user().email == EMAIL


def test_interrupted_transaction_never_reaches_the_archive(home, tmp_path):
    subprocess.run([sys.executable, "-c", _CRASH, str(home / "identity.db")], check=True)
    assert (home / "identity.db-journal").stat().st_size > 0
    assert b"nao-confirmado" in (home / "identity.db").read_bytes()

    assert backup(home, tmp_path / "b.tar.gz") == 0

    restored = restore(tmp_path / "b.tar.gz", tmp_path / "restored")
    assert not list(restored.glob("identity.db-*"))
    with closing(sqlite3.connect(restored / "identity.db")) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert [row[0] for row in db.execute("SELECT event FROM access_log")] == ["user_activated"]


@pytest.mark.parametrize("kind", ["corrupted", "symlink", "directory"])
def test_unreadable_login_database_refuses_and_names_it(home, tmp_path, capsys, kind):
    database = home / "identity.db"
    if kind == "corrupted":
        database.write_bytes(b"isto nao e um banco" * 400)
    else:
        database.rename(tmp_path / "alheio.db")
        if kind == "symlink":
            database.symlink_to(tmp_path / "alheio.db")
        else:
            database.mkdir()

    assert backup(home, tmp_path / "b.tar.gz") == 1

    output = capsys.readouterr()
    assert output.out == ""
    assert "identity.db" in output.err
    assert str(tmp_path) not in output.err
    assert not (tmp_path / "b.tar.gz").exists()


@pytest.mark.parametrize("name", ["identity.db", "identity.db-journal"])
def test_output_cannot_replace_the_login_database(home, name):
    before = (home / "identity.db").read_bytes()
    assert backup(home, home / name) == 1
    assert (home / "identity.db").read_bytes() == before
    assert IdentityStore(home).active_user().email == EMAIL


def test_spending_history_is_copied_through_sqlite(home, tmp_path):
    store = SpendingStore(home)
    store.close_call(store.open_call("openrouter", "acme/pago", "web"), 0.25, "actual")
    assert backup(home, tmp_path / "b.tar.gz") == 0
    restored = restore(tmp_path / "b.tar.gz", tmp_path / "restored")
    assert SpendingStore(restored).report().today.spent_usd == 0.25
    assert stat.S_IMODE((restored / "spend.db").stat().st_mode) == 0o600


def test_damaged_spending_database_refuses_the_backup(home, tmp_path, capsys):
    (home / "spend.db").write_bytes(b"isto nao e um banco" * 100)
    assert backup(home, tmp_path / "b.tar.gz") == 1
    assert not (tmp_path / "b.tar.gz").exists()
    assert "spend.db" in capsys.readouterr().err
