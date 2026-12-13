"""Composição de produção do ``AuditService`` a partir da instalação documentada.

O E1.5 documenta a ativação com três caminhos: a autoridade de projetos, o
``state.db`` e a âncora privada fora dos backups (``AuditService(...).provision()``
executado offline pelo operador). Este módulo compõe o serviço com os mesmos
caminhos para os consumidores internos (o tick do cron):

- autoridade: ``KAIROS_PROJECT_AUTHORITY_HOME`` (absoluto; ver
  ``kairos_tools.authorization.configured_project_authority``);
- base: o ``state.db`` do ``KAIROS_HOME`` do processo, a mesma base canônica
  em que o provisionamento selou o registro de auditoria;
- âncora: ``KAIROS_AUDIT_ANCHOR`` (absoluto), o diretório ``0700`` da custódia.

Configuração ausente ou inválida devolve ``None``: o consumidor recusa de forma
visível (``audit_unavailable``) em vez de adivinhar caminhos. Base ou âncora
não provisionadas falham no próprio serviço (``audit_restore_unverified``).

Vale só para instalações de **processo único** (CLI e host). O processo Web
declara ``process="web"`` e recebe ``AuditCompositionRefused`` mesmo com as
variáveis presentes: pelo desenho da E2, a autoridade de projetos fica no
broker, consultado pelo socket de runtime, e nunca é aberta pela Web. O broker
declara ``process="broker"`` e compõe o serviço para atender ``audit.collect``
(``kairos_cron.audit_bridge``).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from kairos_security.service import AuditService

__all__ = ["ANCHOR_ENV", "PROCESSES", "AuditCompositionRefused", "configured_audit_service"]

ANCHOR_ENV = "KAIROS_AUDIT_ANCHOR"
_LOG = logging.getLogger(__name__)
#: Contexto declarado pelo processo que compõe o serviço.
PROCESSES = ("single", "web", "broker")


class AuditCompositionRefused(RuntimeError):
    """O processo não pode abrir a autoridade; ``args[0]`` é o código seguro."""


def configured_audit_service(state_db: Path, *, process: str = "single") -> AuditService | None:
    """``AuditService`` da instalação, ou ``None`` sem configuração válida."""
    from kairos_tools.authorization import configured_project_authority

    if process not in PROCESSES:
        raise ValueError("contexto de processo inválido")
    if process == "web":
        raise AuditCompositionRefused("audit_unavailable_web_process")

    authority = configured_project_authority()
    anchor = os.environ.get(ANCHOR_ENV)
    if authority is None or not anchor:
        return None
    anchor_path = Path(anchor)
    if not anchor_path.is_absolute() or not Path(state_db).is_absolute():
        _LOG.warning("Âncora de auditoria inválida", extra={"audit_error": "audit_unavailable"})
        return None
    return AuditService(authority, Path(state_db), anchor=anchor_path)
