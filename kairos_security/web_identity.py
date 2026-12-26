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
import stat
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "ROLES",
    "HomeOccupied",
    "IdentityStore",
    "InvalidUser",
    "LoginPolicy",
    "TooManyRequests",
    "WebUser",
    "normalize_email",
]

ROLES = frozenset({"owner", "admin", "user", "qa", "service"})
_EMAIL = re.compile(r"[^\s@<>\",;:\\]+@[^\s@<>\",;:\\]+\.[^\s@<>\",;:\\]+")
_HOUR = 3600
_DAY = 24 * _HOUR
#: Quanto tempo o histórico de acesso e as sessões encerradas ficam guardados.
_RETENTION = 90 * _DAY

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
    user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
    email_hmac TEXT NOT NULL,
    source TEXT NOT NULL,
    code_hmac TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0 CHECK(closed IN (0, 1))
);
CREATE INDEX IF NOT EXISTS login_codes_email ON login_codes(email_hmac, created_at);
CREATE INDEX IF NOT EXISTS login_codes_source ON login_codes(source, created_at);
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
CREATE INDEX IF NOT EXISTS access_log_at ON access_log(at);
"""


class InvalidUser(ValueError):
    """Dados de cadastro inválidos."""


class HomeOccupied(ValueError):
    """O home já tem um usuário ativo e ainda não isola dados por pessoa."""


class TooManyRequests(Exception):
    """Pedido fora do ritmo permitido. O código já enviado continua valendo."""

    def __init__(self, retry_after: float) -> None:
        super().__init__("Aguarde antes de pedir outro código.")
        self.retry_after = max(1, round(retry_after))


@dataclass(frozen=True)
class LoginPolicy:
    """Ritmos do login.

    `attempts_per_code` vezes `codes_per_day` é o máximo de palpites diários
    contra uma conta: com seis dígitos, 100 em um milhão. O teto por origem só
    contém volume: atrás do proxy, todos os navegadores chegam como uma origem só.
    """

    code_ttl: float = 600
    resend_after: float = 60
    codes_per_hour_per_source: int = 60
    codes_per_day: int = 20
    attempts_per_code: int = 5
    session_ttl: float = 30 * _DAY
    session_idle: float = 7 * _DAY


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
        # O banco nunca é aberto por fora do SQLite: em POSIX, fechar qualquer
        # descritor do arquivo solta as travas que o processo tem sobre ele.
        self._create_private(self._path, b"")
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(_SCHEMA)
        return db

    def _create_private(self, path: Path, content: bytes) -> None:
        """Garante um arquivo comum 0600, criado já completo se ainda não existir.

        O nome definitivo só aparece no fim: uma queda no meio da escrita deixaria
        uma chave vazia e o login travado.
        """
        if not os.path.lexists(path):
            self._publish(path, content)
        status = path.lstat()
        if not stat.S_ISREG(status.st_mode):
            raise OSError(f"{path.name} não é um arquivo comum")
        if stat.S_IMODE(status.st_mode) != 0o600:
            path.chmod(0o600)

    def _publish(self, path: Path, content: bytes) -> None:
        descriptor, temporary = tempfile.mkstemp(prefix=".identity-", dir=self._home)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            with suppress(FileExistsError):
                os.link(temporary, path)
        finally:
            os.unlink(temporary)

    def _key(self) -> bytes:
        """Chave do HMAC dos códigos: seis dígitos sem chave cairiam por força bruta."""
        path = self._home / "identity.key"
        self._create_private(path, secrets.token_bytes(32))
        key = path.read_bytes()
        if len(key) != 32:
            raise RuntimeError("identity.key inválida")
        return key

    def _hmac(self, purpose: str, *parts: str) -> str:
        message = "\0".join((purpose, *parts)).encode("utf-8", "surrogatepass")
        return hmac.digest(self._key(), message, "sha256").hex()

    def _log(self, db: sqlite3.Connection, event: str, user_id: str | None) -> None:
        db.execute(
            "INSERT INTO access_log(at, user_id, event) VALUES (?, ?, ?)",
            (self._clock(), user_id, event),
        )

    def _prune(self, db: sqlite3.Connection) -> None:
        now = self._clock()
        db.execute("DELETE FROM login_codes WHERE created_at<?", (now - _DAY,))
        db.execute("DELETE FROM access_log WHERE at<?", (now - _RETENTION,))
        db.execute("DELETE FROM web_sessions WHERE expires_at<?", (now - _RETENTION,))

    # --- usuários ---

    def create_user(self, email: str, name: str, role: str) -> WebUser:
        email = normalize_email(email)
        name = name.strip() if isinstance(name, str) else ""
        if not name or len(name) > 80 or not name.isprintable():
            raise InvalidUser("Informe um nome de até 80 caracteres.")
        if role not in ROLES:
            raise InvalidUser("Perfil de acesso desconhecido.")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users WHERE active=1").fetchone():
                raise HomeOccupied("Este Kairos já tem um usuário ativo.")
            # Quem foi desativado volta com o mesmo registro e o mesmo histórico.
            row = db.execute(
                "INSERT INTO users(id, email, name, role, created_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(email) DO UPDATE SET name=excluded.name, role=excluded.role, active=1 "
                "RETURNING id",
                (uuid.uuid4().hex, email, name, role, self._clock()),
            ).fetchone()
            self._log(db, "user_activated", row["id"])
        return WebUser(row["id"], email, name, role)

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

    def _throttle(self, db: sqlite3.Connection, email_hmac: str, source: str) -> None:
        """Conta por e-mail digitado, exista ou não: a espera não revela o cadastro."""
        now = self._clock()

        def created(where: str, value: str, window: float) -> list[float]:
            return [
                row[0]
                for row in db.execute(
                    f"SELECT created_at FROM login_codes WHERE {where}=? AND created_at>? "  # noqa: S608 — coluna fixa, escolhida abaixo
                    "ORDER BY created_at",
                    (value, now - window),
                )
            ]

        policy = self._policy
        if recent := created("email_hmac", email_hmac, policy.resend_after):
            raise TooManyRequests(recent[-1] + policy.resend_after - now)
        by_source = created("source", source, _HOUR)
        if len(by_source) >= policy.codes_per_hour_per_source:
            raise TooManyRequests(by_source[-policy.codes_per_hour_per_source] + _HOUR - now)
        by_email = created("email_hmac", email_hmac, _DAY)
        if len(by_email) >= policy.codes_per_day:
            raise TooManyRequests(by_email[-policy.codes_per_day] + _DAY - now)

    def request_code(self, email: str, *, source: str, previous: str = "") -> CodeRequest:
        """Pede um código. Quem pediu não descobre, pelo retorno, se o e-mail existe.

        `previous` é o pedido anterior do mesmo navegador, que o reenvio invalida.
        Pedidos de outros navegadores não são derrubados: do contrário, quem soubesse
        o e-mail impediria a pessoa de entrar só repetindo pedidos.
        """
        email = normalize_email(email)
        now = self._clock()
        challenge = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1_000_000):06d}"
        email_hmac = self._hmac("email", email)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._prune(db)
            self._throttle(db, email_hmac, source)
            user = db.execute(
                "SELECT id FROM users WHERE email=? AND active=1", (email,)
            ).fetchone()
            user_id = user["id"] if user else None
            db.execute(
                "UPDATE login_codes SET closed=1 WHERE challenge_hash=? AND email_hmac=?",
                (_hash(previous), email_hmac),
            )
            # Grava também para e-mail desconhecido: o mesmo trabalho leva o mesmo tempo.
            db.execute(
                "INSERT INTO login_codes(challenge_hash, user_id, email_hmac, source, code_hmac,"
                " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _hash(challenge),
                    user_id,
                    email_hmac,
                    source,
                    self._hmac("code", challenge, code),
                    now,
                    now + self._policy.code_ttl,
                ),
            )
            self._log(db, "code_requested", user_id)
        return CodeRequest(challenge, email, code) if user_id else CodeRequest(challenge)

    def verify_code(self, challenge: str, code: str, *, device: str = "") -> str | None:
        """Troca o código por um token de sessão. Todo erro devolve o mesmo `None`."""
        now = self._clock()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT c.*, u.active FROM login_codes c LEFT JOIN users u ON u.id=c.user_id "
                "WHERE c.challenge_hash=?",
                (_hash(challenge),),
            ).fetchone()
            if row is None or row["closed"] or row["expires_at"] <= now:
                return None
            matches = hmac.compare_digest(row["code_hmac"], self._hmac("code", challenge, code))
            # E-mail sem cadastro percorre o mesmo caminho do código errado: sair
            # antes responderia mais rápido e denunciaria quem existe.
            if not (matches and row["active"]):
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
            # Só este código: outro aparelho pode estar com o dele em mãos.
            db.execute(
                "UPDATE login_codes SET closed=1 WHERE challenge_hash=?", (row["challenge_hash"],)
            )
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

    def session_id(self, token: str | None) -> str | None:
        """Qual sessão da lista é a de quem pergunta."""
        if not token or not self._path.exists():
            return None
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT id FROM web_sessions WHERE token_hash=?", (_hash(token),)
            ).fetchone()
        return row["id"] if row else None

    def _revoke(self, db: sqlite3.Connection, user_id: str, session_id: str | None) -> int:
        return db.execute(
            "UPDATE web_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL"
            " AND (? IS NULL OR id=?)",
            (self._clock(), user_id, session_id, session_id),
        ).rowcount

    def logout(self, token: str) -> bool:
        if not self._path.exists():
            if (self._home / "identity.key").exists():
                # Já houve login por código aqui: se o banco voltar, a sessão volta junto.
                raise OSError("identity.db ausente")
            return False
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
