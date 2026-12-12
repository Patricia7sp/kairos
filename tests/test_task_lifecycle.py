"""E4.3: limites por backend, vaga pesada, orçamento, cancelamento em árvore e pausa."""

import pytest
from task_support import PRINCIPAL, make_delegation

from kairos_integration.task_scope import DelegationDenied


@pytest.fixture
def delegation(tmp_path):
    return make_delegation(tmp_path)


def _refused(delegation, code, **fields):
    before = (delegation.count("runtime_tasks"), delegation.count("audit_runs"))
    with pytest.raises(DelegationDenied) as denied:
        delegation.delegate(**fields)
    assert denied.value.code == code
    assert (delegation.count("runtime_tasks"), delegation.count("audit_runs")) == before


# -- limites declarados por backend ------------------------------------------


def test_profile_needing_a_limit_the_backend_does_not_enforce_is_refused(delegation):
    from dataclasses import replace

    from kairos_integration.task_limits import AUDIT_COLLECTOR

    observed_only = replace(
        AUDIT_COLLECTOR,
        enforced=AUDIT_COLLECTOR.enforced - {"timeout_seconds"},
        observed=AUDIT_COLLECTOR.observed | {"timeout_seconds"},
    )
    delegation.service._backend = observed_only
    _refused(delegation, "limit_unenforceable")
    assert delegation.delegated_grants() == []


def test_runtime_task_profile_is_unavailable_while_codex_only_observes_tool_calls():
    from kairos_integration.task_limits import (
        CODEX_RUNTIME,
        RUNTIME_READ_ONLY,
        missing_enforcement,
    )

    missing = missing_enforcement(RUNTIME_READ_ONLY, CODEX_RUNTIME)
    assert "tool_calls" in missing
    assert "tool_calls" not in CODEX_RUNTIME.enforced


def test_status_reports_observed_usage_and_unknown_limits_explicitly(delegation):
    task = delegation.delegate()
    status = delegation.service.status(
        task.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert status.usage["elapsed_seconds"] >= 0
    assert "memory_bytes" in status.unknown
    assert not set(status.usage) & set(status.unknown)
