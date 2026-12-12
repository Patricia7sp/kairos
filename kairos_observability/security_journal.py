"""Armazenamento privado e limitado dos eventos de segurança.

Fica ao lado do diário operacional (``logs/``), em ``logs/security/``, com um
segmento por dia UTC. O diário operacional gira por tamanho e descarta sem
aviso; eventos de segurança precisam de retenção por idade, teto, aviso antes
do descarte e hold de incidente, por isso têm armazenamento próprio (ver
``docs/decisoes.md``). O conteúdo de cada linha é validado por
``kairos_security.events``; este módulo só garante privacidade, teto e
durabilidade.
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
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from kairos_observability.service_events import _directory, _locked, _write_all

__all__ = [
    "MAX_LINE_BYTES",
    "RetentionPolicy",
    "StorageFull",
    "append_line",
    "load_retention_policy",
    "read_segments",
    "reference_digest",
]

MAX_LINE_BYTES = 4096
_SUBDIR = "security"
_SEGMENT = re.compile(r"events-(\d{8})\.jsonl")
_KEY = "reference.key"
_READ_CEILING = 64 * 1024 * 1024
_MIN_BYTES = 64 * 1024


class StorageFull(Exception):
    """O teto configurado seria ultrapassado; nada foi gravado."""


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
def open_private(directory: int, name: str, *, write: bool = False) -> Iterator[int]:
    flags = os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    flags |= os.O_WRONLY | os.O_APPEND | os.O_CREAT if write else os.O_RDONLY
    descriptor = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        _private(os.fstat(descriptor))
        yield descriptor
    finally:
        os.close(descriptor)


def segment_name(day: date) -> str:
    return f"events-{day:%Y%m%d}.jsonl"


def segment_day(name: str) -> date | None:
    match = _SEGMENT.fullmatch(name)
    if match is None:
        return None
    try:
        return date(int(match[1][:4]), int(match[1][4:6]), int(match[1][6:]))
    except ValueError:
        return None


def segment_sizes(directory: int) -> dict[date, int]:
    """Tamanho de cada segmento; qualquer entrada insegura invalida o diretório."""
    sizes: dict[date, int] = {}
    for name in os.listdir(directory):
        day = segment_day(name)
        if day is None:
            continue
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        _private(info)
        sizes[day] = info.st_size
    return sizes


def append_line(home: Path, day: date, line: bytes, *, policy: RetentionPolicy) -> None:
    """Grava uma linha validada; ``StorageFull`` se o teto seria ultrapassado."""
    if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n") or line.count(b"\n") != 1:
        raise ValueError("invalid security journal line")
    with security_directory(home, create=True, exclusive=True) as directory:
        total = sum(segment_sizes(directory).values())
        if total + len(line) > policy.max_bytes:
            raise StorageFull()
        with open_private(directory, segment_name(day), write=True) as descriptor:
            _write_all(descriptor, line)
        os.fsync(directory)


def read_segments(home: Path) -> list[tuple[date, bytes]]:
    """Conteúdo bruto de todos os segmentos, do mais antigo ao mais novo.

    ``FileNotFoundError`` quando o diário nunca foi criado; não cria nada.
    """
    result: list[tuple[date, bytes]] = []
    consumed = 0
    with security_directory(home, create=False, exclusive=False) as directory:
        for day in sorted(segment_sizes(directory)):
            with open_private(directory, segment_name(day)) as descriptor:
                body = bytearray()
                while chunk := os.read(descriptor, 65_536):
                    body.extend(chunk)
                    if consumed + len(body) > _READ_CEILING:
                        raise ValueError("oversized security journal")
            consumed += len(body)
            result.append((day, bytes(body)))
    return result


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
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        descriptor = os.open(_KEY, flags, 0o600, dir_fd=directory)
        try:
            _write_all(descriptor, key)
        finally:
            os.close(descriptor)
        os.fsync(directory)
    if len(key) != 32:
        raise ValueError("invalid reference key")
    return key
