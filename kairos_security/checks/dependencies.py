"""Perfil `dependency_advisories`: inventário offline e consulta injetável.

O inventário lê manifestos e lockfiles da cópia autorizada em memória, sem
instalar nada e sem rede. A consulta de advisories passa por `AdvisorySource`;
sem fonte aprovada, o check fica `unavailable/not_configured`. A escolha de um
serviço externo (ex.: OSV) é decisão pendente da operadora — ver
`docs/decisoes.md`.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from kairos_filesystem.contract import FilesystemError
from kairos_security.checks.detector_contract import AuditContext, DetectorOutput, run_detector
from kairos_security.models import (
    AuditProfile,
    Category,
    CheckError,
    CheckResult,
    CheckState,
    Finding,
    SecurityReport,
    Severity,
)

INVENTORY = "dependency_inventory"
ADVISORIES = "dependency_advisories"
DETECTOR_VERSION = 1
ECOSYSTEMS = ("PyPI", "npm")
DATABASE_FORMAT = "kairos-advisories/1"
DATABASE_MAX_BYTES = 16 << 20
_SCOPE = (
    "Manifestos e lockfiles: pyproject.toml, uv.lock, requirements*.txt, package.json, package-lock.json.",
    "Somente versões travadas por lock (ou pin exato em requirements) são consultadas; nada é instalado.",
    "A consulta usa apenas a fonte de advisories aprovada; sem ela a cobertura fica indisponível.",
)
_REQUIREMENTS = re.compile(r"requirements[\w.-]*\.txt")
_PYPI_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9_~-][a-z0-9._~-]*")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+!_-]{0,63}")
_ADVISORY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{2,63}")
_SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_PIN = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*===?\s*([A-Za-z0-9.+!_-]+)\s*(?:;.*)?"
)
_HARMLESS_OPTIONS = (
    "--index-url",
    "--extra-index-url",
    "-i",
    "--trusted-host",
    "--require-hashes",
    "--prefer-binary",
    "--only-binary",
    "--no-binary",
)
_SEVERITIES = {s.value: s for s in Severity}


def _normalize(ecosystem: str, name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "PyPI" else name


@dataclass(frozen=True, slots=True, order=True)
class Package:
    ecosystem: str
    name: str
    version: str

    def __post_init__(self):
        pattern = {"PyPI": _PYPI_NAME, "npm": _NPM_NAME}.get(self.ecosystem)
        if (
            pattern is None
            or type(self.name) is not str
            or len(self.name) > 214
            or not pattern.fullmatch(self.name)
            or type(self.version) is not str
            or not _VERSION.fullmatch(self.version)
        ):
            raise ValueError("Pacote inválido.")

    @classmethod
    def of(cls, ecosystem: str, name: Any, version: Any) -> Package:
        if type(name) is not str:
            raise ValueError("Pacote inválido.")
        return cls(ecosystem, _normalize(ecosystem, name), version)


@dataclass(frozen=True, slots=True)
class Advisory:
    id: str
    package: Package
    severity: Severity

    def __post_init__(self):
        if (
            type(self.id) is not str
            or not _ADVISORY_ID.fullmatch(self.id)
            or not isinstance(self.package, Package)
            or not isinstance(self.severity, Severity)
        ):
            raise ValueError("Advisory inválido.")


class AdvisorySourceUnavailable(Exception):
    """A fonte aprovada não respondeu; a cobertura fica indisponível."""


class AdvisoryResponseError(Exception):
    """A fonte respondeu algo fora do contrato."""


class AdvisorySource(Protocol):
    source_id: str
    # Origem `https://host[:porta]` consultada, ou None para fonte local sem rede.
    egress: str | None

    def query(self, packages: Sequence[Package]) -> Sequence[Advisory]: ...


@dataclass(frozen=True, slots=True)
class LocalAdvisoryDatabase:
    """Base local de advisories (arquivo JSON), sem rede.

    Formato `kairos-advisories/1`: `{"format", "advisories": [{"id",
    "ecosystem", "name", "versions": [versões exatas], "severity"}]}`. Não
    interpreta faixas de versão: um espelho precisa enumerar as versões
    afetadas.
    """

    path: Path
    source_id: str = "local-file"
    egress: str | None = None

    def query(self, packages: Sequence[Package]) -> Sequence[Advisory]:
        try:
            with open(self.path, "rb") as handle:
                raw = handle.read(DATABASE_MAX_BYTES + 1)
        except OSError:
            raise AdvisorySourceUnavailable() from None
        if len(raw) > DATABASE_MAX_BYTES:
            raise AdvisoryResponseError()
        try:
            document = json.loads(raw)
            if (
                not isinstance(document, dict)
                or document.get("format") != DATABASE_FORMAT
                or not isinstance(document.get("advisories"), list)
            ):
                raise AdvisoryResponseError()
            wanted = set(packages)
            found = []
            for entry in document["advisories"]:
                if not isinstance(entry, dict) or not isinstance(entry.get("versions"), list):
                    raise AdvisoryResponseError()
                severity = _SEVERITIES.get(entry.get("severity"))
                ecosystem = entry.get("ecosystem")
                if severity is None or ecosystem not in ECOSYSTEMS:
                    raise AdvisoryResponseError()
                for version in entry["versions"]:
                    advisory = Advisory(
                        entry.get("id"), Package.of(ecosystem, entry.get("name"), version), severity
                    )
                    if advisory.package in wanted:
                        found.append(advisory)
        except (ValueError, TypeError):
            raise AdvisoryResponseError() from None
        return tuple(found)


@dataclass
class _Inventory:
    manifests: int = 0
    packages: set[Package] = field(default_factory=set)
    unlocked: list[str] = field(default_factory=list)
    read_error: bool = False

    @property
    def check(self) -> CheckResult:
        if self.read_error:
            error = CheckError.READ_ERROR
        elif self.unlocked:
            error = CheckError.LOCK_MISSING
        else:
            return CheckResult(INVENTORY, CheckState.COMPLETED, applicable_manifests=self.manifests)
        return CheckResult(
            INVENTORY, CheckState.PARTIAL, error, applicable_manifests=self.manifests
        )


def _location(path: str) -> str:
    return "arquivo:" + hashlib.sha256(path.encode("utf-8")).hexdigest()


def _has_lock(files: Mapping[str, bytes], path: PurePosixPath, lock: str) -> bool:
    return any(str(parent / lock).removeprefix("./") in files for parent in path.parents)


def _uv_lock(document: dict, inventory: _Inventory) -> None:
    for entry in document.get("package", []):
        if not isinstance(entry, dict):
            raise ValueError
        source = entry.get("source", {})
        if isinstance(source, dict) and {"editable", "virtual", "path", "directory"} & set(source):
            continue  # o próprio projeto ou caminho local: não é pacote publicado
        inventory.packages.add(Package.of("PyPI", entry.get("name"), entry.get("version")))


def _package_lock(document: dict, inventory: _Inventory) -> None:
    if not isinstance(document, dict):
        raise ValueError
    version = document.get("lockfileVersion")
    if version in (2, 3):
        packages = document.get("packages")
        if not isinstance(packages, dict):
            raise ValueError
        for key, entry in packages.items():
            if key == "" or (isinstance(entry, dict) and entry.get("link") is True):
                continue
            if not isinstance(entry, dict) or "node_modules/" not in key:
                raise ValueError
            name = key.rsplit("node_modules/", 1)[1]
            inventory.packages.add(Package.of("npm", name, entry.get("version")))
    elif version == 1:

        def walk(dependencies: Any) -> None:
            if not isinstance(dependencies, dict):
                raise ValueError
            for name, entry in dependencies.items():
                if not isinstance(entry, dict):
                    raise ValueError
                inventory.packages.add(Package.of("npm", name, entry.get("version")))
                walk(entry.get("dependencies", {}))

        walk(document.get("dependencies", {}))
    else:
        raise ValueError


def _requirements(text: str, inventory: _Inventory) -> bool:
    """Devolve True se todas as linhas de requisito estão fixadas por versão exata."""
    pinned = True
    for raw in text.replace("\\\n", " ").splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        line = re.sub(r"\s--hash[=\s]\S+", "", line).strip()
        if not line:
            continue
        if line.startswith("-"):
            if line.split("=", 1)[0].split()[0] not in _HARMLESS_OPTIONS:
                pinned = False  # -r/-c/-e/-f e URLs fogem do inventário
            continue
        match = _PIN.fullmatch(line)
        if match is None:
            pinned = False
            continue
        inventory.packages.add(Package.of("PyPI", match.group(1), match.group(2)))
    return pinned


def _declares_python(document: dict) -> bool:
    project = document.get("project", {})
    poetry = document.get("tool", {}).get("poetry", {})
    return bool(
        (
            isinstance(project, dict)
            and (project.get("dependencies") or project.get("optional-dependencies"))
        )
        or document.get("dependency-groups")
        or (isinstance(poetry, dict) and poetry.get("dependencies"))
    )


def _declares_npm(document: dict) -> bool:
    return any(
        document.get(key)
        for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
    )


def inventory_files(files: Mapping[str, bytes]) -> _Inventory:
    """Lê manifestos/lockfiles reconhecidos sem executar nem instalar nada."""
    inventory = _Inventory()
    for path in sorted(files):
        relative = PurePosixPath(path)
        name = relative.name
        kind = (
            name
            if name in ("pyproject.toml", "uv.lock", "package.json", "package-lock.json")
            else "requirements"
            if _REQUIREMENTS.fullmatch(name)
            else None
        )
        if kind is None:
            continue
        inventory.manifests += 1
        try:
            text = files[path].decode("utf-8")
            if kind == "pyproject.toml":
                document = tomllib.loads(text)
                if _declares_python(document) and not _has_lock(files, relative, "uv.lock"):
                    inventory.unlocked.append(path)
            elif kind == "uv.lock":
                _uv_lock(tomllib.loads(text), inventory)
            elif kind == "package.json":
                document = json.loads(text)
                if not isinstance(document, dict):
                    raise ValueError
                if _declares_npm(document) and not _has_lock(files, relative, "package-lock.json"):
                    inventory.unlocked.append(path)
            elif kind == "package-lock.json":
                _package_lock(json.loads(text), inventory)
            elif not _requirements(text, inventory):
                inventory.unlocked.append(path)
        except (UnicodeDecodeError, ValueError, TypeError, AttributeError, RecursionError):
            inventory.read_error = True
    return inventory


def _unlocked_finding(path: str) -> Finding:
    return Finding(
        id="SEC-DEP-002",
        title="Dependências sem versão travada",
        description="Manifesto declara dependências sem lockfile suportado ou pin exato.",
        severity=Severity.MEDIUM,
        category=Category.DEPENDENCIES,
        file_path=_location(path),
        remediation="Gerar e versionar o lockfile (uv.lock / package-lock.json) ou fixar versões.",
        detector=INVENTORY,
        detector_version=DETECTOR_VERSION,
        confidence="high",
    )


def _advisory_finding(advisory: Advisory, source_id: str) -> Finding:
    package = advisory.package
    subject = f"{package.ecosystem} {package.name} {package.version}"
    return Finding(
        id="SEC-DEP-001",
        title=f"{advisory.id} em {subject}",
        description=f"Dependência {subject}: advisory {advisory.id} (fonte {source_id}).",
        severity=advisory.severity,
        category=Category.DEPENDENCIES,
        remediation="Atualizar para uma versão não afetada e regenerar o lockfile.",
        detector=ADVISORIES,
        detector_version=DETECTOR_VERSION,
        confidence="high",
    )


@dataclass(frozen=True, slots=True)
class DependencyDetector:
    source: AdvisorySource | None
    check_ids: tuple[str, ...] = (INVENTORY, ADVISORIES)

    def run(self, snapshot: Mapping[str, bytes], context: AuditContext) -> DetectorOutput:
        inventory = inventory_files(snapshot)
        findings = [_unlocked_finding(path) for path in inventory.unlocked]
        inventory_check = inventory.check
        if inventory.manifests == 0:
            advisories = CheckResult(ADVISORIES, CheckState.NOT_APPLICABLE)
            return DetectorOutput((inventory_check, advisories), tuple(findings))
        advisories, matched = self._query(inventory, context)
        findings.extend(matched)
        if (
            advisories.state is CheckState.COMPLETED
            and inventory_check.state is not CheckState.COMPLETED
        ):
            advisories = CheckResult(ADVISORIES, CheckState.PARTIAL, inventory_check.error)
        return DetectorOutput((inventory_check, advisories), tuple(findings))

    def _query(
        self, inventory: _Inventory, context: AuditContext
    ) -> tuple[CheckResult, list[Finding]]:
        source = self.source
        source_id = getattr(source, "source_id", None)
        if (
            source is None
            or type(source_id) is not str
            or not _SOURCE_ID.fullmatch(source_id)
            or not context.allows(getattr(source, "egress", None))
        ):
            return CheckResult(ADVISORIES, CheckState.UNAVAILABLE, CheckError.NOT_CONFIGURED), []
        packages = tuple(sorted(inventory.packages))
        if not packages:
            return CheckResult(ADVISORIES, CheckState.COMPLETED), []
        try:
            response = source.query(packages)
            advisories = _validated(response, set(packages))
        except AdvisorySourceUnavailable:
            return (
                CheckResult(ADVISORIES, CheckState.UNAVAILABLE, CheckError.SOURCE_UNAVAILABLE),
                [],
            )
        except AdvisoryResponseError:
            return CheckResult(ADVISORIES, CheckState.FAILED, CheckError.INVALID_RESULT), []
        except Exception:  # noqa: BLE001 - mensagem da fonte pode conter dado sensível
            return CheckResult(ADVISORIES, CheckState.FAILED, CheckError.COLLECTION_ERROR), []
        findings = [_advisory_finding(a, source_id) for a in advisories]
        return CheckResult(ADVISORIES, CheckState.COMPLETED), findings


def _validated(response: Iterable[Any], queried: set[Package]) -> list[Advisory]:
    if isinstance(response, (str, bytes, Mapping)) or not isinstance(response, Iterable):
        raise AdvisoryResponseError()
    advisories = {}
    for advisory in response:
        if not isinstance(advisory, Advisory) or advisory.package not in queried:
            raise AdvisoryResponseError()
        advisories[(advisory.id, advisory.package)] = advisory
    return [advisories[key] for key in sorted(advisories)]


def audit_dependencies(
    snapshot: Any, context: AuditContext, *, source: AdvisorySource | None
) -> SecurityReport:
    """Perfil `dependency_advisories` sobre a entrega da autoridade de leitura."""
    from kairos_security.snapshot import _identity, _inventory

    started = time.monotonic()
    report = SecurityReport(
        "(exportação não atestada)",
        profile=AuditProfile.DEPENDENCY_ADVISORIES,
        scope_notes=_SCOPE,
    )
    try:
        report.target, report.target_revision = _identity(snapshot)
        if (context.target, context.revision) != (report.target, report.target_revision):
            raise ValueError("Contexto não corresponde à exportação.")
        files = _inventory(snapshot)
    except (FilesystemError, ValueError, TypeError, AttributeError):
        report.checks = (
            CheckResult(INVENTORY, CheckState.FAILED, CheckError.INVALID_RESULT),
            CheckResult(ADVISORIES, CheckState.UNAVAILABLE, CheckError.TARGET_UNAVAILABLE),
        )
    else:
        output = run_detector(DependencyDetector(source), files, context)
        report.checks = output.checks
        report.findings = list(output.findings)
    report.duration_ms = round((time.monotonic() - started) * 1000, 2)
    return report
