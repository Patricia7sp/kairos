"""Estado privado da mutação vinculada do Chat, no banco do lease canônico."""

from __future__ import annotations

import hmac
import logging
import math
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

from kairos_state.connection import BUSY_TIMEOUT_MS
from kairos_state.runtime_schema import execute_schema

_TTL = 90
_RETENTION = 30 * 86400
_MAX_REQUESTS = 4096
_REQUEST_RESERVATION_BYTES = 4 * 1024
_MAX_RESERVED_BYTES = 16 * 1024 * 1024
_LOG = logging.getLogger(__name__)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS protected_workspaces (
    generation TEXT PRIMARY KEY,
    target BLOB NOT NULL CHECK(length(target)=32),
    destination TEXT NOT NULL,
    project TEXT NOT NULL,
    label TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode='bound_mutation'),
    active INTEGER NOT NULL CHECK(active IN (0,1))
);
CREATE TABLE IF NOT EXISTS conversation_workspace (
    session TEXT PRIMARY KEY REFERENCES sessions(id),
    generation TEXT UNIQUE NOT NULL REFERENCES protected_workspaces(generation)
);
CREATE TABLE IF NOT EXISTS chat_write_scopes (
    session TEXT PRIMARY KEY REFERENCES sessions(id),
    generation TEXT NOT NULL,
    target BLOB NOT NULL CHECK(length(target)=32),
    expires REAL NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0,1))
);
CREATE TABLE IF NOT EXISTS chat_write_turns (
    session TEXT PRIMARY KEY REFERENCES sessions(id),
    holder TEXT NOT NULL,
    connection TEXT NOT NULL,
    boot TEXT NOT NULL,
    generation TEXT NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0,1))
);
CREATE TABLE IF NOT EXISTS chat_write_intents (
    id TEXT PRIMARY KEY,
    session TEXT NOT NULL REFERENCES sessions(id),
    holder TEXT NOT NULL,
    connection TEXT NOT NULL,
    generation TEXT NOT NULL,
    boot TEXT NOT NULL,
    plan BLOB NOT NULL CHECK(length(plan)=32),
    issued REAL NOT NULL,
    issued_boot REAL NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','allowed','denied','claimed','expired',
        'interrupted_not_executed','not_executed','succeeded','effect_unknown')),
    ended REAL,
    CHECK((ended IS NULL) = (state IN ('pending','allowed','claimed')))
);
CREATE INDEX IF NOT EXISTS chat_write_intents_ended ON chat_write_intents(ended);
CREATE INDEX IF NOT EXISTS chat_write_intents_unclaimed
    ON chat_write_intents(session,holder,connection,boot,generation)
    WHERE state IN ('pending','allowed');
