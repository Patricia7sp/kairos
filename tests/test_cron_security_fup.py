"""3ª revisão do E1.7: teto da espera, ativação presa ao grant, estado
corrompido isolado, início da espera e mutações sobreviventes."""

import json

import pytest
import test_cron_security_monitor as base
from test_cron_security_monitor import NOW, create_job

from kairos_cron.security_monitor import (
    MAX_STALL_SECONDS,
    activate_security_audit_job,
    stall_after_seconds,
)
from kairos_security.events import load_security_events

#: Fixture da suíte do monitor (exportação, autoridade e serviço reais).
audit = base.audit


def activated(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    return store, job


def codes(audit, code):
    return [e["reason"] for e in load_security_events(audit.home).events if e["code"] == code]


def corrupt(store, job_id, **fields):
    document = json.loads(store.path.read_text())
    for item in document["jobs"]:
        if item["id"] == job_id:
            for key, value in fields.items():
                if key == "activated_at":
                    item["monitor_state"]["activation"]["activated_at"] = value
                else:
                    item["monitor_state"][key] = value
    store.path.write_text(json.dumps(document))


# -- 1. teto da espera com limite superior ------------------------------------


@pytest.mark.parametrize(
    ("schedule", "expected"),
    [
        pytest.param({"kind": "interval", "minutes": 10}, 3600, id="minimo-1h"),
        pytest.param({"kind": "interval", "minutes": 60}, 7200, id="duas-cadencias"),
        pytest.param({"kind": "cron", "expr": "0 6 * * *"}, 86400, id="diaria-limitada"),
        pytest.param({"kind": "cron", "expr": "0 5 * * 1"}, 86400, id="semanal-limitada"),
        pytest.param({"kind": "cron", "expr": "0 5 1 * *"}, 86400, id="mensal-limitada"),
    ],
)
def test_teto_da_espera_tem_minimo_e_maximo(schedule, expected):
    assert MAX_STALL_SECONDS == 86400
    assert stall_after_seconds(schedule, NOW) == expected
