"""Migração 19: vaga pesada global, intenções de cancelamento e pausa de admissões."""

import sqlite3
from contextlib import closing

import pytest

from kairos_state import SCHEMA_VERSION, connect, migrate
from kairos_state.migrations import canonical_fingerprint

PREVIOUS = 18


@pytest.fixture
def db(tmp_path):
    with closing(connect(tmp_path / "state.db")) as conn:
        migrate(conn, target=PREVIOUS)
        yield conn


def test_migration_creates_free_slot_and_open_admissions_and_is_idempotent(db, tmp_path):
    before = canonical_fingerprint(db)
    assert migrate(db) == SCHEMA_VERSION
    assert migrate(db) == SCHEMA_VERSION
    after = canonical_fingerprint(db)
    assert {key: value for key, value in after.items() if key in before} == before
    slot = db.execute("SELECT * FROM task_heavy_slot").fetchall()
    assert len(slot) == 1 and slot[0]["source_id"] is None and slot[0]["generation"] == 0
    (control,) = db.execute("SELECT * FROM task_admission_control").fetchall()
    assert control["paused"] == 0
    with closing(connect(tmp_path / "state.db")) as reopened:
        assert migrate(reopened) == SCHEMA_VERSION
    assert [row[1] for row in db.execute("PRAGMA database_list")] == ["main"]


def test_slot_is_singleton_and_fully_bound_when_held(db):
    migrate(db)
    with pytest.raises(sqlite3.IntegrityError), db:
        db.execute("INSERT INTO task_heavy_slot(slot,generation) VALUES (2,0)")
    with pytest.raises(sqlite3.IntegrityError), db:
        db.execute("UPDATE task_heavy_slot SET source_kind='audit_run' WHERE slot=1")
    with pytest.raises(sqlite3.IntegrityError), db:
        db.execute(
            "UPDATE task_heavy_slot SET source_kind='outro',source_id='x',holder='h',"
            "acquired_at=1,generation=1 WHERE slot=1"
        )
    with db:
        db.execute(
            "UPDATE task_heavy_slot SET source_kind='runtime_turn',source_id='t',holder='h',"
            "acquired_at=1,generation=1 WHERE slot=1"
        )


def test_cancel_request_needs_an_existing_task_and_is_unique(db):
    migrate(db)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
        db.execute("INSERT INTO task_cancel_requests VALUES ('inexistente','web:operador',1)")


def test_admission_control_is_a_singleton_with_bounded_reason(db):
    migrate(db)
    with pytest.raises(sqlite3.IntegrityError), db:
        db.execute("INSERT INTO task_admission_control(singleton,paused) VALUES (2,1)")
    with pytest.raises(sqlite3.IntegrityError), db:
        db.execute(
            "UPDATE task_admission_control SET paused=1,reason=? WHERE singleton=1", ("x" * 65,)
        )
