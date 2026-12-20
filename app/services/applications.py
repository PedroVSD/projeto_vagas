"""Acompanhamento de candidaturas, usado pelo painel e pelos botões do Telegram."""

from __future__ import annotations

from datetime import UTC, datetime

from app.models.job import JOB_STATUSES, Job

# a partir daqui a candidatura foi enviada
_APPLIED = ("applied", "interview", "closed")


def set_status(job: Job, status: str) -> None:
    """Muda o andamento e mantém a data da candidatura coerente. Quem chama faz o commit."""
    if status not in JOB_STATUSES:
        raise ValueError(f"status desconhecido: {status}")
    if job.status == status:
        return
    now = datetime.now(UTC)
    job.status = status
    job.status_changed_at = now
    if status in ("applied", "interview"):
        job.applied_at = job.applied_at or now
    elif status not in _APPLIED:
        job.applied_at = None
