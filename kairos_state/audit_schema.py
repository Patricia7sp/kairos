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
