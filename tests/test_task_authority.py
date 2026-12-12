"""Autoridade delegada da coleta de auditoria: grant ancestral e grant por tarefa."""

import queue
import time

import pytest
from test_audit_service import make_audit_setup

from kairos_tools.authorization import (
    AUDIT_COLLECTOR_ADAPTER,
    DELEGATE_SNAPSHOT_AUDIT,
    READ_SNAPSHOT,
    AuthorityDenied,
    scope_digest,
)

PRINCIPAL = "web:operador"


@pytest.fixture
def authority_setup(tmp_path):
    authority, selectors, state = make_audit_setup(tmp_path)
    ancestor = authority.grant(
        PRINCIPAL,
        selectors["project"],
        selectors["revision"],
        expires=int(time.time()) + 120,
        action=DELEGATE_SNAPSHOT_AUDIT,
    )
    return authority, selectors, state, ancestor


def _ancestor(authority, selectors, ref, principal=PRINCIPAL):
    with authority.delegation_ancestor(
        principal, selectors["project"], selectors["revision"], ref
    ) as current:
        return current


def _issue(authority, selectors, ancestor, *, task="task-1", deadline=None, digest=None, **extra):
    current = _ancestor(authority, selectors, ancestor)
    return authority.issue_delegated(
        task_id=task,
        adapter=extra.pop("adapter", AUDIT_COLLECTOR_ADAPTER),
        action=extra.pop("action", READ_SNAPSHOT),
        principal=extra.pop("principal", PRINCIPAL),
        project=selectors["project"],
        revision=selectors["revision"],
        scope_digest=digest or scope_digest(current.scope),
        ancestor=ancestor,
        deadline=deadline if deadline is not None else time.time() + 60,
    )


def _capture(authority, selectors, grant, principal=PRINCIPAL):
    inbox = queue.Queue(maxsize=1)
    authority.capture(principal, selectors["project"], selectors["revision"], grant, inbox)
    return inbox.get_nowait()


def test_ancestor_is_an_administrative_grant_distinct_from_web_capture(authority_setup):
    authority, selectors, _state, ancestor = authority_setup
    current = _ancestor(authority, selectors, ancestor)
    assert current.ref == ancestor
    assert current.expires <= time.time() + 120
    assert current.generation == authority.generation()
    with pytest.raises(AuthorityDenied):
        _capture(authority, selectors, ancestor)
    with pytest.raises(AuthorityDenied):
        _ancestor(authority, selectors, selectors["grant"])
    with pytest.raises(AuthorityDenied):
        _ancestor(authority, selectors, ancestor, principal="outro")


def test_delegated_grant_is_unique_per_task_adapter_and_action(authority_setup):
    authority, selectors, _state, ancestor = authority_setup
    deadline = time.time() + 30
    first = _issue(authority, selectors, ancestor, deadline=deadline)
    assert first.startswith("dg_")
    assert _issue(authority, selectors, ancestor, deadline=deadline) == first
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, deadline=deadline + 5)
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, deadline=deadline, digest="0" * 64)
    assert _issue(authority, selectors, ancestor, task="task-2") != first
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, adapter="web_capture")
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, action=DELEGATE_SNAPSHOT_AUDIT)


def test_delegated_grant_cannot_outlive_or_widen_its_ancestor(authority_setup):
    authority, selectors, _state, ancestor = authority_setup
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, deadline=time.time() + 3600)
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, deadline=time.time() - 1)
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, principal="outro")


def test_capture_revalidates_delegated_grant_and_ancestor(authority_setup):
    authority, selectors, _state, ancestor = authority_setup
    delegated = _issue(authority, selectors, ancestor)
    assert _capture(authority, selectors, delegated).fingerprint
    expected = _ancestor(authority, selectors, ancestor).scope
    with authority.snapshot_access(
        PRINCIPAL, selectors["project"], selectors["revision"], delegated
    ) as scope:
        assert scope == expected
    with pytest.raises(AuthorityDenied):
        _capture(authority, selectors, delegated, principal="outro")
    authority.revoke(ancestor)
    with pytest.raises(AuthorityDenied):
        _capture(authority, selectors, delegated)
    with (
        pytest.raises(AuthorityDenied),
        authority.snapshot_access(
            PRINCIPAL, selectors["project"], selectors["revision"], delegated
        ),
    ):
        pass


def test_generation_change_and_direct_revocation_invalidate_delegation(authority_setup):
    authority, selectors, _state, ancestor = authority_setup
    revoked = _issue(authority, selectors, ancestor, task="revoked")
    authority.revoke(revoked)
    with pytest.raises(AuthorityDenied):
        _capture(authority, selectors, revoked)
    active = _issue(authority, selectors, ancestor)
    assert _capture(authority, selectors, active)
    previous = authority.generation()
    authority.invalidate_policy()
    assert authority.generation() != previous
    with pytest.raises(AuthorityDenied):
        _capture(authority, selectors, active)
    with pytest.raises(AuthorityDenied):
        _ancestor(authority, selectors, ancestor)


def test_delegated_grant_expires_at_its_own_deadline(authority_setup):
    authority, selectors, _state, ancestor = authority_setup
    delegated = _issue(authority, selectors, ancestor, deadline=time.time() + 1.0)
    assert _capture(authority, selectors, delegated)
    time.sleep(1.1)
    with pytest.raises(AuthorityDenied):
        _capture(authority, selectors, delegated)
    with pytest.raises(AuthorityDenied):
        _issue(authority, selectors, ancestor, deadline=time.time() + 1.0)
