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
