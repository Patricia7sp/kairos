"""Quem pode entrar no painel: usuários, códigos de acesso e sessões.

Fica em `identity.db`, fora de `state.db`: contém e-mail e histórico de acesso,
e não deve acompanhar exportações de conversas nem prender o login à versão do
schema principal. Códigos e tokens de sessão nunca são gravados, só o HMAC ou o
hash deles.

**Um home, uma pessoa.** Conversas, memória e credenciais do home ainda não têm
dono. Enquanto o isolamento por usuário não existir, um segundo usuário ativo
leria tudo do primeiro, por isso o cadastro o recusa.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "ROLES",
    "HomeOccupied",
    "IdentityStore",
    "InvalidUser",
    "LoginPolicy",
    "WebUser",
    "normalize_email",
]

ROLES = frozenset({"owner", "admin", "user", "qa", "service"})
_EMAIL = re.compile(r"[^\s@<>\",;:\\]+@[^\s@<>\",;:\\]+\.[^\s@<>\",;:\\]+")
_HOUR = 3600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY NOT NULL,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
    created_at REAL NOT NULL,
    last_login_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_user ON users(active) WHERE active = 1;
CREATE TABLE IF NOT EXISTS login_codes (
    challenge_hash TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hmac TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0 CHECK(closed IN (0, 1))
);
CREATE TABLE IF NOT EXISTS web_sessions (
    id TEXT PRIMARY KEY NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS access_log (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
    event TEXT NOT NULL
);
"""


class InvalidUser(ValueError):
    """Dados de cadastro inválidos."""


class HomeOccupied(ValueError):
    """O home já tem um usuário ativo e ainda não isola dados por pessoa."""


@dataclass(frozen=True)
class LoginPolicy:
    code_ttl: float = 600
    resend_after: float = 60
    codes_per_hour: int = 6
    attempts_per_code: int = 5
    failures_per_hour: int = 15
    session_ttl: float = 30 * 24 * _HOUR
    session_idle: float = 7 * 24 * _HOUR


@dataclass(frozen=True)
class WebUser:
    id: str
    email: str
    name: str
    role: str


@dataclass(frozen=True)
class CodeRequest:
    """`code` só existe quando há e-mail a enviar; `challenge` existe sempre."""

    challenge: str
    email: str | None = None
    code: str | None = None


def normalize_email(value: str) -> str:
    email = value.strip().lower() if isinstance(value, str) else ""
    if len(email) > 254 or not _EMAIL.fullmatch(email) or not email.isprintable():
        raise InvalidUser("Informe um e-mail válido.")
    return email


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


