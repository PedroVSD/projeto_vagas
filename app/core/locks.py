"""Travas entre processos via advisory locks do Postgres.

São presas à conexão: se o processo morre, o banco as libera sozinho.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.core.database import engine

logger = logging.getLogger(__name__)

PIPELINE_LOCK = 718_001
SCHEDULER_LOCK = 718_002


class PipelineBusyError(RuntimeError):
    """Já existe uma coleta em andamento neste ou em outro processo."""

    def __init__(self) -> None:
        super().__init__("Já existe uma coleta em andamento. Tente de novo quando ela terminar.")


def _connect() -> Connection:
    return engine.connect().execution_options(isolation_level="AUTOCOMMIT")


def _try_lock(conn: Connection, key: int) -> bool:
    return bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar())


@contextmanager
def pipeline_lock() -> Iterator[None]:
    conn = _connect()
    try:
        if not _try_lock(conn, PIPELINE_LOCK):
            raise PipelineBusyError
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": PIPELINE_LOCK})
    finally:
        conn.close()


class Leadership:
    """Garante um único scheduler ativo entre API e workers."""

    def __init__(self, key: int = SCHEDULER_LOCK):
        self.key = key
        self._conn: Connection | None = None

    @property
    def is_held(self) -> bool:
        return self._conn is not None

    def hold(self) -> bool:
        """True se este processo é o líder (assume se a vaga estiver livre)."""
        try:
            if self._conn is not None:
                self._conn.execute(text("SELECT 1"))
                return True
            conn = _connect()
            try:
                if _try_lock(conn, self.key):
                    self._conn = conn
                    return True
            finally:
                if self._conn is not conn:
                    conn.close()
            return False
        except Exception as e:
            logger.warning("Scheduler sem acesso ao banco: %s", type(e).__name__)
            self._drop()
            return False

    def _drop(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            try:
                conn.invalidate()
                conn.close()
            except Exception:
                pass

    release = _drop
