"""Registro canônico das execuções de auditoria estática autorizadas."""

AUDIT_SCHEMA_SQL = """
CREATE TABLE audit_runs (
    id TEXT PRIMARY KEY NOT NULL,
    principal TEXT NOT NULL,
    project TEXT NOT NULL,
    revision TEXT NOT NULL,
    profile TEXT NOT NULL CHECK(profile = 'snapshot_static'),
    idempotency_key TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    execution_state TEXT NOT NULL CHECK(execution_state IN (
        'running', 'completed', 'partial', 'failed'
    )),
    policy_outcome TEXT NOT NULL CHECK(policy_outcome IN ('pass', 'fail', 'unknown')),
    result_json TEXT,
    error_code TEXT CHECK(error_code IN (
        'authority_denied', 'audit_execution_failed', 'invalid_result'
    )),
    UNIQUE(principal, project, idempotency_key),
    CHECK (
        (execution_state = 'running' AND ended_at IS NULL AND policy_outcome = 'unknown'
            AND result_json IS NULL AND error_code IS NULL)
        OR
        (execution_state != 'running' AND ended_at IS NOT NULL AND (
            (result_json IS NOT NULL AND error_code IS NULL)
            OR (execution_state = 'failed' AND policy_outcome = 'unknown'
                AND result_json IS NULL AND error_code IS NOT NULL)
        ))
    ),
    CHECK (policy_outcome != 'pass' OR execution_state = 'completed')
);
"""


def _supervised_table(*, timeout: bool = False, tasks: bool = False):
    timeout_code = ", 'audit_timeout'" if timeout else ""
    # v18: bloqueio de prazo antes de liberar o snapshot e chave composta para
    # a FK de `runtime_tasks` conferir operador, projeto e revisão da coleta.
    timeout_code += ", 'deadline_exceeded'" if tasks else ""
    task_key = "\n    UNIQUE(id, principal, project, revision)," if tasks else ""
    return f"""
CREATE TABLE audit_runs (
    id TEXT PRIMARY KEY NOT NULL,
    principal TEXT NOT NULL,
    project TEXT NOT NULL,
    revision TEXT NOT NULL,
    profile TEXT NOT NULL CHECK(profile = 'snapshot_static'),
    idempotency_key TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    execution_state TEXT NOT NULL CHECK(execution_state IN (
        'running', 'completed', 'partial', 'failed', 'cancelled', 'interrupted'
    )),
    policy_outcome TEXT NOT NULL CHECK(policy_outcome IN ('pass', 'fail', 'unknown')),
    result_json TEXT,
    error_code TEXT CHECK(error_code IN (
        'authority_denied', 'audit_execution_failed', 'invalid_result', 'audit_interrupted'{timeout_code}
    )),
    collector_device INTEGER,
    collector_inode INTEGER,
    cancel_requested_at REAL,
    UNIQUE(principal, project, idempotency_key),{task_key}
    CHECK ((collector_device IS NULL) = (collector_inode IS NULL)),
    CHECK (cancel_requested_at IS NULL OR collector_device IS NOT NULL),
    CHECK ((execution_state = 'running') = (ended_at IS NULL)),
    CHECK (ended_at IS NULL OR ended_at >= COALESCE(cancel_requested_at, started_at)),
    CHECK (policy_outcome != 'pass' OR execution_state = 'completed'),
    CHECK (
        (execution_state IN ('completed', 'partial') AND result_json IS NOT NULL
            AND error_code IS NULL)
        OR (execution_state = 'failed' AND (
            (result_json IS NOT NULL AND error_code IS NULL)
            OR (result_json IS NULL AND error_code IS NOT NULL AND error_code IN (
                'authority_denied', 'audit_execution_failed', 'invalid_result'{timeout_code}
            ) AND policy_outcome = 'unknown')
        ))
        OR (result_json IS NULL AND policy_outcome = 'unknown' AND (
            (execution_state = 'running' AND error_code IS NULL)
            OR (execution_state = 'cancelled' AND cancel_requested_at IS NOT NULL
                AND error_code IS NULL)
            OR (execution_state = 'interrupted' AND collector_device IS NOT NULL
                AND error_code IS 'audit_interrupted')
        ))
    )
);
"""


