"""Perfil `dependency_advisories`: inventário offline e consulta injetável.

O inventário lê manifestos e lockfiles da cópia autorizada em memória, sem
instalar nada e sem rede. A consulta de advisories passa por `AdvisorySource`;
sem fonte aprovada, o check fica `unavailable/not_configured`. A escolha de um
serviço externo (ex.: OSV) é decisão pendente da operadora — ver
`docs/decisoes.md` (D-SEC.E13).

Regra de escopo do lock: um manifesto é travado pelo lock do próprio
diretório ou, num workspace explícito (`[tool.uv.workspace] members` /
`package.json` `workspaces`), pelo lock da raiz que o declara como membro.
Lock de ancestral arbitrário não trava subprojeto. Toda dependência declarada
precisa aparecer no lock que a trava.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from fnmatch import fnmatchcase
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
    "Inventário: pyproject.toml, uv.lock, requirements/constraints em .txt, package.json, package-lock.json.",
    "Manifestos conhecidos sem suporte (setup.py, Pipfile, poetry.lock, yarn.lock, go.mod, Cargo.toml…) reduzem a cobertura; ecossistemas fora da lista não são reconhecidos.",
    "Somente versões travadas por lock do próprio projeto/workspace (ou pin exato) são consultadas; nada é instalado.",
    "A consulta usa apenas a fonte de advisories aprovada; sem ela a cobertura fica indisponível.",
)
_REQUIREMENTS = re.compile(r"(?:.*[-_.])?(?:requirements|constraints)(?:[-_.].*)?\.txt", re.I)
_REQUIREMENTS_IN = re.compile(r"(?:.*[-_.])?requirements(?:[-_.].*)?\.in", re.I)
# Importa o sistema de build: só então um setup.py é manifesto de pacote.
_SETUPTOOLS = re.compile(r"^\s*(?:from|import)\s+(?:setuptools|distutils)\b", re.M)
_UNSUPPORTED = frozenset(
    {
        "setup.cfg",
        "pipfile",
        "pipfile.lock",
        "poetry.lock",
        "pdm.lock",
        "environment.yml",
        "environment.yaml",
        "yarn.lock",
        "pnpm-lock.yaml",
        "npm-shrinkwrap.json",
        "bun.lock",
        "bun.lockb",
        "deno.json",
        "deno.lock",
        "go.mod",
        "go.sum",
        "cargo.toml",
        "cargo.lock",
        "gemfile",
        "gemfile.lock",
        "composer.json",
        "composer.lock",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "mix.exs",
        "package.swift",
    }
)
_PYPI_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]*/)?[A-Za-z0-9_~-][A-Za-z0-9._~-]*")
_NPM_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")
_ADVISORY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{2,63}")
_SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_GENERATED = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?")
_DB_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,63}")
_REQUIREMENT_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")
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
_PEP440 = re.compile(
    r"""v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)
    (?:[-_.]?(?P<pre_l>alpha|a|beta|b|preview|pre|c|rc)[-_.]?(?P<pre_n>[0-9]+)?)?
    (?:-(?P<post_n1>[0-9]+)|[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?)?
    (?:[-_.]?(?P<dev_l>dev)[-_.]?(?P<dev_n>[0-9]+)?)?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?""",
    re.VERBOSE | re.IGNORECASE,
)
_PRE = {
    "alpha": "a",
    "a": "a",
    "beta": "b",
    "b": "b",
    "c": "rc",
    "pre": "rc",
    "preview": "rc",
    "rc": "rc",
}
_SEVERITIES = {s.value: s for s in Severity}
_SEVERITY_RANK = {s: i for i, s in enumerate(reversed(tuple(Severity)))}
_MISSING = object()


def pep440_canonical(version: str) -> str:
    """Forma canônica PEP 440 para igualdade exata (sem dependência externa)."""
    match = _PEP440.fullmatch(version.strip()) if type(version) is str else None
    if match is None:
        raise ValueError("Versão PEP 440 inválida.")
    release = [int(part) for part in match["release"].split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    text = ".".join(map(str, release))
    if match["epoch"] and int(match["epoch"]):
        text = f"{int(match['epoch'])}!{text}"
    if match["pre_l"]:
        text += f"{_PRE[match['pre_l'].lower()]}{int(match['pre_n'] or 0)}"
    if match["post_n1"] is not None or match["post_l"]:
        text += f".post{int(match['post_n1'] or match['post_n2'] or 0)}"
    if match["dev_l"]:
        text += f".dev{int(match['dev_n'] or 0)}"
    if match["local"]:
        text += "+" + re.sub(r"[-_]", ".", match["local"].lower())
    return text


def _normalize_name(ecosystem: str, name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "PyPI" else name


def _valid_name(ecosystem: str, name: Any) -> bool:
    pattern = {"PyPI": _PYPI_NAME, "npm": _NPM_NAME}.get(ecosystem)
    return (
        pattern is not None
        and type(name) is str
        and len(name) <= 214
        and pattern.fullmatch(_normalize_name(ecosystem, name)) is not None
    )


@dataclass(frozen=True, slots=True, order=True)
class Package:
    """Pacote publicado; nome e versão PyPI são normalizados (PEP 503/440)."""

    ecosystem: str
    name: str
    version: str

    def __post_init__(self):
        if not _valid_name(self.ecosystem, self.name) or type(self.version) is not str:
            raise ValueError("Pacote inválido.")
        object.__setattr__(self, "name", _normalize_name(self.ecosystem, self.name))
        if self.ecosystem == "PyPI":
            object.__setattr__(self, "version", pep440_canonical(self.version))
        elif not _NPM_VERSION.fullmatch(self.version):
            raise ValueError("Pacote inválido.")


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


def _past_date(value: str) -> bool:
    """Data real e não futura. A idade máxima aceitável é decisão da operadora."""
    try:
        if "T" in value:
            moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            return moment <= datetime.now(UTC)
        return date.fromisoformat(value) <= datetime.now(UTC).date()
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class SourceProvenance:
    """Identifica a base efetivamente consultada (registrada mesmo sem achados)."""

    source_id: str
    digest: str
    generated_at: str
    version: str

    def __post_init__(self):
        if not (
            type(self.source_id) is str
            and _SOURCE_ID.fullmatch(self.source_id)
            and type(self.digest) is str
            and _DIGEST.fullmatch(self.digest)
            and type(self.generated_at) is str
            and _GENERATED.fullmatch(self.generated_at)
            and _past_date(self.generated_at)
            and type(self.version) is str
            and _DB_VERSION.fullmatch(self.version)
        ):
            raise ValueError("Proveniência inválida.")

    @property
    def note(self) -> str:
        return (
            f"Fonte de advisories: {self.source_id} versão {self.version}, "
            f"gerada em {self.generated_at}, {self.digest}."
        )


@dataclass(frozen=True, slots=True)
class AdvisoryResponse:
    advisories: tuple[Advisory, ...]
    provenance: SourceProvenance


class AdvisorySourceUnavailable(Exception):
    """A fonte aprovada não respondeu; a cobertura fica indisponível."""


class AdvisoryResponseError(Exception):
    """A fonte respondeu algo fora do contrato."""


class AdvisorySource(Protocol):
    source_id: str
    # Obrigatório e explícito: origem `https://host[:porta]` consultada, ou
    # None para fonte local sem rede. Ausente = fonte recusada.
    egress: str | None

    def query(self, packages: Sequence[Package]) -> AdvisoryResponse: ...


@dataclass(frozen=True, slots=True)
class LocalAdvisoryDatabase:
    """Base local de advisories (arquivo JSON), sem rede.

    Formato `kairos-advisories/1`: `{"format", "generated_at",
    "database_version", "advisories": [{"id", "ecosystem", "name",
    "versions": [versões exatas], "severity"}]}`. Não interpreta faixas de
    versão: um espelho precisa enumerar as versões afetadas.
    """

    path: Path
    source_id: str = "local-file"
    egress: str | None = None

    def query(self, packages: Sequence[Package]) -> AdvisoryResponse:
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
            provenance = SourceProvenance(
                self.source_id,
                "sha256:" + hashlib.sha256(raw).hexdigest(),
                document.get("generated_at"),
                document.get("database_version"),
            )
            wanted = set(packages)
            found = []
            for entry in document["advisories"]:
                found.extend(a for a in _entry_advisories(entry) if a.package in wanted)
        except (ValueError, TypeError):
            raise AdvisoryResponseError() from None
        return AdvisoryResponse(tuple(found), provenance)


def _entry_advisories(entry: Any) -> list[Advisory]:
    """Valida a entrada inteira — inclusive com `versions: []`."""
    if not isinstance(entry, dict) or not isinstance(entry.get("versions"), list):
        raise ValueError
    severity = _SEVERITIES.get(entry.get("severity"))
    ecosystem = entry.get("ecosystem")
    advisory_id = entry.get("id")
    if (
        severity is None
        or ecosystem not in ECOSYSTEMS
        or not _valid_name(ecosystem, entry.get("name"))
        or type(advisory_id) is not str
        or not _ADVISORY_ID.fullmatch(advisory_id)
    ):
        raise ValueError
    return [
        Advisory(advisory_id, Package(ecosystem, entry["name"], version), severity)
        for version in entry["versions"]
    ]


@dataclass
class _Inventory:
    manifests: int = 0
    packages: set[Package] = field(default_factory=set)
    unlocked: list[str] = field(default_factory=list)
    divergent: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    read_error: bool = False

    def add(self, package: Package) -> None:
        """Versão PyPI com rótulo local também consulta a versão pública (PEP 440)."""
        self.packages.add(package)
        if package.ecosystem == "PyPI" and "+" in package.version:
            public = package.version.split("+", 1)[0]
            self.packages.add(Package("PyPI", package.name, public))

    @property
    def check(self) -> CheckResult:
        for condition, error in (
            (self.read_error, CheckError.READ_ERROR),
            (self.unsupported, CheckError.UNSUPPORTED_MANIFEST),
            (self.divergent, CheckError.LOCK_DIVERGENT),
            (self.unlocked, CheckError.LOCK_MISSING),
        ):
            if condition:
                return CheckResult(
                    INVENTORY, CheckState.PARTIAL, error, applicable_manifests=self.manifests
                )
        return CheckResult(INVENTORY, CheckState.COMPLETED, applicable_manifests=self.manifests)


def _location(path: str) -> str:
    return "arquivo:" + hashlib.sha256(path.encode("utf-8")).hexdigest()


def _kind(path: PurePosixPath) -> str | None:
    name = path.name.lower()
    in_requirements_dir = path.parent.name.lower() == "requirements"
    if name in ("pyproject.toml", "uv.lock", "package.json", "package-lock.json"):
        return name
    if name == "setup.py":
        return "setup.py"
    if _REQUIREMENTS.fullmatch(name) or (in_requirements_dir and name.endswith(".txt")):
        return "requirements"
    if (
        name in _UNSUPPORTED
        or _REQUIREMENTS_IN.fullmatch(name)
        or (in_requirements_dir and name.endswith(".in"))
    ):
        return "unsupported"
    return None


def _member(root: PurePosixPath, directory: PurePosixPath, patterns: Any) -> bool:
    """`directory` é membro explícito do workspace com raiz `root`."""
    if not isinstance(patterns, list) or any(type(p) is not str for p in patterns):
        return False
    if root == directory or not directory.is_relative_to(root):
        return False
    parts = directory.relative_to(root).parts
    for pattern in patterns:
        segments = PurePosixPath(pattern).parts
        if len(segments) == len(parts) and all(
            fnmatchcase(part, segment) for part, segment in zip(parts, segments, strict=True)
        ):
            return True
    return False


def _uv_workspace(document: dict) -> tuple[Any, Any]:
    workspace = document.get("tool", {}).get("uv", {}).get("workspace")
    if not isinstance(workspace, dict):
        return None, None
    return workspace.get("members"), workspace.get("exclude", [])


def _npm_workspace(document: dict) -> Any:
    workspaces = document.get("workspaces")
    if isinstance(workspaces, dict):
        return workspaces.get("packages")
    return workspaces


class _Collector:
    """Duas fases: locks e raízes de workspace primeiro, manifestos depois."""

    def __init__(self, files: Mapping[str, bytes]):
        self.files = files
        self.inventory = _Inventory()
        self.uv_locks: dict[PurePosixPath, set[str]] = {}
        self.npm_locks: dict[PurePosixPath, set[str]] = {}
        self.pyprojects: dict[PurePosixPath, dict] = {}
        self.package_jsons: dict[PurePosixPath, dict] = {}

    def text(self, path: str) -> str:
        return self.files[path].decode("utf-8")

    def collect(self) -> _Inventory:
        entries = []
        setups: list[tuple[str, PurePosixPath]] = []
        for path in sorted(self.files):
            relative = PurePosixPath(path)
            kind = _kind(relative)
            if kind is None:
                continue
            if kind == "setup.py":
                setups.append((path, relative))
                continue
            self.inventory.manifests += 1
            if kind == "unsupported":
                self.inventory.unsupported.append(path)
                continue
            try:
                entries.append((path, relative, kind, self.parse(kind, relative, path)))
            except (UnicodeDecodeError, ValueError, TypeError, AttributeError, RecursionError):
                self.inventory.read_error = True
        for path, relative in setups:
            if self.setup_is_manifest(path, relative):
                self.inventory.manifests += 1
                self.inventory.unsupported.append(path)
        for path, relative, kind, document in entries:
            try:
                self.evaluate(path, relative, kind, document)
            except (ValueError, TypeError, AttributeError):
                self.inventory.read_error = True
        return self.inventory

    def parse(self, kind: str, relative: PurePosixPath, path: str) -> Any:
        if kind in ("pyproject.toml", "uv.lock"):
            document = tomllib.loads(self.text(path))
        elif kind in ("package.json", "package-lock.json"):
            document = json.loads(self.text(path))
            if not isinstance(document, dict):
                raise ValueError
        else:
            return self.text(path)
        if kind == "pyproject.toml":
            self.pyprojects[relative.parent] = document
        elif kind == "package.json":
            self.package_jsons[relative.parent] = document
        elif kind == "uv.lock":
            self.uv_locks[relative.parent] = _uv_lock(document, self.inventory)
        else:
            self.npm_locks[relative.parent] = _package_lock(document, self.inventory)
        return document

    def evaluate(self, path: str, relative: PurePosixPath, kind: str, document: Any) -> None:
        if kind == "requirements":
            if not _requirements(document, self.inventory):
                self.inventory.unlocked.append(path)
        elif kind == "pyproject.toml":
            dynamic = document.get("project", {}).get("dynamic", [])
            if not isinstance(dynamic, list):
                raise ValueError
            if {"dependencies", "optional-dependencies"} & set(dynamic):
                self.inventory.unsupported.append(path)
                return
            declared = _python_declared(document)
            self.correlate(path, declared, bool(declared), self.python_lock(relative.parent))
        elif kind == "package.json":
            declared, needs_lock = _npm_declared(document)
            self.correlate(path, declared, needs_lock, self.npm_lock(relative.parent))

    def setup_is_manifest(self, path: str, relative: PurePosixPath) -> bool:
        """`setup.py` só é manifesto de pacote se houver evidência; nunca é executado.

        Pacote com `[project]` estático no `pyproject.toml` irmão declara as
        dependências lá (o setup.py é shim). Sem isso, é manifesto se tiver
        `setup.cfg`/`pyproject.toml` irmão ou importar setuptools/distutils.
        """
        siblings = {
            PurePosixPath(other).name.lower()
            for other in self.files
            if PurePosixPath(other).parent == relative.parent
        }
        pyproject = self.pyprojects.get(relative.parent)
        if pyproject is not None:
            project = pyproject.get("project")
            dynamic = project.get("dynamic", []) if isinstance(project, dict) else []
            if (
                isinstance(project, dict)
                and isinstance(dynamic, list)
                and "dependencies" not in dynamic
            ):
                return False
        if "setup.cfg" in siblings or "pyproject.toml" in siblings:
            return True
        try:
            text = self.text(path)
        except UnicodeDecodeError:
            return True  # ilegível: na dúvida, cobertura reduzida
        return _SETUPTOOLS.search(text) is not None

    def correlate(
        self, path: str, declared: set[str], needs_lock: bool, locked: set[str] | None
    ) -> None:
        if not needs_lock:
            return
        if locked is None:
            self.inventory.unlocked.append(path)
        elif not declared <= locked:
            self.inventory.divergent.append(path)

    def python_lock(self, directory: PurePosixPath) -> set[str] | None:
        if directory in self.uv_locks:
            return self.uv_locks[directory]
        for root in directory.parents:
            members, exclude = _uv_workspace(self.pyprojects.get(root, {}))
            if (
                root in self.uv_locks
                and _member(root, directory, members)
                and not _member(root, directory, exclude)
            ):
                return self.uv_locks[root]
        return None

    def npm_lock(self, directory: PurePosixPath) -> set[str] | None:
        if directory in self.npm_locks:
            return self.npm_locks[directory]
        for root in directory.parents:
            patterns = _npm_workspace(self.package_jsons.get(root, {}))
            if not isinstance(patterns, list) or any(type(p) is not str for p in patterns):
                continue
            include = [p for p in patterns if not p.startswith("!")]
            exclude = [p[1:] for p in patterns if p.startswith("!")]
            if (
                root in self.npm_locks
                and _member(root, directory, include)
                and not _member(root, directory, exclude)
            ):
                return self.npm_locks[root]
        return None


def _uv_lock(document: dict, inventory: _Inventory) -> set[str]:
    """Pacotes publicados vão para a consulta; todos os nomes, para a correlação."""
    names = set()
    entries = document.get("package", [])
    if not isinstance(entries, list):
        raise ValueError
    for entry in entries:
        if not isinstance(entry, dict) or not _valid_name("PyPI", entry.get("name")):
            raise ValueError
        names.add(_normalize_name("PyPI", entry["name"]))
        source = entry.get("source", {})
        if isinstance(source, dict) and {"editable", "virtual", "path", "directory"} & set(source):
            continue  # o próprio projeto ou caminho local: não é pacote publicado
        inventory.add(Package("PyPI", entry["name"], entry.get("version")))
    return names


def _npm_alias(name: str, version: Any) -> tuple[str, Any]:
    if type(version) is str and version.startswith("npm:"):
        target, _, real_version = version[4:].rpartition("@")
        return target, real_version
    return name, version


def _package_lock(document: dict, inventory: _Inventory) -> set[str]:
    names = set()
    version = document.get("lockfileVersion")
    if version in (2, 3):
        packages = document.get("packages")
        if not isinstance(packages, dict):
            raise ValueError
        for key, entry in packages.items():
            if not isinstance(entry, dict):
                raise ValueError
            if "node_modules/" not in key:
                continue  # raiz ou membro de workspace: projeto local, não publicado
            name = key.rsplit("node_modules/", 1)[1]
            names.add(name)
            if entry.get("link") is True:
                continue
            real = entry.get("name", name)
            inventory.add(Package("npm", real, entry.get("version")))
    elif version == 1:

        def walk(dependencies: Any) -> None:
            if not isinstance(dependencies, dict):
                raise ValueError
            for name, entry in dependencies.items():
                if not isinstance(entry, dict):
                    raise ValueError
                names.add(name)
                real, real_version = _npm_alias(name, entry.get("version"))
                inventory.add(Package("npm", real, real_version))
                walk(entry.get("dependencies", {}))

        walk(document.get("dependencies", {}))
    else:
        raise ValueError
    return names


def _requirement_names(values: Any) -> set[str]:
    if not isinstance(values, list):
        raise ValueError
    names = set()
    for value in values:
        if isinstance(value, dict) and set(value) == {"include-group"}:
            continue  # PEP 735: referência a outro grupo, já contado nele
        match = _REQUIREMENT_NAME.match(value) if type(value) is str else None
        if match is None:
            raise ValueError
        names.add(_normalize_name("PyPI", match[1]))
    return names


def _table_names(table: Any) -> set[str]:
    if not isinstance(table, dict):
        raise ValueError
    return {_normalize_name("PyPI", name) for name in table if name != "python"}


def _python_declared(document: dict) -> set[str]:
    """Nomes declarados em todas as chaves de dependência reconhecidas."""
    project = document.get("project", {})
    tool = document.get("tool", {})
    poetry = tool.get("poetry", {})
    declared = _requirement_names(project.get("dependencies", []))
    optional = project.get("optional-dependencies", {})
    groups = document.get("dependency-groups", {})
    if not isinstance(optional, dict) or not isinstance(groups, dict):
        raise ValueError
    for values in (*optional.values(), *groups.values()):
        declared |= _requirement_names(values)
    declared |= _requirement_names(tool.get("uv", {}).get("dev-dependencies", []))
    pdm_groups = tool.get("pdm", {}).get("dev-dependencies", {})
    hatch_envs = tool.get("hatch", {}).get("envs", {})
    if not isinstance(pdm_groups, dict) or not isinstance(hatch_envs, dict):
        raise ValueError
    for values in pdm_groups.values():
        declared |= _requirement_names(values)
    for env in hatch_envs.values():
        if not isinstance(env, dict):
            raise ValueError
        for key in ("dependencies", "extra-dependencies"):
            declared |= _requirement_names(env.get(key, []))
    declared |= _table_names(poetry.get("dependencies", {}))
    declared |= _table_names(poetry.get("dev-dependencies", {}))
    poetry_groups = poetry.get("group", {})
    if not isinstance(poetry_groups, dict):
        raise ValueError
    for group in poetry_groups.values():
        if not isinstance(group, dict):
            raise ValueError
        declared |= _table_names(group.get("dependencies", {}))
    return declared


def _npm_declared(document: dict) -> tuple[set[str], bool]:
    declared = set()
    for key in ("dependencies", "devDependencies", "optionalDependencies"):
        table = document.get(key, {})
        if not isinstance(table, dict):
            raise ValueError
        declared |= set(table)
    # peerDependencies não entram na correlação (podem ser opcionais), mas
    # ainda exigem um lock que trave o projeto.
    peers = document.get("peerDependencies", {})
    if not isinstance(peers, dict):
        raise ValueError
    return declared, bool(declared or peers)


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
        inventory.add(Package("PyPI", match.group(1), match.group(2)))
    return pinned


def inventory_files(files: Mapping[str, bytes]) -> _Inventory:
    """Lê manifestos/lockfiles reconhecidos sem executar nem instalar nada."""
    return _Collector(files).collect()


def _path_finding(path: str, id_: str, title: str, description: str, severity: Severity) -> Finding:
    return Finding(
        id=id_,
        title=title,
        description=description,
        severity=severity,
        category=Category.DEPENDENCIES,
        file_path=_location(path),
        remediation="Travar as dependências num lockfile suportado do próprio projeto.",
        detector=INVENTORY,
        detector_version=DETECTOR_VERSION,
        confidence="high",
    )


def _inventory_findings(inventory: _Inventory) -> list[Finding]:
    return [
        *(
            _path_finding(
                p,
                "SEC-DEP-002",
                "Dependências sem versão travada",
                "Manifesto declara dependências sem lockfile do projeto ou pin exato.",
                Severity.MEDIUM,
            )
            for p in inventory.unlocked
        ),
        *(
            _path_finding(
                p,
                "SEC-DEP-003",
                "Dependência declarada ausente do lock",
                "O lockfile que trava o projeto não contém todas as dependências declaradas.",
                Severity.MEDIUM,
            )
            for p in inventory.divergent
        ),
        *(
            _path_finding(
                p,
                "SEC-DEP-004",
                "Manifesto sem suporte no inventário",
                "Manifesto ou lockfile de formato conhecido, mas não analisado por este perfil.",
                Severity.INFO,
            )
            for p in inventory.unsupported
        ),
    ]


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
        findings = _inventory_findings(inventory)
        inventory_check = inventory.check
        if inventory.manifests == 0:
            advisories = CheckResult(ADVISORIES, CheckState.NOT_APPLICABLE)
            return DetectorOutput((inventory_check, advisories), tuple(findings))
        advisories, matched, notes = self._query(inventory, context)
        findings.extend(matched)
        if (
            advisories.state is CheckState.COMPLETED
            and inventory_check.state is not CheckState.COMPLETED
        ):
            advisories = CheckResult(ADVISORIES, CheckState.PARTIAL, inventory_check.error)
        return DetectorOutput((inventory_check, advisories), tuple(findings), notes)

    def _query(
        self, inventory: _Inventory, context: AuditContext
    ) -> tuple[CheckResult, list[Finding], tuple[str, ...]]:
        source = self.source
        source_id = getattr(source, "source_id", None)
        egress = getattr(source, "egress", _MISSING)
        if (
            source is None
            or type(source_id) is not str
            or not _SOURCE_ID.fullmatch(source_id)
            or not (egress is None or type(egress) is str)
            or not context.allows(egress)
        ):
            unavailable = CheckResult(ADVISORIES, CheckState.UNAVAILABLE, CheckError.NOT_CONFIGURED)
            return unavailable, [], ()
        packages = tuple(sorted(inventory.packages))
        if not packages:
            return CheckResult(ADVISORIES, CheckState.COMPLETED), [], ()
        try:
            response = source.query(packages)
            advisories = _validated(response, set(packages), source_id)
        except AdvisorySourceUnavailable:
            failure = CheckResult(ADVISORIES, CheckState.UNAVAILABLE, CheckError.SOURCE_UNAVAILABLE)
            return failure, [], ()
        except AdvisoryResponseError:
            return CheckResult(ADVISORIES, CheckState.FAILED, CheckError.INVALID_RESULT), [], ()
        except Exception:  # noqa: BLE001 - mensagem da fonte pode conter dado sensível
            return CheckResult(ADVISORIES, CheckState.FAILED, CheckError.COLLECTION_ERROR), [], ()
        findings = [_advisory_finding(a, source_id) for a in advisories]
        return CheckResult(ADVISORIES, CheckState.COMPLETED), findings, (response.provenance.note,)


def _validated(response: Any, queried: set[Package], source_id: str) -> list[Advisory]:
    """Contrato da resposta; advisory repetido fica com a maior severidade."""
    if (
        not isinstance(response, AdvisoryResponse)
        or not isinstance(response.provenance, SourceProvenance)
        or response.provenance.source_id != source_id
        or not isinstance(response.advisories, Iterable)
        or isinstance(response.advisories, (str, bytes, Mapping))
    ):
        raise AdvisoryResponseError()
    advisories: dict[tuple[str, Package], Advisory] = {}
    for advisory in response.advisories:
        if not isinstance(advisory, Advisory) or advisory.package not in queried:
            raise AdvisoryResponseError()
        key = (advisory.id, advisory.package)
        current = advisories.get(key)
        if current is None or _SEVERITY_RANK[advisory.severity] > _SEVERITY_RANK[current.severity]:
            advisories[key] = advisory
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
        report.scope_notes = (*_SCOPE, *output.notes)
    report.duration_ms = round((time.monotonic() - started) * 1000, 2)
    return report