"""


class ChatApprovalDenied(PermissionError):
    def __init__(self):
        super().__init__("Mutação vinculada do Chat não autorizada.")


class ChatApprovalCapacity(RuntimeError):
    def __init__(self):
        super().__init__("Aprovações temporariamente indisponíveis por limite de armazenamento.")


class ChatApprovalDecided(RuntimeError):
    pass


def protected_chat_session(value: str) -> bool:
    return value.startswith("protected_")


def _require(condition):
    if not condition:
        raise ChatApprovalDenied()


@dataclass(frozen=True, slots=True)
class TurnLeaseFence:
    session: str
    holder: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProtectedChatTurn:
    lease: TurnLeaseFence
    connection: str = field(repr=False)
    boot: str = field(repr=False)
    generation: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ChatApprovalRequest:
    id: str
    expires_at: float


@dataclass(frozen=True, slots=True)
class ProtectedCatalog:
    generation: str
    destination: str
    project: str
    label: str


@dataclass(frozen=True, slots=True)
class _Clock:
    utc: float
    monotonic: float
    boot: str

    @classmethod
    def read(cls):
        utc = time.time()
        monotonic = time.clock_gettime(time.CLOCK_BOOTTIME)
        boot = str(
            UUID(Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip())
        )
        _require(math.isfinite(utc) and utc > 0 and math.isfinite(monotonic) and monotonic >= 0)
        return cls(utc, monotonic, boot)

    def valid(self, row):
        wall = self.utc - row["issued"]
        boot = self.monotonic - row["issued_boot"]
        return (
            self.boot == row["boot"]
            and 0 <= wall < _TTL
            and 0 <= boot < _TTL
            and abs(wall - boot) <= 5
        )


class ChatApprovalLedger:
    """Consumidor interno do SQLite protegido; não autentica requests ou concede acesso Web."""

    def __init__(self, database: Path):
        self._uri = database.resolve().as_uri()

    @contextmanager
    def _transaction(self):
        with (
            closing(
                sqlite3.connect(self._uri + "?mode=rw", uri=True, timeout=BUSY_TIMEOUT_MS / 1000)
            ) as db,
            db,
        ):
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def _read(self):
        with closing(
            sqlite3.connect(self._uri + "?mode=ro", uri=True, timeout=BUSY_TIMEOUT_MS / 1000)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            yield db

    def initialize(self):
        """Provisionamento explícito da fatia interna, sem migração no boot legado."""
        with self._transaction() as db:
            db.execute("SELECT conversation_id,holder,expires_at FROM session_turn_leases LIMIT 0")
            execute_schema(db, _SCHEMA)

    @staticmethod
    def _catalog_row(db, session: str):
        return db.execute(
            """SELECT w.* FROM protected_workspaces w
               JOIN conversation_workspace c ON c.generation=w.generation
               JOIN sessions s ON s.id=c.session AND s.source='web'
               WHERE c.session=?""",
            (session,),
        ).fetchone()

    def register_catalog(
        self, session: str, target: bytes, destination: str, project: str, label: str
    ):
        """Administração local de um destino, sem conceder capacidade de escrita."""
        _require(
            bool(re.fullmatch(r"protected_[a-f0-9]{32}", session))
            and type(target) is bytes
            and len(target) == 32
            and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", destination))
            and all(
                re.fullmatch(r"[\w .-]{1,80}", value) and value.strip()
                for value in (project, label)
            )
        )
        with self._transaction() as db:
            now = _Clock.read()
            existing = self._catalog_row(db, session)
            if existing is None:
                _require(
                    db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone() is None
                )
                db.execute(
                    "INSERT INTO sessions(id,source,started_at) VALUES (?,'web',?)",
                    (session, now.utc),
                )
            else:
                _require(existing["active"] == 0)
            generation = uuid4().hex
            db.execute(
                "INSERT INTO protected_workspaces VALUES (?,?,?,?,?,'bound_mutation',1)",
                (generation, target, destination, project, label),
            )
            db.execute(
                """INSERT INTO conversation_workspace VALUES (?,?)
                   ON CONFLICT(session) DO UPDATE SET generation=excluded.generation""",
                (session, generation),
            )

    def catalog(self, session: str) -> ProtectedCatalog:
        with self._read() as db:
            row = self._catalog_row(db, session)
            _require(row is not None and row["active"] == 1)
            return ProtectedCatalog(
                row["generation"], row["destination"], row["project"], row["label"]
            )

    def verify_catalog(self, session: str, target: bytes, generation: str) -> None:
        with self._read() as db:
            row = self._catalog_row(db, session)
            _require(
                row is not None
                and row["active"] == 1
                and row["generation"] == generation
                and hmac.compare_digest(row["target"], target)
            )

    def grant_catalog(
        self, session: str, registration_target: bytes, mounted_target: bytes, *, expires_at: float
    ) -> None:
        with self._transaction() as db:
            row = self._catalog_row(db, session)
            _require(
                row is not None
                and row["active"] == 1
                and hmac.compare_digest(row["target"], registration_target)
            )
            self._grant(db, session, mounted_target, expires_at)

    def grant(self, session: str, target: bytes, *, expires_at: float):
        """Administração interna: cada troca de grant invalida a geração anterior."""
        with self._transaction() as db:
            _require(self._catalog_row(db, session) is None)
            self._grant(db, session, target, expires_at)

    def _grant(self, db, session: str, target: bytes, expires_at: float) -> None:
        now = _Clock.read()
        _require(len(target) == 32 and math.isfinite(expires_at) and expires_at > now.utc)
        self._invalidate(db, session, now)
        db.execute(
            """INSERT INTO chat_write_scopes VALUES(?,?,?,?,1)
               ON CONFLICT(session) DO UPDATE SET generation=excluded.generation,
                   target=excluded.target, expires=excluded.expires, active=1""",
            (session, uuid4().hex, target, expires_at),
        )

    def retire_catalog(self, session: str) -> None:
        with self._transaction() as db:
            row = self._catalog_row(db, session)
            _require(row is not None and row["active"] == 1)
            self._revoke(db, session)
            db.execute(
                "UPDATE protected_workspaces SET active=0 WHERE generation=?",
                (row["generation"],),
            )

    def revoke(self, session: str):
        with self._transaction() as db:
            self._revoke(db, session)

    def _revoke(self, db, session: str) -> None:
        self._invalidate(db, session, _Clock.read())
        db.execute("UPDATE chat_write_scopes SET active=0 WHERE session=?", (session,))

    @staticmethod
    def _invalidate(db, session, now):
        db.execute("UPDATE chat_write_turns SET active=0 WHERE session=?", (session,))
        db.execute(
            """UPDATE chat_write_intents SET state='interrupted_not_executed', ended=?
               WHERE session=? AND state IN ('pending','allowed')""",
            (now.utc, session),
        )

    def scope_generation(self, session: str) -> str:
        with self._transaction() as db:
            scope = self._scope(db, _Clock.read(), session)
            if scope is None:
                raise ChatApprovalDenied()
            return scope["generation"]

    @staticmethod
    def _lease_current(db, now, lease):
        return (
            db.execute(
                """SELECT 1 FROM session_turn_leases l JOIN sessions s ON s.id=l.conversation_id
                WHERE l.conversation_id=? AND l.holder=? AND l.expires_at>?
                  AND s.source='web' AND s.execution_kind='model'""",
                (lease.session, lease.holder, now.utc),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _scope(db, now, session):
        return db.execute(
            "SELECT generation,target FROM chat_write_scopes WHERE session=? AND active=1 AND expires>?",
            (session, now.utc),
        ).fetchone()

    def attach(self, lease: TurnLeaseFence, generation: str | None = None) -> ProtectedChatTurn:
        """Nova conexão protegida só com uma nova aquisição durável, nunca por replay."""
        with self._transaction() as db:
            now = _Clock.read()
            scope = self._scope(db, now, lease.session)
            if scope is None or not self._lease_current(db, now, lease):
                raise ChatApprovalDenied()
            current = scope["generation"]
            _require(generation is None or generation == current)
            turn = ProtectedChatTurn(lease, uuid4().hex, now.boot, current)
            change = db.execute(
                """INSERT INTO chat_write_turns VALUES(?,?,?,?,?,1)
                ON CONFLICT(session) DO UPDATE SET holder=excluded.holder,
                    connection=excluded.connection, boot=excluded.boot, generation=excluded.generation, active=1
                WHERE holder != excluded.holder""",
                (lease.session, lease.holder, turn.connection, turn.boot, turn.generation),
            )
            _require(change.rowcount == 1)
        return turn

    def disconnect(self, turn: ProtectedChatTurn):
        with self._transaction() as db:
            now = _Clock.read()
            fence = (
                turn.lease.session,
                turn.lease.holder,
                turn.connection,
                turn.boot,
                turn.generation,
            )
            for row in db.execute(
                """SELECT * FROM chat_write_intents WHERE session=? AND holder=? AND connection=?
                AND boot=? AND generation=? AND state IN ('pending','allowed')""",
                fence,
            ).fetchall():
                state = self._project_state(db, now, row)
                final = "expired" if state == "expired" else "interrupted_not_executed"
                self._end(db, now, row["id"], final)
            db.execute(
                """UPDATE chat_write_turns SET active=0 WHERE session=? AND holder=? AND connection=?
                AND boot=? AND generation=?""",
                fence,
            )

    def _current(self, db, now, turn):
        scope = self._scope(db, now, turn.lease.session)
        if (
            scope is None
            or turn.generation != scope["generation"]
            or turn.boot != now.boot
            or not self._lease_current(db, now, turn.lease)
            or db.execute(
                """SELECT 1 FROM chat_write_turns WHERE session=? AND holder=? AND connection=?
                AND boot=? AND generation=? AND active=1""",
                (
                    turn.lease.session,
                    turn.lease.holder,
                    turn.connection,
                    turn.boot,
                    turn.generation,
                ),
            ).fetchone()
            is None
        ):
            raise ChatApprovalDenied()
        return scope

    def propose(self, turn: ProtectedChatTurn, target: bytes, plan: bytes) -> ChatApprovalRequest:
        with self._transaction() as db:
            now = _Clock.read()
            scope = self._current(db, now, turn)
            _require(hmac.compare_digest(target, scope["target"]) and len(plan) == 32)
            self._reconcile(db, now)
            rows = db.execute("SELECT count(*) FROM chat_write_intents").fetchone()[0]
            reserved = rows * _REQUEST_RESERVATION_BYTES
            if (
                rows < _MAX_REQUESTS
                and reserved + _REQUEST_RESERVATION_BYTES <= _MAX_RESERVED_BYTES
            ):
                request = ChatApprovalRequest(uuid4().hex, now.utc + _TTL)
                db.execute(
                    "INSERT INTO chat_write_intents VALUES(?,?,?,?,?,?,?,?,?,'pending',NULL)",
                    (
                        request.id,
                        turn.lease.session,
                        turn.lease.holder,
                        turn.connection,
                        scope["generation"],
                        turn.boot,
                        plan,
                        now.utc,
                        now.monotonic,
                    ),
                )
                return request
            classes = dict(
                db.execute("SELECT state, count(*) FROM chat_write_intents GROUP BY state")
            )
        _LOG.warning(
            "chat_approval_capacity: requests=%d reserved_bytes=%d states=%s",
            rows,
            reserved,
            classes,
        )
        raise ChatApprovalCapacity()

    def _pending(self, db, now, turn, request, expected):
        scope = self._current(db, now, turn)
        row = db.execute(
            """SELECT * FROM chat_write_intents WHERE id=? AND session=? AND holder=?
                AND connection=? AND generation=? AND state=?""",
            (
                request,
                turn.lease.session,
                turn.lease.holder,
                turn.connection,
                scope["generation"],
                expected,
            ),
        ).fetchone()
        if row is None or not now.valid(row):
            raise ChatApprovalDenied()
        return row, scope

    def decide(self, turn: ProtectedChatTurn, request: str, decision: str):
        _require(decision in ("allow", "deny"))
        with self._transaction() as db:
            now = _Clock.read()
            self._pending(db, now, turn, request, "pending")
            self._decide(db, now, request, decision)

    @staticmethod
    def _decide(db, now, request, decision):
        state, ended = ("allowed", None) if decision == "allow" else ("denied", now.utc)
        _require(
            db.execute(
                "UPDATE chat_write_intents SET state=?,ended=? WHERE id=? AND state='pending'",
                (state, ended, request),
            ).rowcount
            == 1
        )

    def _visible(self, db, now, session, request):
        scope = self._scope(db, now, session)
        if scope is None:
            raise ChatApprovalDenied()
        row = db.execute(
            "SELECT * FROM chat_write_intents WHERE id=? AND session=? AND generation=?",
            (request, session, scope["generation"]),
        ).fetchone()
        if row is None or (row["ended"] is not None and row["ended"] <= now.utc - _RETENTION):
            raise ChatApprovalDenied()
        return row

    def decide_web(self, session: str, request: str, decision: str):
        """Somente adaptador autenticado; identifica e valida o dono na transação."""
        _require(decision in ("allow", "deny"))
        with self._transaction() as db:
            now = _Clock.read()
            row = self._visible(db, now, session, request)
            _require(now.valid(row) and row["state"] not in ("expired", "interrupted_not_executed"))
            if row["state"] != "pending":
                raise ChatApprovalDecided()
            turn = ProtectedChatTurn(
                TurnLeaseFence(session, row["holder"]),
                row["connection"],
                row["boot"],
                row["generation"],
            )
            self._current(db, now, turn)
            self._decide(db, now, request, decision)

    def status(self, session: str, request: str) -> dict[str, float | str]:
        """Consulta autenticada separada de reconciliação: nunca grava decisão."""
        with self._read() as db:
            now = _Clock.read()
            row = self._visible(db, now, session, request)
            state = self._project_state(db, now, row)
            return {"state": state, "expires_at": row["issued"] + _TTL}

    def _project_state(self, db, now, row):
        state = row["state"]
        if row["ended"] is not None:
            return state
        lease = TurnLeaseFence(row["session"], row["holder"])
        if state == "claimed":
            return (
                state
                if row["boot"] == now.boot and self._lease_current(db, now, lease)
                else "effect_unknown"
            )
        turn = ProtectedChatTurn(lease, row["connection"], row["boot"], row["generation"])
        try:
            scope = self._current(db, now, turn)
            _require(scope["generation"] == row["generation"])
        except ChatApprovalDenied:
            return "interrupted_not_executed"
        return state if now.valid(row) else "expired"

    def claim(self, turn: ProtectedChatTurn, request: str, *, target: bytes, plan: bytes):
        updated = False
        try:
            with self._transaction() as db:
                row, scope = self._pending(db, _Clock.read(), turn, request, "allowed")
                _require(
                    hmac.compare_digest(target, scope["target"])
                    and hmac.compare_digest(plan, row["plan"])
                )
                updated = (
                    db.execute(
                        "UPDATE chat_write_intents SET state='claimed' WHERE id=? AND state='allowed'",
                        (request,),
                    ).rowcount
                    == 1
                )
                _require(updated)
        except (OSError, sqlite3.Error):
            if updated:
                self.disconnect(turn)
            raise

    def finish(self, turn: ProtectedChatTurn, request: str, state: str):
        _require(state in ("not_executed", "succeeded", "effect_unknown"))
        with self._transaction() as db:
            now = _Clock.read()
            _require(now.boot == turn.boot and self._lease_current(db, now, turn.lease))
            change = db.execute(
                """UPDATE chat_write_intents SET state=?,ended=? WHERE state='claimed' AND id=?
                AND session=? AND holder=? AND connection=? AND boot=?""",
                (
                    state,
                    now.utc,
                    request,
                    turn.lease.session,
                    turn.lease.holder,
                    turn.connection,
                    turn.boot,
                ),
            )
            _require(change.rowcount == 1)

    def reconcile(self):
        """Reconciliação local: não reconstrói planos nem chama o executor."""
        with self._transaction() as db:
            self._reconcile(db, _Clock.read())

    def _reconcile(self, db, now):
        db.execute("DELETE FROM chat_write_intents WHERE ended<=?", (now.utc - _RETENTION,))
        for row in db.execute("SELECT * FROM chat_write_intents WHERE ended IS NULL").fetchall():
            final = self._project_state(db, now, row)
            if final != row["state"]:
                self._end(db, now, row["id"], final)

    def prepare_restore(self) -> dict[str, int]:
        """Invalida a autoridade em uma cópia isolada, com os processos originais parados."""
        with self._transaction() as db:
            now = _Clock.read()
            scopes = db.execute(
                """UPDATE chat_write_scopes SET active=0,generation=lower(hex(randomblob(16)))
                   WHERE active=1"""
            ).rowcount
            db.execute("UPDATE chat_write_turns SET active=0 WHERE active=1")
            db.execute(
                "DELETE FROM session_turn_leases WHERE conversation_id IN"
                " (SELECT session FROM chat_write_scopes)"
            )
            # Até um pending na cópia pode ter chegado a escrever após o backup.
            uncertain = db.execute(
                "UPDATE chat_write_intents SET state='effect_unknown',ended=? WHERE ended IS NULL",
                (now.utc,),
            ).rowcount
        return {"disabled_scopes": scopes, "uncertain_intents": uncertain}

    def local_history(self) -> list[dict[str, float | str | None]]:
        """Exportação administrativa, disponível mesmo sem um grant ativo."""
        with self._read() as db:
            now = _Clock.read()
            rows = db.execute(
                """SELECT * FROM chat_write_intents WHERE ended IS NULL OR ended>?
                   ORDER BY issued,id""",
                (now.utc - _RETENTION,),
            )
            return [
                {
                    "id": row["id"],
                    "state": self._project_state(db, now, row),
                    "expires_at": row["issued"] + _TTL,
                    "ended_at": row["ended"],
                }
                for row in rows
            ]

    @staticmethod
    def _end(db, now, request, state):
        db.execute(
            "UPDATE chat_write_intents SET state=?,ended=? WHERE id=?",
            (state, now.utc, request),
        )