# As reconstruções copiam para uma tabela de passagem em vez de usar
# `ALTER TABLE ... RENAME`: o RENAME faz o SQLite abrir o banco `temp` na
# conexão que migra, e o `RecordMemo` recusa (corretamente) conexões com mais
# de uma base anexada.
_STAGE_V14_SQL = """
CREATE TABLE audit_runs_v14 AS SELECT rowid AS source_rowid, id, principal, project, revision,
    profile, idempotency_key, scope_digest, started_at, ended_at, execution_state, policy_outcome,
    result_json, error_code FROM audit_runs;
DROP TABLE audit_runs;
"""

_COPY_V14_SQL = """
INSERT INTO audit_runs (
    rowid, id, principal, project, revision, profile, idempotency_key, scope_digest, started_at,
    ended_at, execution_state, policy_outcome, result_json, error_code
)
SELECT source_rowid, id, principal, project, revision, profile, idempotency_key, scope_digest,
    started_at, ended_at, execution_state, policy_outcome, result_json, error_code
FROM audit_runs_v14 ORDER BY source_rowid;
DROP TABLE audit_runs_v14;
"""

AUDIT_SUPERVISION_SQL = _STAGE_V14_SQL + _supervised_table() + _COPY_V14_SQL


_AUDIT_RUN_TRIGGERS_SQL = """
CREATE TRIGGER audit_runs_insert BEFORE INSERT ON audit_runs
WHEN kairos_audit_writer() != 1 BEGIN SELECT RAISE(ABORT, 'audit runs require seal'); END;
CREATE TRIGGER audit_runs_update BEFORE UPDATE ON audit_runs
WHEN kairos_audit_writer() != 1 BEGIN SELECT RAISE(ABORT, 'audit runs require seal'); END;
CREATE TRIGGER audit_runs_delete BEFORE DELETE ON audit_runs
WHEN kairos_audit_writer() != 1 BEGIN SELECT RAISE(ABORT, 'audit runs require seal'); END;
"""


AUDIT_RESTORE_SQL = (
    """
CREATE TABLE audit_state_guard (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    token TEXT NOT NULL CHECK(length(token) = 64)
);
CREATE TRIGGER audit_guard_insert BEFORE INSERT ON audit_state_guard
WHEN kairos_audit_writer() != 1 BEGIN SELECT RAISE(ABORT, 'audit state requires seal'); END;
CREATE TRIGGER audit_guard_update BEFORE UPDATE ON audit_state_guard
WHEN kairos_audit_writer() != 1 BEGIN SELECT RAISE(ABORT, 'audit state requires seal'); END;
CREATE TRIGGER audit_guard_delete BEFORE DELETE ON audit_state_guard
WHEN kairos_audit_writer() != 1 BEGIN SELECT RAISE(ABORT, 'audit state requires seal'); END;
"""
    + _AUDIT_RUN_TRIGGERS_SQL
)


_STAGE_V16_SQL = """
CREATE TABLE audit_runs_v16 AS SELECT rowid AS source_rowid, id, principal, project, revision,
    profile, idempotency_key, scope_digest, started_at, ended_at, execution_state, policy_outcome,
    result_json, error_code, collector_device, collector_inode, cancel_requested_at
FROM audit_runs;
DROP TABLE audit_runs;
"""

_COPY_V16_SQL = """
INSERT INTO audit_runs (
    rowid, id, principal, project, revision, profile, idempotency_key, scope_digest, started_at,
    ended_at, execution_state, policy_outcome, result_json, error_code, collector_device,
    collector_inode, cancel_requested_at
)
SELECT source_rowid, id, principal, project, revision, profile, idempotency_key, scope_digest,
    started_at, ended_at, execution_state, policy_outcome, result_json, error_code,
    collector_device, collector_inode, cancel_requested_at
FROM audit_runs_v16 ORDER BY source_rowid;
DROP TABLE audit_runs_v16;
"""

AUDIT_TIMEOUT_SQL = (
    _STAGE_V16_SQL + _supervised_table(timeout=True) + _COPY_V16_SQL + _AUDIT_RUN_TRIGGERS_SQL
)

# v18 roda antes de `runtime_tasks` ganhar a FK para `audit_runs`. Uma
# reconstrução futura desta tabela precisa preparar também as tarefas: o DROP
# com linhas referenciadas falha com as FKs ligadas.
AUDIT_TASK_SQL = (
    _STAGE_V16_SQL.replace("audit_runs_v16", "audit_runs_v17")
    + _supervised_table(timeout=True, tasks=True)
    + _COPY_V16_SQL.replace("audit_runs_v16", "audit_runs_v17")
    + _AUDIT_RUN_TRIGGERS_SQL
)
