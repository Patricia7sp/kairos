"""Migração de schema incremental e idempotente, e reparo de corrupção.

RF-17, RF-18. Reconstruído de `_reversa_sdd/hermes-state/` (Tarefa 05).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

from kairos_state import schema as _schema
from kairos_state.audit_schema import (
    AUDIT_RESTORE_SQL,
    AUDIT_SCHEMA_SQL,
    AUDIT_SUPERVISION_SQL,
    AUDIT_TASK_SQL,
    AUDIT_TIMEOUT_SQL,
)
from kairos_state.connection import read_schema_version
from kairos_state.cron_schema import CRON_SCHEMA_SQL
from kairos_state.notepad_schema import NOTEPAD_SCHEMA_SQL
from kairos_state.runtime_project_schema import RUNTIME_PROJECT_SCHEMA_SQL
from kairos_state.runtime_schema import RUNTIME_SCHEMA_SQL, execute_schema
from kairos_state.runtime_task_schema import RUNTIME_TASK_SCHEMA_SQL, TASK_SOURCES_SQL
from kairos_state.shares_schema import SHARES_SCHEMA_SQL
from kairos_state.skill_adoptions_schema import (
    ADOPTION_TABLES,
    migrate_adoptions,
    repair_adoption_triggers,
    validate_adoption_schema,
)
from kairos_state.skill_mutations_schema import SKILL_MUTATIONS_SCHEMA_SQL
from kairos_state.skill_org_schema import (
    ORG_TABLES,
    migrate_org_protections,
    repair_org_triggers,
    validate_org_schema,
)
from kairos_state.skill_publications_schema import (
    PUBLICATION_TABLES,
    migrate_publications,
    repair_publication_objects,
    validate_publication_schema,
)
from kairos_state.skill_removals_schema import (
    SKILL_REMOVALS_SCHEMA_SQL,
    SKILL_REMOVALS_TRIGGERS_SQL,
)
from kairos_state.skill_writer import register_skill_writer
from kairos_state.skills_schema import SKILLS_SCHEMA_SQL
from kairos_state.task_control_schema import TASK_CONTROL_SCHEMA_SQL

__all__ = [
    "CANONICAL_TABLES",
    "CORRUPTION_MARKERS",
    "DERIVED_OBJECTS",
    "MIGRATIONS",
    "CanonicalRowsModified",
    "Migration",
    "backup_corrupt_db",
    "canonical_fingerprint",
    "is_corruption_error",
    "migrate",
    "repair_derived_objects",
]

#: Marcadores de dano estrutural. Distintos de "disco cheio" e de "ocupado":
#: liberar espaço não conserta um arquivo malformado, e repetir a escrita
#: também não — o caminho é reparo, não retry.
CORRUPTION_MARKERS = (
    "database disk image is malformed",
    "file is not a database",
    "file is encrypted or is not a database",
    "database corruption",
)


def is_corruption_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in CORRUPTION_MARKERS)


class Migration:
    def __init__(
        self, version: int, description: str, apply: Callable[[sqlite3.Connection], None]
    ) -> None:
        self.version = version
        self.description = description
        self.apply = apply


def _v1_base_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, _schema.SCHEMA_SQL)
    execute_schema(conn, _schema.FTS_SQL)
    execute_schema(conn, _schema.FTS_TRIGGERS)


def _v2_runtime_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, RUNTIME_SCHEMA_SQL)


def _v12_runtime_project_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, RUNTIME_PROJECT_SCHEMA_SQL)


def _v13_runtime_task_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, RUNTIME_TASK_SCHEMA_SQL)


def _v14_audit_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, AUDIT_SCHEMA_SQL)


def _v15_audit_supervision(conn: sqlite3.Connection) -> None:
    execute_schema(conn, AUDIT_SUPERVISION_SQL)


def _v16_audit_restore(conn: sqlite3.Connection) -> None:
    execute_schema(conn, AUDIT_RESTORE_SQL)


def _v17_audit_timeout(conn: sqlite3.Connection) -> None:
    execute_schema(conn, AUDIT_TIMEOUT_SQL)


def _v18_task_sources(conn: sqlite3.Connection) -> None:
    execute_schema(conn, AUDIT_TASK_SQL)
    execute_schema(conn, TASK_SOURCES_SQL)


def _v19_task_controls(conn: sqlite3.Connection) -> None:
    execute_schema(conn, TASK_CONTROL_SCHEMA_SQL)


def _v20_proof_handles(conn: sqlite3.Connection) -> None:
    """Sem DDL: a versão declara que as provas de árvore podem trazer `handle`.

    Clientes anteriores recusam o ledger pela versão em vez de tropeçar na chave
    nova (D-FS.FD2); abaixo dela, as provas continuam no formato antigo.
    """


def _v21_installation_identity(conn: sqlite3.Connection) -> None:
    """Sem DDL: a versão declara que o ledger pode ter adoções que, com o mesmo
    (dev, ino) da instalação corrente, começam uma instalação nova por prova de
    handle divergente. O cliente anterior as leria como incoerentes; pela versão,
    ele recusa antes de ler (D-FS.FD2, FD-3).
    """


def _v22_session_organization(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE session_organization (
            session_id TEXT PRIMARY KEY NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            folder TEXT NOT NULL DEFAULT '' CHECK(length(folder) <= 60),
            favorite INTEGER NOT NULL DEFAULT 0 CHECK(favorite IN (0, 1))
        )
        """
    )


