"""Gastos com modelos cobrados por uso e os tetos que os limitam.

Fica em `spend.db`, fora de `state.db`: apagar uma conversa apaga o consumo dela,
mas não devolve o dinheiro. Cada chamada paga é registrada **antes** de sair e
fechada com o valor depois; se o registro não pode ser gravado, ela não sai.
"""

from __future__ import annotations

import math
import os
import sqlite3
import stat
import time
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

__all__ = [
    "DATABASE_NAME",
    "PeriodSpending",
    "SpendingLimitReached",
    "SpendingPolicy",
    "SpendingPolicyError",
    "SpendingReport",
    "SpendingStore",
]

DATABASE_NAME = "spend.db"
WARNING_RATIO = 0.8
MAX_LIMIT_USD = 100_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS policy (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    daily_usd   REAL,
    monthly_usd REAL,
    unpriced    TEXT NOT NULL,
    time_zone   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id         INTEGER PRIMARY KEY,
    at         REAL NOT NULL,
    provider   TEXT NOT NULL,
    model      TEXT NOT NULL,
    source     TEXT NOT NULL,
    amount_usd REAL,
    basis      TEXT NOT NULL CHECK (basis IN ('pending', 'actual', 'estimated', 'unknown'))
);
CREATE INDEX IF NOT EXISTS calls_at ON calls(at);
"""


class SpendingPolicyError(ValueError):
    """Preferência de gastos recusada, com texto que pode ir à tela."""


class SpendingLimitReached(Exception):
    def __init__(self, period: str, spent: float, limit: float) -> None:
        super().__init__(period)
        self.period = period
        self.spent = spent
        self.limit = limit


@dataclass(frozen=True)
class SpendingPolicy:
    """`None` em um teto significa sem teto; zero bloqueia toda chamada paga."""

    daily_usd: float | None = 1.0
    monthly_usd: float | None = 10.0
    #: Provedores cobrados sem preço conhecido que a pessoa aceitou usar mesmo assim.
    unpriced_providers: frozenset[str] = frozenset()
    time_zone: str = "UTC"

    def __post_init__(self) -> None:
        for value in (self.daily_usd, self.monthly_usd):
            if value is None:
                continue
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or not 0 <= value <= MAX_LIMIT_USD
            ):
                raise SpendingPolicyError(
                    "O limite precisa ser um valor em dólares, de 0 a 100.000."
                )
        if not all(
            isinstance(name, str) and name and "\n" not in name for name in self.unpriced_providers
        ):
            raise SpendingPolicyError("Lista de provedores inválida.")
        try:
            ZoneInfo(self.time_zone)
        except (KeyError, ValueError, OSError, TypeError, AttributeError):
            raise SpendingPolicyError("Fuso horário inválido.") from None


#: Uma chamada aberta há mais tempo que isto não vai mais fechar: o processo caiu no meio.
_ABANDONED_SECONDS = 3600


@dataclass(frozen=True)
class PeriodSpending:
    spent_usd: float
    limit_usd: float | None
    #: Chamadas pagas cujo valor o provedor não informou e o Kairos não soube estimar.
    unknown_calls: int

    @property
    def state(self) -> str:
        if self.limit_usd is None:
            return "unlimited"
        if self.spent_usd >= self.limit_usd:
            return "reached"
        return "warning" if self.spent_usd >= self.limit_usd * WARNING_RATIO else "ok"


@dataclass(frozen=True)
class SpendingReport:
    policy: SpendingPolicy
    today: PeriodSpending
    month: PeriodSpending
    #: Gasto conhecido do mês por provedor, do maior para o menor.
    providers: tuple[tuple[str, float], ...]


class SpendingStore:
    def __init__(self, home: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._path = Path(home) / DATABASE_NAME
        self._clock = clock

    def _connect(self) -> sqlite3.Connection:
        with suppress(FileExistsError):
            os.close(os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        if not stat.S_ISREG(self._path.lstat().st_mode):
            raise OSError(f"{DATABASE_NAME} não é um arquivo comum")
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.executescript(_SCHEMA)
        except BaseException:
            db.close()
            raise
        return db

    @staticmethod
    def _policy(db: sqlite3.Connection) -> SpendingPolicy:
        row = db.execute("SELECT * FROM policy").fetchone()
        if row is None:
            return SpendingPolicy()
        return SpendingPolicy(
            daily_usd=row["daily_usd"],
            monthly_usd=row["monthly_usd"],
            unpriced_providers=frozenset(filter(None, row["unpriced"].split("\n"))),
            time_zone=row["time_zone"],
        )

    def _starts(self, policy: SpendingPolicy) -> tuple[float, float]:
        """Início do dia e do mês no fuso da pessoa, não no do servidor."""
        now = datetime.fromtimestamp(self._clock(), UTC).astimezone(ZoneInfo(policy.time_zone))
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return day.timestamp(), day.replace(day=1).timestamp()

    @property
    def path(self) -> Path:
        return self._path

    def _period(self, db: sqlite3.Connection, start: float, limit: float | None) -> PeriodSpending:
        row = db.execute(
            "SELECT COALESCE(SUM(amount_usd), 0) AS spent,"
            " COALESCE(SUM(basis = 'unknown' OR (basis = 'pending' AND at < ?)), 0) AS unknown"
            " FROM calls WHERE at >= ?",
            (self._clock() - _ABANDONED_SECONDS, start),
        ).fetchone()
        return PeriodSpending(float(row["spent"]), limit, row["unknown"])

    def save_policy(self, policy: SpendingPolicy) -> None:
        with closing(self._connect()) as db:
            db.execute(
                "INSERT OR REPLACE INTO policy(id, daily_usd, monthly_usd, unpriced, time_zone)"
                " VALUES (1, ?, ?, ?, ?)",
                (
                    policy.daily_usd,
                    policy.monthly_usd,
                    "\n".join(sorted(policy.unpriced_providers)),
                    policy.time_zone,
                ),
            )

    def policy(self) -> SpendingPolicy:
        with closing(self._connect()) as db:
            return self._policy(db)

    def report(self) -> SpendingReport:
        with closing(self._connect()) as db:
            policy = self._policy(db)
            day, month = self._starts(policy)
            providers = db.execute(
                "SELECT provider, SUM(amount_usd) AS spent FROM calls"
                " WHERE at >= ? AND amount_usd > 0 GROUP BY provider ORDER BY spent DESC, provider",
                (month,),
            ).fetchall()
            return SpendingReport(
                policy,
                self._period(db, day, policy.daily_usd),
                self._period(db, month, policy.monthly_usd),
                tuple((row["provider"], float(row["spent"])) for row in providers),
            )

    def open_call(self, provider: str, model: str, source: str) -> int:
        """Confere os tetos e registra a chamada na mesma transação."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            policy = self._policy(db)
            day, month = self._starts(policy)
            for name, start, limit in (
                ("day", day, policy.daily_usd),
                ("month", month, policy.monthly_usd),
            ):
                period = self._period(db, start, limit)
                if limit is not None and period.state == "reached":
                    raise SpendingLimitReached(name, period.spent_usd, limit)
            return self._insert(db, provider, model, source, None, "pending")

    def _insert(  # noqa: PLR0917 - espelha as colunas da tabela
        self,
        db: sqlite3.Connection,
        provider: str,
        model: str,
        source: str,
        amount: float | None,
        basis: str,
    ) -> int:
        cursor = db.execute(
            "INSERT INTO calls(at, provider, model, source, amount_usd, basis)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (self._clock(), provider, model, source, amount, basis),
        )
        return int(cursor.lastrowid or 0)

    def close_call(self, call_id: int, amount_usd: float | None, basis: str) -> None:
        with closing(self._connect()) as db:
            db.execute(
                "UPDATE calls SET amount_usd=?, basis=? WHERE id=?", (amount_usd, basis, call_id)
            )

    def discard_call(self, call_id: int) -> None:
        """A chamada foi recusada antes de produzir algo: não houve cobrança."""
        with closing(self._connect()) as db:
            db.execute("DELETE FROM calls WHERE id=?", (call_id,))

    def record_charge(self, provider: str, model: str, source: str, amount_usd: float) -> None:
        """Cobrança informada numa chamada que se esperava gratuita."""
        with closing(self._connect()) as db:
            self._insert(db, provider, model, source, amount_usd, "actual")
