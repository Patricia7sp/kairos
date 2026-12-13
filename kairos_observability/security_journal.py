"""Armazenamento privado e limitado dos eventos de segurança.

Fica ao lado do diário operacional (``logs/``), em ``logs/security/``, com
arquivos por dia UTC. O diário operacional gira por tamanho e descarta sem
aviso; eventos de segurança precisam de retenção por idade, teto, aviso antes
do descarte e hold de incidente, por isso têm armazenamento próprio (ver
``docs/decisoes.md``). O conteúdo de cada linha é validado por
``kairos_security.events``; este módulo só garante privacidade, teto,
orçamento por origem e durabilidade.

Orçamento (D-E1.6.EVENTS):

- ``anonymous``: negações globais disparáveis sem credencial vão para
  ``events-AAAAMMDD.anon.jsonl`` e não passam de ``ANONYMOUS_DENIAL_SHARE``
  do teto.
- ``summary``: resumos de supressão vão para os mesmos arquivos ``.anon`` e
  usam o restante de ``ANONYMOUS_SHARE``; nunca o espaço vinculado nem a folga.
- ``web_auth``: recusas de autenticação da Web (``auth.denied``) têm arquivo
  (``.auth``) e orçamento próprios, ``WEB_AUTH_SHARE`` do teto; esgotá-lo não
  afeta as demais negações anônimas.
- ``bound``: os demais eventos usam o teto inteiro; ao menos
  ``1 - ANONYMOUS_SHARE - WEB_AUTH_SHARE`` do teto fica, portanto, fora do
  alcance de tráfego sem credencial.
- ``operational``: só avisos e descartes de retenção podem usar a folga fixa
  acima do teto, para que o diário cheio ainda consiga avisar e descartar.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from kairos_observability.service_events import _directory, _locked, _write_all

__all__ = [
    "ANONYMOUS_DENIAL_SHARE",
    "ANONYMOUS_SHARE",
    "MAX_LINE_BYTES",
    "OPERATIONAL_HEADROOM",
    "WEB_AUTH_SHARE",
    "AnonymousBudgetExhausted",
    "RetentionPolicy",
    "StorageFull",
    "append_line",
    "journal_status",
    "load_retention_policy",
    "read_degradation",
    "read_segments",
    "record_degradation",
    "reference_digest",
    "reset_degradation",
]

MAX_LINE_BYTES = 4096
ANONYMOUS_SHARE = 0.25
ANONYMOUS_DENIAL_SHARE = 0.20
WEB_AUTH_SHARE = 0.10
OPERATIONAL_HEADROOM = 64 * 1024
_SUBDIR = "security"
_FILE = re.compile(r"(?:events-(\d{8})(\.anon|\.auth)?\.jsonl|quarantine-(\d{8})\.partial)")
_KEY = "reference.key"
_DEGRADATION = "degradation.json"
_READ_CEILING = 64 * 1024 * 1024
_MIN_BYTES = 64 * 1024
_MAX_STATE_BYTES = 64 * 1024

Pool = Literal["anonymous", "summary", "web_auth", "bound", "operational"]


class StorageFull(Exception):
    """O teto configurado seria ultrapassado; nada foi gravado."""


class AnonymousBudgetExhausted(StorageFull):
    """A fração do teto reservada a tráfego anônimo acabou; nada foi gravado."""


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Retenção proposta pela SPEC: 30 dias, com teto e aviso antes do descarte."""

    days: int = 30
    max_bytes: int = 8 * 1024 * 1024
    warn_lead: timedelta = timedelta(days=1)
    #: Fração do teto a partir da qual os segmentos mais antigos são avisados.
    pressure_ratio: float = 0.8

    def __post_init__(self) -> None:
        if type(self.days) is not int or not 1 <= self.days <= 3650:
            raise ValueError("retention_days inválido")
        if type(self.max_bytes) is not int or not _MIN_BYTES <= self.max_bytes <= _READ_CEILING:
            raise ValueError("max_bytes inválido")
        if (
            not isinstance(self.warn_lead, timedelta)
            or self.warn_lead <= timedelta(0)
            or self.warn_lead > timedelta(days=self.days)
        ):
            raise ValueError("warn_lead inválido")
        if not 0.1 <= self.pressure_ratio < 1:
            raise ValueError("pressure_ratio inválido")

    @property
    def anonymous_budget(self) -> int:
        """Total dos arquivos ``.anon``: negações anônimas e resumos."""
        return int(self.max_bytes * ANONYMOUS_SHARE)

    @property
    def web_auth_budget(self) -> int:
        """Arquivos ``.auth``: recusas de autenticação da Web."""
        return int(self.max_bytes * WEB_AUTH_SHARE)

    @property
    def anonymous_denial_budget(self) -> int:
        """Parte do orçamento anônimo disponível às negações em si."""
        return int(self.max_bytes * ANONYMOUS_DENIAL_SHARE)


