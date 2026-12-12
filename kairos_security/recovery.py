"""Protocolo administrativo offline para reabrir o estado de auditoria."""

from pathlib import Path

from kairos_state.audit_guard import AuditRestoreUnverified, AuditStateGuard
from kairos_tools.authorization import AuditAuthority


class AuditRecovery:
    def __init__(self, authority: AuditAuthority, db_path: Path, *, anchor: Path):
        self._authority = authority
        self._state = AuditStateGuard(db_path, anchor, authority.home)

    @staticmethod
    def _epoch(db):
        row = db.execute("SELECT epoch FROM policy WHERE singleton=1").fetchone()
        if row is None or type(row["epoch"]) is not int or not 0 < row["epoch"] < 2**62:
            raise AuditRestoreUnverified("restore_invalid_policy")
        return row["epoch"]

    def prepare(self) -> str:
        """Fecha os consumidores antes que o operador instale backups.

        Recusa com `restore_never_provisioned` quando a autoridade nunca criou o
        coletor (a saída é o provisionamento inicial) e com `restore_busy` quando
        um coletor ou a trava administrativa ainda estão em uso.
        """
        if not self._authority.collector_provisioned():
            raise AuditRestoreUnverified("restore_never_provisioned")
        try:
            return self._prepare()
        except BlockingIOError:
            raise AuditRestoreUnverified("restore_busy") from None

    def _prepare(self) -> str:
        with self._authority.coordinate_restore(preparing=True) as (db, binding, collector):
            if self._authority.audit_state_status(db) is None:
                raise AuditRestoreUnverified("restore_installation_missing")
            epoch = self._epoch(db)
            ticket, floor = self._state.prepare_restore(collector=collector, epoch=epoch)
            self._authority.reset_restore_state(
                db, binding, active=False, epoch=max(epoch, floor + 1)
            )
            return ticket

    def reopen(self, ticket: str) -> None:
        """Religa as bases instaladas com cadastro e concessões novos."""
        with (
            self._authority.coordinate_restore(preparing=False) as (db, binding, collector),
            self._state.restore_connection(
                ticket, collector=collector, authority=binding[2:], epoch=self._epoch(db)
            ) as epoch,
        ):
            self._authority.reset_restore_state(db, binding, active=True, epoch=epoch)
            db.commit()