class IdentityStore:
    def __init__(
        self,
        home: Path,
        *,
        policy: LoginPolicy | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._home = Path(home)
        self._path = self._home / "identity.db"
        self._policy = policy or LoginPolicy()
        self._clock = clock

    # --- infraestrutura ---

    def _connect(self) -> sqlite3.Connection:
        # Nasce 0600: criar e só depois restringir deixaria uma janela legível.
        os.close(os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(_SCHEMA)
        return db

    def _key(self) -> bytes:
        """Chave do HMAC dos códigos: seis dígitos sem chave cairiam por força bruta."""
        path = self._home / "identity.key"
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(secrets.token_bytes(32))
        key = path.read_bytes()
        if len(key) != 32:
            raise RuntimeError("identity.key inválida")
        return key

    def _code_hmac(self, challenge: str, code: str) -> str:
        message = f"{challenge}\0{code}".encode("utf-8", "surrogatepass")
        return hmac.digest(self._key(), message, "sha256").hex()

    def _log(self, db: sqlite3.Connection, event: str, user_id: str | None) -> None:
        db.execute(
            "INSERT INTO access_log(at, user_id, event) VALUES (?, ?, ?)",
            (self._clock(), user_id, event),
        )

    def _recent(self, db: sqlite3.Connection, event: str, user_id: str) -> int:
        return db.execute(
            "SELECT count(*) FROM access_log WHERE event=? AND user_id=? AND at>?",
            (event, user_id, self._clock() - _HOUR),
        ).fetchone()[0]

    # --- usuários ---

    def create_user(self, email: str, name: str, role: str) -> WebUser:
        email = normalize_email(email)
        name = name.strip() if isinstance(name, str) else ""
        if not name or len(name) > 80 or not name.isprintable():
            raise InvalidUser("Informe um nome de até 80 caracteres.")
        if role not in ROLES:
            raise InvalidUser("Perfil de acesso desconhecido.")
        user = WebUser(uuid.uuid4().hex, email, name, role)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users WHERE active=1").fetchone():
                raise HomeOccupied("Este Kairos já tem um usuário ativo.")
            if db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                raise InvalidUser("Este e-mail já está cadastrado.")
            db.execute(
                "INSERT INTO users(id, email, name, role, created_at) VALUES (?, ?, ?, ?, ?)",
                (user.id, email, name, role, self._clock()),
            )
            self._log(db, "user_created", user.id)
        return user

    def active_user(self) -> WebUser | None:
        if not self._path.exists():
            return None
        with closing(self._connect()) as db:
            row = db.execute("SELECT id, email, name, role FROM users WHERE active=1").fetchone()
        return WebUser(**row) if row else None

    def deactivate_user(self, user_id: str) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                "UPDATE users SET active=0 WHERE id=? AND active=1", (user_id,)
            ).rowcount
            if changed:
                self._close_codes(db, user_id)
                self._revoke(db, user_id, None)
                self._log(db, "user_deactivated", user_id)
        return bool(changed)

    # --- códigos ---

    @staticmethod
    def _close_codes(db: sqlite3.Connection, user_id: str) -> None:
        db.execute("UPDATE login_codes SET closed=1 WHERE user_id=?", (user_id,))

    def request_code(self, email: str) -> CodeRequest:
        """Pede um código. O retorno não distingue, para quem pediu, se o e-mail existe."""
        challenge = secrets.token_urlsafe(32)
        silent = CodeRequest(challenge)
        try:
            email = normalize_email(email)
        except InvalidUser:
            return silent
        now = self._clock()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute(
                "SELECT id FROM users WHERE email=? AND active=1", (email,)
            ).fetchone()
            if user is None:
                return silent
            last = db.execute(
                "SELECT max(created_at) FROM login_codes WHERE user_id=?", (user["id"],)
            ).fetchone()[0]
            if (last is not None and now - last < self._policy.resend_after) or self._recent(
                db, "code_requested", user["id"]
            ) >= self._policy.codes_per_hour:
                self._log(db, "code_throttled", user["id"])
                return silent
            code = f"{secrets.randbelow(1_000_000):06d}"
            self._close_codes(db, user["id"])
            db.execute("DELETE FROM login_codes WHERE expires_at<?", (now - _HOUR,))
            db.execute(
                "INSERT INTO login_codes(challenge_hash, user_id, code_hmac, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    _hash(challenge),
                    user["id"],
                    self._code_hmac(challenge, code),
                    now,
                    now + self._policy.code_ttl,
                ),
            )
            self._log(db, "code_requested", user["id"])
        return CodeRequest(challenge, email, code)

    def verify_code(self, challenge: str, code: str, *, device: str = "") -> str | None:
        """Troca o código por um token de sessão. Todo erro devolve o mesmo `None`."""
        now = self._clock()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT c.*, u.active FROM login_codes c JOIN users u ON u.id=c.user_id "
                "WHERE c.challenge_hash=?",
                (_hash(challenge),),
            ).fetchone()
            if (
                row is None
                or row["closed"]
                or not row["active"]
                or row["expires_at"] <= now
                or self._recent(db, "code_rejected", row["user_id"])
                >= self._policy.failures_per_hour
            ):
                return None
            if not hmac.compare_digest(row["code_hmac"], self._code_hmac(challenge, code)):
                attempts = row["attempts"] + 1
                db.execute(
                    "UPDATE login_codes SET attempts=?, closed=? WHERE challenge_hash=?",
                    (
                        attempts,
                        int(attempts >= self._policy.attempts_per_code),
                        row["challenge_hash"],
                    ),
                )
                self._log(db, "code_rejected", row["user_id"])
                return None
            self._close_codes(db, row["user_id"])
            token = secrets.token_urlsafe(32)
            device = "".join(c for c in device if c.isprintable())[:200]
            db.execute(
                "INSERT INTO web_sessions(id, token_hash, user_id, device, created_at,"
                " last_seen_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex,
                    _hash(token),
                    row["user_id"],
                    device,
                    now,
                    now,
                    now + self._policy.session_ttl,
                ),
            )
            db.execute("UPDATE users SET last_login_at=? WHERE id=?", (now, row["user_id"]))
            self._log(db, "login", row["user_id"])
        return token

    # --- sessões ---

    def session_user(self, token: str | None) -> WebUser | None:
        if not token or not self._path.exists():
            return None
        now = self._clock()
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT s.id AS session_id, s.last_seen_at, u.id, u.email, u.name, u.role "
                "FROM web_sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>? "
                "AND s.last_seen_at>? AND u.active=1",
                (_hash(token), now, now - self._policy.session_idle),
            ).fetchone()
            if row is None:
                return None
            # Um registro por minuto basta para a inatividade e poupa uma escrita por requisição.
            if now - row["last_seen_at"] >= 60:
                db.execute(
                    "UPDATE web_sessions SET last_seen_at=? WHERE id=?", (now, row["session_id"])
                )
        return WebUser(row["id"], row["email"], row["name"], row["role"])

    def _revoke(self, db: sqlite3.Connection, user_id: str, session_id: str | None) -> int:
        return db.execute(
            "UPDATE web_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL"
            " AND (? IS NULL OR id=?)",
            (self._clock(), user_id, session_id, session_id),
        ).rowcount

    def logout(self, token: str) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id, user_id FROM web_sessions WHERE token_hash=?", (_hash(token),)
            ).fetchone()
            if row is None or not self._revoke(db, row["user_id"], row["id"]):
                return False
            self._log(db, "logout", row["user_id"])
        return True

    def revoke_sessions(self, user_id: str, session_id: str | None = None) -> int:
        """Encerra uma sessão da pessoa ou, sem `session_id`, todas."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            count = self._revoke(db, user_id, session_id)
            if count:
                self._log(db, "sessions_revoked", user_id)
        return count

    def sessions(self, user_id: str) -> list[dict]:
        now = self._clock()
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id, device, created_at, last_seen_at, expires_at FROM web_sessions "
                "WHERE user_id=? AND revoked_at IS NULL AND expires_at>? AND last_seen_at>? "
                "ORDER BY last_seen_at DESC",
                (user_id, now, now - self._policy.session_idle),
            ).fetchall()
        return [dict(row) for row in rows]

    def access_log(self, user_id: str, limit: int = 100) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT at, event FROM access_log WHERE user_id=? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]
