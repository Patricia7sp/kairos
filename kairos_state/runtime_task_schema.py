"""Relações de tarefas do runtime e referências canônicas de execução."""

RUNTIME_TASK_SCHEMA_SQL = """
CREATE UNIQUE INDEX idx_runtime_session_projects_task_scope
    ON runtime_session_projects(session_id,principal_id,project_id,revision);

CREATE TABLE runtime_tasks (
    id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    parent_id TEXT,
    idempotency_key TEXT NOT NULL,
    request_digest TEXT NOT NULL CHECK(length(request_digest) = 64),
    grant_ref TEXT NOT NULL,
    authority_generation TEXT NOT NULL,
    deadline REAL NOT NULL CHECK(deadline > 0),
    can_delegate INTEGER NOT NULL CHECK(can_delegate IN (0,1)),
    UNIQUE(principal_id,project_id,idempotency_key),
    UNIQUE(id,principal_id,project_id,revision),
    UNIQUE(id,parent_id),
    FOREIGN KEY(turn_id,session_id) REFERENCES runtime_turns(id,session_id),
    FOREIGN KEY(session_id,principal_id,project_id,revision)
        REFERENCES runtime_session_projects(session_id,principal_id,project_id,revision),
    FOREIGN KEY(parent_id,principal_id,project_id,revision)
        REFERENCES runtime_tasks(id,principal_id,project_id,revision)
);

CREATE INDEX idx_runtime_tasks_parent ON runtime_tasks(parent_id);

CREATE TABLE runtime_task_dependencies (
    task_id TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    parent_id TEXT NOT NULL,
    PRIMARY KEY(task_id,depends_on),
    CHECK(task_id <> depends_on),
    FOREIGN KEY(task_id,parent_id) REFERENCES runtime_tasks(id,parent_id),
    FOREIGN KEY(depends_on,parent_id) REFERENCES runtime_tasks(id,parent_id)
);
"""

# v18: uma tarefa aponta exatamente uma fonte canônica, o turno do runtime ou
# a coleta `audit_runs`. Cópia por tabelas de passagem, sem `ALTER TABLE ...
# RENAME`, pelo mesmo motivo das migrações 15 e 17 (banco `temp`).
TASK_SOURCES_SQL = """
CREATE TABLE runtime_task_dependencies_v17 AS
    SELECT rowid AS source_rowid, task_id, depends_on, parent_id FROM runtime_task_dependencies;
DROP TABLE runtime_task_dependencies;
CREATE TABLE runtime_tasks_v17 AS SELECT rowid AS source_rowid,
    id,turn_id,session_id,principal_id,project_id,revision,parent_id,idempotency_key,
    request_digest,grant_ref,authority_generation,deadline,can_delegate
    FROM runtime_tasks;
DROP TABLE runtime_tasks;

CREATE TABLE runtime_tasks (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'runtime' CHECK(kind IN ('runtime','audit')),
    turn_id TEXT UNIQUE,
    session_id TEXT,
    audit_run_id TEXT UNIQUE,
    principal_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    parent_id TEXT,
    idempotency_key TEXT NOT NULL,
    request_digest TEXT NOT NULL CHECK(length(request_digest) = 64),
    grant_ref TEXT NOT NULL,
    authority_generation TEXT NOT NULL,
    deadline REAL NOT NULL CHECK(deadline > 0),
    can_delegate INTEGER NOT NULL CHECK(can_delegate IN (0,1)),
    scope_json TEXT,
    scope_digest TEXT CHECK(scope_digest IS NULL OR length(scope_digest) = 64),
    context_json TEXT,
    CHECK((scope_json IS NULL) = (scope_digest IS NULL)),
    CHECK(
        (kind = 'runtime' AND turn_id IS NOT NULL AND session_id IS NOT NULL
            AND audit_run_id IS NULL)
        OR (kind = 'audit' AND audit_run_id IS NOT NULL AND turn_id IS NULL
            AND session_id IS NULL AND can_delegate = 0 AND scope_json IS NOT NULL
            AND context_json IS NOT NULL)
    ),
    UNIQUE(principal_id,project_id,idempotency_key),
    UNIQUE(id,principal_id,project_id,revision),
    UNIQUE(id,parent_id),
    FOREIGN KEY(turn_id,session_id) REFERENCES runtime_turns(id,session_id),
    FOREIGN KEY(audit_run_id,principal_id,project_id,revision)
        REFERENCES audit_runs(id,principal,project,revision),
    FOREIGN KEY(session_id,principal_id,project_id,revision)
        REFERENCES runtime_session_projects(session_id,principal_id,project_id,revision),
    FOREIGN KEY(parent_id,principal_id,project_id,revision)
        REFERENCES runtime_tasks(id,principal_id,project_id,revision)
);

CREATE INDEX idx_runtime_tasks_parent ON runtime_tasks(parent_id);

INSERT INTO runtime_tasks (rowid,id,turn_id,session_id,principal_id,project_id,revision,parent_id,idempotency_key,
    request_digest,grant_ref,authority_generation,deadline,can_delegate)
    SELECT source_rowid,id,turn_id,session_id,principal_id,project_id,revision,parent_id,idempotency_key,
    request_digest,grant_ref,authority_generation,deadline,can_delegate
    FROM runtime_tasks_v17 ORDER BY source_rowid;
DROP TABLE runtime_tasks_v17;

CREATE TABLE runtime_task_dependencies (
    task_id TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    parent_id TEXT NOT NULL,
    PRIMARY KEY(task_id,depends_on),
    CHECK(task_id <> depends_on),
    FOREIGN KEY(task_id,parent_id) REFERENCES runtime_tasks(id,parent_id),
    FOREIGN KEY(depends_on,parent_id) REFERENCES runtime_tasks(id,parent_id)
);

INSERT INTO runtime_task_dependencies (rowid,task_id,depends_on,parent_id)
    SELECT source_rowid,task_id,depends_on,parent_id FROM runtime_task_dependencies_v17
    ORDER BY source_rowid;
DROP TABLE runtime_task_dependencies_v17;
"""