def _v3_cron_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, CRON_SCHEMA_SQL)


def _v4_notepad_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, NOTEPAD_SCHEMA_SQL)


def _v5_shares_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, SHARES_SCHEMA_SQL)


def _v6_skills_schema(conn: sqlite3.Connection) -> None:
    execute_schema(conn, SKILLS_SCHEMA_SQL)


def _v7_skill_mutations(conn: sqlite3.Connection) -> None:
    execute_schema(conn, SKILL_MUTATIONS_SCHEMA_SQL)


def _v8_skill_removals(conn: sqlite3.Connection) -> None:
    execute_schema(conn, SKILL_REMOVALS_SCHEMA_SQL)
    conn.execute(
        "INSERT INTO skill_mutation_timeline(legacy_event) SELECT sequence FROM skill_mutation_events ORDER BY sequence"
    )
    execute_schema(conn, SKILL_REMOVALS_TRIGGERS_SQL)


#: Cada degrau é aplicado **uma vez**, em ordem, e grava a versão na mesma
#: transação. Rodar duas vezes não altera o resultado (RF-17): a versão
#: registrada faz o segundo passe não encontrar degrau pendente.
MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "schema base — forma final do v26 do legado", _v1_base_schema),
    Migration(2, "sessões e journal durável de agent runtime", _v2_runtime_schema),
    Migration(3, "ledger durável de agendamentos", _v3_cron_schema),
    Migration(4, "notepad durável por job de agendamentos", _v4_notepad_schema),
    Migration(5, "compartilhamento de conversas por link", _v5_shares_schema),
    Migration(6, "catálogo imutável e assets de skills por sessão", _v6_skills_schema),
    Migration(7, "journal reversível de autoria manual de skills", _v7_skill_mutations),
    Migration(8, "snapshots binários e timeline de remoção de skills", _v8_skill_removals),
    Migration(9, "adoção revogável e timeline canônica de autoridade", migrate_adoptions),
    Migration(10, "proteção organizacional ligada à instalação", migrate_org_protections),
    Migration(11, "aquisição e publicação coordenada de skills", migrate_publications),
    Migration(12, "projetos vinculados às sessões de runtime", _v12_runtime_project_schema),
    Migration(13, "tarefas e dependências de turnos do runtime", _v13_runtime_task_schema),
    Migration(14, "execuções persistidas de auditoria estática", _v14_audit_schema),
    Migration(15, "supervisão e cancelamento de auditorias", _v15_audit_supervision),
    Migration(16, "vínculo de auditorias com selo externo de restauração", _v16_audit_restore),
    Migration(17, "registro explícito do prazo de auditoria", _v17_audit_timeout),
    Migration(18, "tarefas com fonte canônica de turno ou de auditoria", _v18_task_sources),
    Migration(19, "vaga pesada, cancelamento em árvore e pausa de tarefas", _v19_task_controls),
    Migration(20, "provas de árvore com handle da geração do inode", _v20_proof_handles),
    Migration(
        21,
        "instalação nova sobre inode reusado e identidade com handle",
        _v21_installation_identity,
    ),
    Migration(22, "pastas e favoritos de conversas", _v22_session_organization),
)


