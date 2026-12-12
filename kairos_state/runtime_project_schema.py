"""Vínculo persistido da sessão de runtime à exportação autorizada."""

RUNTIME_PROJECT_SCHEMA_SQL = """
CREATE TABLE runtime_session_projects (
    session_id TEXT PRIMARY KEY REFERENCES runtime_sessions(session_id) ON DELETE CASCADE,
    principal_id TEXT NOT NULL CHECK(length(principal_id) > 0),
    project_id TEXT NOT NULL CHECK(length(project_id) = 36),
    revision TEXT NOT NULL CHECK(length(revision) IN (40,64)),
    export_identity TEXT NOT NULL CHECK(length(export_identity) > 0)
);

CREATE INDEX idx_runtime_session_projects_scope
    ON runtime_session_projects(principal_id,project_id,session_id);

CREATE TRIGGER runtime_session_projects_immutable
BEFORE UPDATE ON runtime_session_projects
BEGIN
    SELECT RAISE(ABORT, 'runtime project binding is immutable');
END;

CREATE TRIGGER runtime_session_projects_no_replace
BEFORE INSERT ON runtime_session_projects
WHEN EXISTS(SELECT 1 FROM runtime_session_projects WHERE session_id=NEW.session_id)
BEGIN
    SELECT RAISE(ABORT, 'runtime project binding already exists');
END;
"""
