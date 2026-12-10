import time
from contextlib import closing

import pytest
from test_audit_target_authority import REV, catalog

from kairos_runtime import RuntimeErrorInfo, RuntimeSession
from kairos_state import connect, migrate
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_tools.authorization import AuditAuthority, AuthorityDenied

OPERATOR = "web:operador"


@pytest.fixture
def projects(tmp_path):
    private = tmp_path / "authority"
    private.mkdir(mode=0o700)
    authority = AuditAuthority(private)
    authority.initialize()
    roots = tuple(catalog(tmp_path / item, item.encode()) for item in ("first", "second"))
    ids = tuple(authority.register(root.parent.parent, REV) for root in roots)
    return authority, roots, ids


def test_read_scope_is_independent_and_revocable(projects):
    authority, _, (first, second) = projects
    expires = int(time.time()) + 120
    authority.grant(OPERATOR, first, REV, expires=expires)
    authority.grant(OPERATOR, first, REV, expires=expires, action="bind_runtime_project")
    authority.grant("web:other", second, REV, expires=expires, action="view_assistant_project")
    assert authority.assistant_projects(OPERATOR) == ()

    view = authority.grant(OPERATOR, first, REV, expires=expires, action="view_assistant_project")
    assert authority.assistant_projects(OPERATOR) == ({"id": first, "name": "same"},)
    assert authority.runtime_projects(OPERATOR, first) == (REV,)
    assert authority.runtime_projects(OPERATOR, second) == ()
    authority.revoke(view)
    assert authority.assistant_projects(OPERATOR) == ()
    assert authority.runtime_projects(OPERATOR, first) == (REV,)


def test_binding_fails_when_export_identity_changes(projects):
    authority, (root, _), (first, second) = projects
    expires = int(time.time()) + 120
    authority.grant(OPERATOR, first, REV, expires=expires, action="view_assistant_project")
    with pytest.raises(AuthorityDenied):
        authority.runtime_project(OPERATOR, first, REV)
    authority.grant(OPERATOR, first, REV, expires=expires, action="bind_runtime_project")
    with pytest.raises(AuthorityDenied):
        authority.runtime_project(OPERATOR, second, REV)

    bound = authority.runtime_project(OPERATOR, first, REV)
    assert (bound.principal, bound.project, bound.revision, bound.cwd) == (
        OPERATOR,
        first,
        REV,
        str(root),
    )
    assert (bound.device, bound.inode) == (root.stat().st_dev, root.stat().st_ino)

    root.rename(root.with_name("previous"))
    root.mkdir()
    with pytest.raises(AuthorityDenied):
        authority.runtime_project(OPERATOR, first, REV)


def test_runtime_binding_migrates_without_attributing_legacy_sessions(projects, tmp_path):
    authority, (root, _), (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    bound = authority.runtime_project(OPERATOR, first, REV)
    db_path = tmp_path / "state.db"
    with closing(connect(db_path)) as db:
        migrate(db, target=11)
        repo = RuntimeRepository(db)
        repo.create_session(
            RuntimeSession("legacy", "codex", str(root), "read_only"),
            "web",
            allowed_directories=(str(root),),
        )
        migrate(db)
        repo.create_session(
            RuntimeSession("scoped", "codex", str(root), "read_only"),
            "web",
            allowed_directories=(str(root),),
            project=bound,
        )

    with closing(connect(db_path)) as db:
        repo = RuntimeRepository(db)
        assert repo.session_project("legacy") is None
        assert repo.session_project("scoped") == bound


def test_runtime_binding_rejects_different_directory_without_residue(projects, tmp_path):
    authority, (root, other), (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    bound = authority.runtime_project(OPERATOR, first, REV)
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db)
        repo = RuntimeRepository(db)
        with pytest.raises(RuntimeErrorInfo):
            repo.create_session(
                RuntimeSession("wrong", "codex", str(other), "read_only"),
                "web",
                allowed_directories=(str(root), str(other)),
                project=bound,
            )
        assert not db.execute("SELECT 1 FROM sessions WHERE id='wrong'").fetchone()
