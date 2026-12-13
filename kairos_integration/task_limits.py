"""Limites por backend: o que ele impõe, o que só observa e o que é desconhecido.

Um perfil declara os limites de que precisa. A admissão recusa o perfil se o
backend que vai executá-lo não impõe algum deles: uso observado ou
desconhecido não substitui um enforcer verificável. ``MAX_TOOL_CALLS`` do
registro de ferramentas do Kairos não limita as chamadas internas do Codex,
então ``tool_calls`` é, no máximo, observado no backend do runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from kairos_integration.task_scope import TaskProfile

__all__ = [
    "AUDIT_COLLECTOR",
    "CODEX_RUNTIME",
    "RUNTIME_READ_ONLY",
    "BackendLimits",
    "missing_enforcement",
    "required_limits",
]


@dataclass(frozen=True, slots=True)
class BackendLimits:
    backend: str
    #: Limites que o backend impõe e consegue comprovar.
    enforced: frozenset[str]
    #: Uso que o backend mede e informa, sem impor teto.
    observed: frozenset[str]
    #: Uso que ninguém mede; aparece como desconhecido, nunca como zero.
    unknown: frozenset[str]


#: Coletor estático: prazo por SIGALRM no filho e espera com morte no pai;
#: limites de captura em `kairos_tools.authorization.LIMITS`. Memória e CPU
#: ainda não têm `RLIMIT` (pendência de E1.5).
AUDIT_COLLECTOR = BackendLimits(
    "audit_collector",
    enforced=frozenset({"timeout_seconds", "capture_bytes", "capture_entries"}),
    observed=frozenset({"elapsed_seconds"}),
    unknown=frozenset({"memory_bytes", "cpu_seconds"}),
)

#: App Server do Codex: o perfil `read_only` é imposto pelo sandbox, mas nem o
#: prazo absoluto da tarefa depois do despacho nem as chamadas internas de
#: ferramenta têm enforcer verificável pelo Kairos.
CODEX_RUNTIME = BackendLimits(
    "codex_runtime",
    enforced=frozenset(),
    observed=frozenset({"elapsed_seconds"}),
    unknown=frozenset({"tool_calls", "tokens", "cost"}),
)

#: Perfil das tarefas `runtime`: exige prazo e teto de chamadas de ferramenta.
RUNTIME_READ_ONLY = TaskProfile(
    name="read_only",
    tools=frozenset(),
    required_tools=frozenset(),
    limits=MappingProxyType({"timeout_seconds": 600.0, "tool_calls": 50.0}),
    fixed_limits=MappingProxyType({}),
    max_duration=600.0,
)


def required_limits(profile: TaskProfile) -> frozenset[str]:
    return frozenset(profile.limits) | frozenset(profile.fixed_limits)


def missing_enforcement(profile: TaskProfile, backend: BackendLimits) -> frozenset[str]:
    """Limites exigidos pelo perfil que o backend não impõe."""
    return required_limits(profile) - backend.enforced
