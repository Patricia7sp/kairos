"""Módulo de Auditoria de Segurança Automatizada do Kairos.

Os nomes públicos são carregados sob demanda (PEP 562): importar um submódulo
leve, como ``kairos_security.policy``, não arrasta o auditor local nem
``kairos_tools`` para a partida da CLI.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

_EXPORTS = {
    "Category": "kairos_security.models",
    "Finding": "kairos_security.models",
    "SecurityAuditor": "kairos_security.auditor",
    "SecurityReport": "kairos_security.models",
    "Severity": "kairos_security.models",
    "format_cli_summary": "kairos_security.formatter",
    "format_json_report": "kairos_security.formatter",
    "run_full_audit": "kairos_security.auditor",
}

__all__ = [
    "Category",
    "Finding",
    "SecurityAuditor",
    "SecurityReport",
    "Severity",
    "format_cli_summary",
    "format_json_report",
    "run_full_audit",
]

if TYPE_CHECKING:
    from kairos_security.auditor import SecurityAuditor, run_full_audit
    from kairos_security.formatter import format_cli_summary, format_json_report
    from kairos_security.models import Category, Finding, SecurityReport, Severity


def __getattr__(name: str):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_EXPORTS})
