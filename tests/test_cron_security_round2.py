"""2ª revisão do E1.7: espera sem teto, troca de monitor, ativação registrada,
leitura de resultados antigos, ordinal estável e mutações sobreviventes."""

import pytest
import test_cron_security_monitor as base
from test_audit_service import PRINCIPAL
from test_cron_security_hardening import SECURITY_MONITOR
from test_cron_security_monitor import (
    NOW,
    create_job,
)

from kairos_cron.jobs import JobStore
from kairos_cron.security_monitor import (
    AuditActivationRequired,
    AuditBackend,
    activate_security_audit_job,
    collect_audit,
    occurrence_key,
)
from kairos_security.events import load_security_events
from kairos_security.service import AuditRunFailed

#: Fixture da suíte do monitor (exportação, autoridade e serviço reais).
audit = base.audit


def activated(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    return store, job


def codes(audit):
    return [(e["code"], e["reason"]) for e in load_security_events(audit.home).events]


# -- 6. mutações sobreviventes --------------------------------------------


def test_autorizacao_exige_o_valor_verdadeiro_e_nao_apenas_truthy(tmp_path, audit):
    store = JobStore(tmp_path)
    with pytest.raises(AuditActivationRequired):
        store.create(
            name="x",
            prompt="x",
            schedule={"kind": "interval", "minutes": 60},
            monitor=dict(SECURITY_MONITOR),
            paused=True,
            authorized="sim",
        )
    audit_store, job = create_job(audit)
    with pytest.raises(AuditActivationRequired):
        audit_store.set_paused(job["id"], False, authorized="sim")


def test_armazenamento_ocupado_e_espera_e_nao_falha(audit):
    class Busy:
        def submit(self, **_kwargs):
            raise AuditRunFailed("audit_storage_busy")

    backend = AuditBackend(authority=audit.authority, service=Busy())
    monitor = {"principal": PRINCIPAL, **{k: audit.selectors[k] for k in ("project", "revision")}}
    assert collect_audit(backend, monitor, occurrence_key("j", NOW.isoformat())) == (None, None)
