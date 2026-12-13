"""Capability explícita dos clientes que entendem a autoridade revogável."""

import sqlite3

from kairos_state.schema import SCHEMA_VERSION

#: Primeira versão global cujo ledger aceita `handle` nas provas de árvore.
PROOF_HANDLE_SCHEMA = 20


def ledger_accepts_handles(connection) -> bool:
    """Abaixo da versão, as provas são gravadas no formato anterior (sem `handle`)."""
    row = connection.execute("SELECT version FROM schema_version").fetchone()
    return row is not None and type(row[0]) is int and row[0] >= PROOF_HANDLE_SCHEMA


def require_known_schema(connection) -> None:
    """Recusa pela versão, antes de ler qualquer prova, o ledger de um cliente mais novo.

    Sem isso a leitura tropeça no formato novo e só consegue dizer "incoerente".
    """
    from kairos_skills.mutation_contract import SkillMutationError

    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='schema_version'"
        ).fetchone()
        rows = (
            []
            if exists is None
            else connection.execute("SELECT version FROM schema_version").fetchall()
        )
    except sqlite3.DatabaseError:
        # Banco ilegível segue o tratamento que já existia; aqui só se decide a
        # versão de um banco legível.
        return
    if len(rows) == 1 and type(rows[0][0]) is not int:
        raise SkillMutationError(
            "corrupt",
            "Versão do ledger inválida; nada foi alterado.",
            reason="ledger_version",
        )
    if len(rows) == 1 and rows[0][0] > SCHEMA_VERSION:
        raise SkillMutationError(
            "corrupt",
            "Ledger de skills gravado por uma versão mais nova do Kairos; "
            "atualize o Kairos antes de usá-lo. Nada foi alterado.",
            reason="ledger_version",
        )


def skill_ledger_version(observed):
    """Identifica a revisão de skills em versões globais com migrações alheias."""
    if type(observed) is int and 11 <= observed <= SCHEMA_VERSION:
        return 11
    return observed


def register_mutation_writer(connection):
    """Fronteira pública dos escritores; registro SQL puro continua no bootstrap."""
    import logging

    from kairos_skills.mutation_contract import SkillMutationError

    try:
        register_skill_writer(connection)
    except sqlite3.DatabaseError:
        logging.getLogger(__name__).warning(
            "skill_mutation_write_refused",
            extra={
                "action": "mutate",
                "phase": "capability",
                "kind": "corrupt",
                "reason": "schema_attestation_failed",
            },
        )
        raise SkillMutationError(
            "corrupt", "Ledger de skills incoerente; arquivos preservados."
        ) from None


def register_skill_writer(connection: sqlite3.Connection) -> None:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name='schema_version'"
    ).fetchone()
    rows = (
        []
        if exists is None
        else connection.execute("SELECT version FROM schema_version").fetchall()
    )
    observed = rows[0][0] if len(rows) == 1 and type(rows[0][0]) is int else 0
    observed = skill_ledger_version(observed)
    if observed == 11:
        from kairos_state.skill_publications_schema import validate_publication_schema

        connection.create_function("kairos_skill_writer_version", 0, lambda: 0)
        validate_publication_schema(connection)
    version = 11 if observed == 11 else (10 if observed >= 10 else (9 if observed >= 9 else 8))
    connection.create_function("kairos_skill_writer_version", 0, lambda: version)