def migrate(conn: sqlite3.Connection, *, target: int | None = None) -> int:
    """Aplica os degraus pendentes. Devolve a versão final.

    Idempotente por construção: cada degrau roda dentro de uma transação que
    também grava a nova versão. Interromper no meio deixa o banco na versão
    anterior, íntegro — nunca num estado intermediário sem nome.
    """
    ceiling = target if target is not None else _schema.SCHEMA_VERSION
    supported = max(migration.version for migration in MIGRATIONS)
    if type(ceiling) is not int or not 0 <= ceiling <= supported:
        raise sqlite3.OperationalError("alvo de schema não suportado")
    if conn.in_transaction:
        raise sqlite3.OperationalError("cannot migrate inside an existing transaction")

    register_skill_writer(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = read_schema_version(conn)
        if current is not None and current > supported:
            raise sqlite3.OperationalError("schema futuro não suportado")
        if current is None:
            current = 0
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
            conn.execute("INSERT INTO schema_version(version) VALUES (0)")

        for migration in MIGRATIONS:
            if migration.version <= current or migration.version > ceiling:
                continue
            migration.apply(conn)
            conn.execute("UPDATE schema_version SET version = ?", (migration.version,))
            current = migration.version
        if current >= 9:
            validate_adoption_schema(conn)
        if current >= 10:
            validate_org_schema(conn)
        if current >= 11:
            validate_publication_schema(conn)
    except BaseException:
        conn.rollback()
        register_skill_writer(conn)
        raise
    else:
        conn.commit()
    register_skill_writer(conn)
    return current


def backup_corrupt_db(db_path: str | os.PathLike[str], *, now: float | None = None) -> Path:
    """Preserva o arquivo danificado antes de recriar (RF-18).

    Nome: ``<arquivo>.zeroed-<timestamp>-<pid>.bak``, com sufixo ``-<n>`` em
    colisão. Reparar sem preservar destruiria a única cópia do transcript do
    usuário — e um banco malformado costuma ter a maior parte dos dados
    recuperável por ferramenta externa.
    """
    source = Path(db_path)
    stamp = int(now if now is not None else time.time())
    base = source.with_name(f"{source.name}.zeroed-{stamp}-{os.getpid()}.bak")

    target = base
    counter = 1
    while target.exists():
        target = source.with_name(f"{base.name}-{counter}")
        counter += 1

    shutil.copy2(source, target)
    return target


# ---------------------------------------------------------------------------
# Invariante 6 — o reparo NUNCA modifica linha canônica
# ---------------------------------------------------------------------------

#: Tabelas cujas linhas são o dado do usuário. O reparo pode recriar índices,
#: gatilhos, tabelas FTS e objetos derivados — nunca tocar nestas.
CANONICAL_TABLES = (
    ADOPTION_TABLES
    | ORG_TABLES
    | PUBLICATION_TABLES
    | frozenset(
        {
            "audit_runs",
            "audit_state_guard",
            "cron_notepad",
            "executions",
            "sessions",
            "session_organization",
            "messages",
            "system_prompts",
            "runtime_sessions",
            "runtime_session_projects",
            "runtime_tasks",
            "runtime_task_dependencies",
            "task_admission_control",
            "task_cancel_requests",
            "task_heavy_slot",
            "runtime_turns",
            "runtime_events",
            "runtime_approvals",
            "runtime_directory_leases",
            "runtime_queue",
            "skill_catalogs",
            "skill_catalog_assets",
            "skill_mutation_operations",
            "skill_mutation_events",
            "skill_mutation_contents",
            "skill_tree_operations",
            "skill_tree_events",
            "skill_tree_snapshots",
            "skill_tree_blobs",
            "skill_mutation_timeline",
        }
    )
)

#: Derivados: reconstrutíveis a partir das canônicas, e portanto descartáveis
#: no reparo.
DERIVED_OBJECTS = frozenset(
    {
        "messages_fts",
        "messages_fts_trigram",
        "messages_fts_cjk",
        "messages_fts_trigram_src",
        "messages_fts_cjk_src",
    }
)


class CanonicalRowsModified(RuntimeError):
    """Invariante 6 violado: o reparo mexeu em dado do usuário."""


def canonical_fingerprint(conn: sqlite3.Connection) -> dict[str, tuple[int, int | None]]:
    """`(contagem, max(rowid))` por tabela canônica.

    É barato e suficiente: qualquer `DELETE`, `INSERT` ou re-sequenciamento
    move um dos dois. Não pretende detectar edição de conteúdo em linha
    existente — o reparo não tem caminho que faça isso, e um hash de conteúdo
    inteiro custaria uma varredura completa a cada verificação.
    """
    out: dict[str, tuple[int, int | None]] = {}
    for table in sorted(CANONICAL_TABLES):
        try:
            row = conn.execute(f"SELECT COUNT(*), MAX(rowid) FROM {table}").fetchone()  # noqa: S608 — nome de tabela vem de CANONICAL_TABLES, constante do módulo
        except sqlite3.OperationalError:
            continue
        out[table] = (int(row[0]), row[1])
    return out


def repair_derived_objects(conn: sqlite3.Connection) -> list[str]:
    """Recria os objetos derivados. **Não toca em linha canônica.**

    O reparo é o caminho em que essa distinção mais importa: um índice FTS
    corrompido é reconstruível, mas o transcript não. Confundir os dois num
    momento de pânico é como se perde o dado do usuário.

    Devolve os objetos recriados, e levanta se a impressão digital canônica
    mudou — a verificação é a imposição, não um comentário.
    """
    antes = canonical_fingerprint(conn)

    recriados: list[str] = []
    with conn:
        for obj in ("messages_fts_cjk", "messages_fts_trigram", "messages_fts"):
            existe = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (obj,)).fetchone()
            if existe:
                conn.execute(f"DROP TABLE IF EXISTS {obj}")
                recriados.append(obj)
        for view in ("messages_fts_trigram_src", "messages_fts_cjk_src"):
            conn.execute(f"DROP VIEW IF EXISTS {view}")
        conn.executescript(_schema.FTS_SQL)
        conn.executescript(_schema.FTS_TRIGGERS)
        conn.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
        conn.execute(
            "INSERT INTO messages_fts_trigram(rowid,content,tool_name,tool_calls) "
            "SELECT id,content,tool_name,tool_calls FROM messages_fts_trigram_src"
        )

    observed = read_schema_version(conn)
    if observed is not None and observed >= 9:
        with conn:
            if 11 <= observed <= _schema.SCHEMA_VERSION:
                recriados.extend(repair_publication_objects(conn))
            elif observed == 10:
                repair_org_triggers(conn)
            elif observed == 9:
                repair_adoption_triggers(conn)
            else:
                raise sqlite3.DatabaseError("schema futuro não suportado para reparo")
            validate_adoption_schema(conn)

    depois = canonical_fingerprint(conn)
    if antes != depois:
        raise CanonicalRowsModified(
            f"o reparo alterou linhas canônicas: antes={antes} depois={depois}"
        )
    return recriados
