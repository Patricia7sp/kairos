"""Escopo efetivo de uma tarefa: ferramentas, destinos e limites que o backend impõe.

O filho recebe a interseção do escopo gravado no pai com o perfil escolhido pelo
servidor. Não há curinga: uma ferramenta só existe no escopo pelo nome exato, e
um nome novo não herda permissão por omissão. Um limite do pai que o backend do
perfil não consegue impor recusa a delegação em vez de ser ignorado.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

__all__ = [
    "SNAPSHOT_STATIC",
    "DelegationDenied",
    "TaskProfile",
    "TaskScope",
    "delegate_scope",
    "intersect_scopes",
    "snapshot_destination",
]

#: Códigos sanitizados de recusa. Vão ao chamador e ao diário E1.6.
DENIAL_CODES = frozenset(
    {
        "invalid_request",
        "authority_not_migrated",
        "tool_denied",
        "destination_denied",
        "limit_denied",
        "limit_unenforceable",
        "profile_unavailable",
        "reference_denied",
        "credential_denied",
        "recursive_delegation",
        "delegation_not_granted",
        "parent_unavailable",
        "parent_cancelling",
        "dependency_denied",
        "grant_unavailable",
        "generation_changed",
        "deadline_exceeded",
        "output_invalid",
        "result_unavailable",
        "capacity_unavailable",
        "budget_unavailable",
        "budget_exhausted",
        "admissions_paused",
    }
)


class DelegationDenied(RuntimeError):
    """Delegação recusada com código sanitizado; nenhum efeito foi admitido."""

    def __init__(self, code: str):
        if code not in DENIAL_CODES:
            code = "invalid_request"
        super().__init__(code)
        self.code = code


def _names(values: Iterable[str]) -> frozenset[str]:
    if isinstance(values, str):
        raise DelegationDenied("invalid_request")
    names = frozenset(values)
    if any(type(name) is not str or not 0 < len(name) <= 200 for name in names):
        raise DelegationDenied("invalid_request")
    return names


def _limits(values: Mapping[str, float]) -> Mapping[str, float]:
    if not isinstance(values, Mapping):
        raise DelegationDenied("invalid_request")
    clean = {}
    for key, value in values.items():
        if (
            type(key) is not str
            or type(value) not in (int, float)
            or not math.isfinite(value)
            or value <= 0
        ):
            raise DelegationDenied("invalid_request")
        clean[key] = float(value)
    return MappingProxyType(dict(sorted(clean.items())))


#: Orçamento do pai: teto de filhos e de segundos pesados (soma dos prazos dos
#: filhos). Fica no pai, conferido na admissão, e não passa aos filhos.
BUDGET_KEYS = frozenset({"budget_children", "budget_heavy_seconds"})


def _without_budget(limits: Mapping[str, float]) -> dict[str, float]:
    return {key: value for key, value in limits.items() if key not in BUDGET_KEYS}


def snapshot_destination(project: str, revision: str) -> str:
    """Destino canônico: a exportação atestada daquela revisão do projeto."""
    return f"snapshot:{project}:{revision}"


@dataclass(frozen=True, slots=True)
class TaskScope:
    profile: str
    tools: frozenset[str]
    destinations: frozenset[str]
    limits: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if type(self.profile) is not str or not self.profile:
            raise DelegationDenied("invalid_request")
        object.__setattr__(self, "tools", _names(self.tools))
        object.__setattr__(self, "destinations", _names(self.destinations))
        object.__setattr__(self, "limits", _limits(self.limits))

    def to_json(self) -> str:
        return json.dumps(
            {
                "profile": self.profile,
                "tools": sorted(self.tools),
                "destinations": sorted(self.destinations),
                "limits": dict(self.limits),
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )

    def digest(self) -> str:
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    @classmethod
    def from_json(cls, text: str) -> TaskScope:
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            raise DelegationDenied("invalid_request") from None
        if not isinstance(data, dict) or set(data) != {
            "profile",
            "tools",
            "destinations",
            "limits",
        }:
            raise DelegationDenied("invalid_request")
        return cls(data["profile"], data["tools"], data["destinations"], data["limits"])


@dataclass(frozen=True, slots=True)
class TaskProfile:
    """Perfil que o servidor escolhe para o filho.

    ``limits`` são tetos ajustáveis pelo backend (o menor valor vence);
    ``fixed_limits`` são impostos só no valor declarado, e um pai mais restrito
    torna o perfil indisponível.
    """

    name: str
    tools: frozenset[str]
    required_tools: frozenset[str]
    limits: Mapping[str, float]
    fixed_limits: Mapping[str, float]
    max_duration: float


SNAPSHOT_STATIC = TaskProfile(
    name="snapshot_static",
    tools=frozenset({"snapshot_capture", "static_detectors"}),
    required_tools=frozenset({"snapshot_capture", "static_detectors"}),
    limits=MappingProxyType({"timeout_seconds": 60.0}),
    # Limites da captura em `kairos_tools.authorization.LIMITS`.
    fixed_limits=MappingProxyType({"capture_bytes": float(32 << 20), "capture_entries": 4096.0}),
    max_duration=600.0,
)


def _merge_limits(
    parent: Mapping[str, float],
    ceilings: Mapping[str, float],
    fixed: Mapping[str, float],
    requested: Mapping[str, float],
) -> dict[str, float]:
    known = set(ceilings) | set(fixed)
    if set(requested) - set(ceilings) or set(parent) - known:
        raise DelegationDenied(
            "limit_denied" if set(requested) - set(ceilings) else "limit_unenforceable"
        )
    merged = {}
    for key, ceiling in ceilings.items():
        merged[key] = min(ceiling, parent.get(key, math.inf), requested.get(key, math.inf))
    for key, value in fixed.items():
        if parent.get(key, math.inf) < value:
            raise DelegationDenied("limit_unenforceable")
        merged[key] = value
    return merged


def delegate_scope(
    parent: TaskScope,
    profile: TaskProfile,
    *,
    project: str,
    revision: str,
    tools: Iterable[str] | None = None,
    destinations: Iterable[str] | None = None,
    limits: Mapping[str, float] | None = None,
) -> TaskScope:
    """Interseção pai/perfil para um filho de coleta; recusa o que sobrar."""
    allowed_tools = parent.tools & profile.tools
    wanted_tools = profile.required_tools if tools is None else _names(tools)
    if wanted_tools - allowed_tools:
        raise DelegationDenied("tool_denied")
    if not profile.required_tools <= wanted_tools:
        raise DelegationDenied("profile_unavailable")
    own = snapshot_destination(project, revision)
    wanted = frozenset({own}) if destinations is None else _names(destinations)
    # O destino próprio é obrigatório, como as ferramentas exigidas: um pedido
    # vazio não pode virar escopo sem destino que escape à checagem do pai.
    if own not in wanted or wanted - (parent.destinations & {own}):
        raise DelegationDenied("destination_denied")
    merged = _merge_limits(
        _without_budget(parent.limits), profile.limits, profile.fixed_limits, _limits(limits or {})
    )
    return TaskScope(profile.name, wanted_tools, wanted, merged)


def intersect_scopes(parent: TaskScope, child: TaskScope) -> TaskScope:
    """Interseção de dois escopos do runtime: o menor limite comum vence."""
    keys = (set(parent.limits) | set(child.limits)) - BUDGET_KEYS
    merged = {
        key: min(parent.limits.get(key, math.inf), child.limits.get(key, math.inf)) for key in keys
    }
    return TaskScope(
        child.profile,
        parent.tools & child.tools,
        parent.destinations & child.destinations,
        merged,
    )
