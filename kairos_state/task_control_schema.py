"""Controles das tarefas: vaga pesada global, intenção de cancelamento e pausa."""

TASK_CONTROL_SCHEMA_SQL = """
CREATE TABLE task_heavy_slot (
    slot INTEGER PRIMARY KEY CHECK(slot = 1),
    generation INTEGER NOT NULL CHECK(generation >= 0),
    source_kind TEXT CHECK(source_kind IN ('audit_run','runtime_turn')),
    source_id TEXT,
    holder TEXT,
    acquired_at REAL,
    CHECK(
        (source_kind IS NULL AND source_id IS NULL AND holder IS NULL AND acquired_at IS NULL)
        OR (source_kind IS NOT NULL AND source_id IS NOT NULL AND holder IS NOT NULL
            AND acquired_at IS NOT NULL AND generation > 0)
    )
);
INSERT INTO task_heavy_slot(slot,generation) VALUES (1,0);

CREATE TABLE task_cancel_requests (
    task_id TEXT PRIMARY KEY REFERENCES runtime_tasks(id),
    principal_id TEXT NOT NULL,
    requested_at REAL NOT NULL
);

CREATE TABLE task_admission_control (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    paused INTEGER NOT NULL CHECK(paused IN (0,1)),
    changed_by TEXT,
    changed_at REAL,
    reason TEXT CHECK(reason IS NULL OR length(reason) <= 64)
);
INSERT INTO task_admission_control(singleton,paused) VALUES (1,0);
"""