_POLICY_KEYS = {"retention_days", "max_bytes", "warn_lead_hours"}


def load_retention_policy(home: Path) -> RetentionPolicy:
    """Lê ``security_events`` do ``config.yaml``; configuração inválida é erro, não padrão."""
    import yaml

    from kairos_filesystem.config import read_config_text

    text = read_config_text(Path(home))
    if text is None:
        return RetentionPolicy()
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ValueError("config.yaml inválido") from None
    if document is None:
        return RetentionPolicy()
    if not isinstance(document, dict):
        raise ValueError("config.yaml inválido")
    section = document.get("security_events")
    if section is None:
        return RetentionPolicy()
    if not isinstance(section, dict) or set(section) - _POLICY_KEYS:
        raise ValueError("security_events inválido")
    defaults = RetentionPolicy()
    hours = section.get("warn_lead_hours", int(defaults.warn_lead.total_seconds() // 3600))
    if type(hours) is not int:
        raise ValueError("warn_lead_hours inválido")
    return RetentionPolicy(
        days=section.get("retention_days", defaults.days),
        max_bytes=section.get("max_bytes", defaults.max_bytes),
        warn_lead=timedelta(hours=hours),
    )


def _private(info: os.stat_result, *, directory: bool = False) -> None:
    correct_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (
        not correct_type
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or (not directory and info.st_nlink != 1)
    ):
        raise ValueError("unsafe security journal")


@contextmanager
def security_directory(home: Path, *, create: bool, exclusive: bool) -> Iterator[int]:
    """Abre ``logs/security`` sem seguir links, privado e travado."""
    with _directory(Path(home), create=create) as logs:
        if create:
            try:
                os.mkdir(_SUBDIR, mode=0o700, dir_fd=logs)
            except FileExistsError:
                pass
        descriptor = os.open(_SUBDIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=logs)
    try:
        _private(os.fstat(descriptor), directory=True)
        with _locked(descriptor, exclusive=exclusive):
            yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def open_private(
    directory: int, name: str, *, write: bool = False, read_write: bool = False
) -> Iterator[int]:
    flags = os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    if read_write:
        flags |= os.O_RDWR | os.O_APPEND | os.O_CREAT
    elif write:
        flags |= os.O_WRONLY | os.O_APPEND | os.O_CREAT
    else:
        flags |= os.O_RDONLY
    descriptor = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        _private(os.fstat(descriptor))
        yield descriptor
    finally:
        os.close(descriptor)


def segment_name(day: date, *, anonymous: bool = False, web_auth: bool = False) -> str:
    suffix = ".auth" if web_auth else ".anon" if anonymous else ""
    return f"events-{day:%Y%m%d}{suffix}.jsonl"


def _quarantine_name(day: date) -> str:
    return f"quarantine-{day:%Y%m%d}.partial"


@dataclass(frozen=True, slots=True)
class _Entry:
    name: str
    day: date
    kind: Literal["bound", "anonymous", "web_auth", "quarantine"]
    size: int


def _parse_day(digits: str) -> date | None:
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return None


_KINDS = {None: "bound", ".anon": "anonymous", ".auth": "web_auth"}


def _entries(directory: int) -> list[_Entry]:
    """Arquivos do diário; qualquer entrada insegura invalida o diretório."""
    found = []
    for name in os.listdir(directory):
        match = _FILE.fullmatch(name)
        if match is None:
            continue
        day = _parse_day(match[1] or match[3])
        if day is None:
            continue
        kind = "quarantine" if match[3] else _KINDS[match[2]]
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        _private(info)
        found.append(_Entry(name, day, kind, info.st_size))
    return found


def segment_sizes(directory: int) -> dict[date, int]:
    """Bytes por dia, somando todos os arquivos daquele dia."""
    sizes: dict[date, int] = {}
    for entry in _entries(directory):
        sizes[entry.day] = sizes.get(entry.day, 0) + entry.size
    return sizes


def day_files(directory: int, day: date) -> list[str]:
    return [entry.name for entry in _entries(directory) if entry.day == day]


def _quarantine_torn_tail(directory: int, descriptor: int, day: date) -> None:
    """Move uma linha final sem ``\\n`` (gravação interrompida) para quarentena."""
    size = os.fstat(descriptor).st_size
    if size == 0 or os.pread(descriptor, 1, size - 1) == b"\n":
        return
    cut = size
    while cut > 0:
        start = max(0, cut - 65_536)
        chunk = os.pread(descriptor, cut - start, start)
        position = chunk.rfind(b"\n")
        if position >= 0:
            cut = start + position + 1
            break
        cut = start
    tail = os.pread(descriptor, size - cut, cut)
    with open_private(directory, _quarantine_name(day), write=True) as quarantine:
        _write_all(quarantine, tail + b"\n")
    os.ftruncate(descriptor, cut)
    os.fsync(descriptor)


def append_line(
    home: Path, day: date, line: bytes, *, policy: RetentionPolicy, pool: Pool = "bound"
) -> None:
    """Grava uma linha validada respeitando teto e orçamento da origem."""
    if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n") or line.count(b"\n") != 1:
        raise ValueError("invalid security journal line")
    with security_directory(home, create=True, exclusive=True) as directory:
        entries = _entries(directory)
        total = sum(entry.size for entry in entries)
        if pool in ("anonymous", "summary"):
            anonymous = sum(entry.size for entry in entries if entry.kind == "anonymous")
            limit = (
                policy.anonymous_denial_budget if pool == "anonymous" else policy.anonymous_budget
            )
            if anonymous + len(line) > limit:
                raise AnonymousBudgetExhausted()
        if pool == "web_auth":
            web_auth = sum(entry.size for entry in entries if entry.kind == "web_auth")
            if web_auth + len(line) > policy.web_auth_budget:
                raise AnonymousBudgetExhausted()
        ceiling = policy.max_bytes + (OPERATIONAL_HEADROOM if pool == "operational" else 0)
        if total + len(line) > ceiling:
            raise StorageFull()
        name = segment_name(
            day, anonymous=pool in ("anonymous", "summary"), web_auth=pool == "web_auth"
        )
        with open_private(directory, name, read_write=True) as descriptor:
            _quarantine_torn_tail(directory, descriptor, day)
            _write_all(descriptor, line)
        os.fsync(directory)


def read_segments(home: Path) -> list[tuple[date, bytes]]:
    """Conteúdo bruto dos arquivos de eventos, do dia mais antigo ao mais novo.

    ``FileNotFoundError`` quando o diário nunca foi criado; não cria nada.
    """
    result: list[tuple[date, bytes]] = []
    consumed = 0
    with security_directory(home, create=False, exclusive=False) as directory:
        entries = sorted(
            (entry for entry in _entries(directory) if entry.kind != "quarantine"),
            key=lambda entry: (entry.day, entry.name),
        )
        for entry in entries:
            with open_private(directory, entry.name) as descriptor:
                body = bytearray()
                while chunk := os.read(descriptor, 65_536):
                    body.extend(chunk)
                    if consumed + len(body) > _READ_CEILING:
                        raise ValueError("oversized security journal")
            consumed += len(body)
            result.append((entry.day, bytes(body)))
    return result


# -- estado de uso e degradação persistidos ------------------------------------------


def journal_status(home: Path, policy: RetentionPolicy) -> dict[str, Any]:
    """Uso do diário a partir do disco; somente leitura."""
    with security_directory(home, create=False, exclusive=False) as directory:
        entries = _entries(directory)
    total = sum(entry.size for entry in entries)
    anonymous = sum(entry.size for entry in entries if entry.kind == "anonymous")
    quarantined = sum(entry.size for entry in entries if entry.kind == "quarantine")
    web_auth = sum(entry.size for entry in entries if entry.kind == "web_auth")
    return {
        "total_bytes": total,
        "max_bytes": policy.max_bytes,
        "usage_ratio": round(total / policy.max_bytes, 4),
        "anonymous_bytes": anonymous,
        "anonymous_budget_bytes": policy.anonymous_budget,
        "quarantined_bytes": quarantined,
        "web_auth_bytes": web_auth,
        "web_auth_budget_bytes": policy.web_auth_budget,
        "near_ceiling": total >= policy.max_bytes * policy.pressure_ratio,
        "at_ceiling": total + MAX_LINE_BYTES > policy.max_bytes,
        "anonymous_budget_exhausted": anonymous + MAX_LINE_BYTES > policy.anonymous_denial_budget,
    }


def _read_state(directory: int, name: str) -> Any:
    try:
        with open_private(directory, name) as descriptor:
            body = os.read(descriptor, _MAX_STATE_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(body) > _MAX_STATE_BYTES:
        raise ValueError("estado grande demais")
    return json.loads(body.decode("utf-8"))


def write_state(directory: int, name: str, value: Any) -> None:
    """Substituição atômica de um arquivo de estado privado."""
    body = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if len(body) > _MAX_STATE_BYTES:
        raise ValueError("estado grande demais")
    temporary = f".{name}.tmp"
    try:
        os.unlink(temporary, dir_fd=directory)
    except FileNotFoundError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        _write_all(descriptor, body)
    finally:
        os.close(descriptor)
    os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def read_state(directory: int, name: str) -> Any:
    return _read_state(directory, name)


_DEGRADATION_KEYS = ("rejected", "unbound", "failed", "storage_full", "suppressed")


def record_degradation(home: Path, status: str, *, amount: int = 1) -> None:
    """Acumula a degradação no disco, entre processos; levanta em falha de I/O."""
    if status not in _DEGRADATION_KEYS or amount < 1:
        raise ValueError("degradação inválida")
    with security_directory(home, create=True, exclusive=True) as directory:
        current = _read_state(directory, _DEGRADATION) or {}
        counts = current.get("counts", {}) if isinstance(current, dict) else {}
        counts = {key: int(counts.get(key, 0)) for key in _DEGRADATION_KEYS}
        counts[status] += amount
        moment = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        write_state(
            directory,
            _DEGRADATION,
            {"counts": counts, "last_status": status, "last_at": moment},
        )


def reset_degradation(home: Path) -> dict[str, Any]:
    """Zera o acumulado e devolve o estado anterior; o chamador registra o reset."""
    with security_directory(home, create=False, exclusive=True) as directory:
        previous = _read_state(directory, _DEGRADATION)
        moment = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        write_state(
            directory,
            _DEGRADATION,
            {
                "counts": dict.fromkeys(_DEGRADATION_KEYS, 0),
                "last_status": None,
                "last_at": moment,
            },
        )
    counts = previous.get("counts", {}) if isinstance(previous, dict) else {}
    return {"counts": {key: int(counts.get(key, 0)) for key in _DEGRADATION_KEYS}}


def read_degradation(home: Path) -> dict[str, Any]:
    with security_directory(home, create=False, exclusive=False) as directory:
        current = _read_state(directory, _DEGRADATION)
    if current is None:
        return {"counts": dict.fromkeys(_DEGRADATION_KEYS, 0), "last_status": None, "last_at": None}
    if not isinstance(current, dict) or not isinstance(current.get("counts"), dict):
        raise ValueError("degradação inválida")
    return {
        "counts": {key: int(current["counts"].get(key, 0)) for key in _DEGRADATION_KEYS},
        "last_status": current.get("last_status"),
        "last_at": current.get("last_at"),
    }


# -- digest com chave local ---------------------------------------------------------


def reference_digest(home: Path, payload: Any) -> str:
    """Digest com chave local: correlaciona pedidos iguais sem permitir dicionário."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    with security_directory(home, create=True, exclusive=True) as directory:
        key = _reference_key(directory)
    return hmac.new(key, canonical.encode("ascii"), hashlib.sha256).hexdigest()[:32]


def _reference_key(directory: int) -> bytes:
    try:
        with open_private(directory, _KEY) as descriptor:
            key = os.read(descriptor, 64)
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        descriptor = os.open(_KEY, flags, 0o600, dir_fd=directory)
        try:
            # _write_all faz fsync do arquivo; o diretório é sincronizado abaixo.
            _write_all(descriptor, key)
        finally:
            os.close(descriptor)
        os.fsync(directory)
    if len(key) != 32:
        raise ValueError("invalid reference key")
    return key
