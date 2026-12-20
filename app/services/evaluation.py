"""Depois da coleta: análise do LLM em fila e aviso das melhores vagas.

A fila vai da maior nota para a menor e espera o intervalo entre chamadas, em vez de pular
vagas. Só depois são enviados os avisos imediatos, até o limite do dia; o resto concorre ao
resumo diário.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from app.core.runtime_config import get_config
from app.models.job import Job
from app.models.job_score import JobScore
from app.models.notification import Notification
from app.notifications import service as notifications
from app.scoring.filters import is_relevant
from app.services.score_service import (
    refresh_outdated_scores,
    score_and_persist,
    score_payload,
)

logger = logging.getLogger(__name__)

# vagas que sumiram das fontes há mais tempo que isso não são analisadas nem avisadas
RECENT = timedelta(days=7)
# falhas seguidas que indicam serviço fora do ar
MAX_FAILURES = 3

# interrompe as esperas quando a aplicação está encerrando
stop_event = threading.Event()
_last_llm_call: float | None = None


def _wait_turn(seconds: int) -> bool:
    """Espera o intervalo desde a última chamada. False se a aplicação estiver encerrando."""
    global _last_llm_call
    if _last_llm_call is not None:
        stop_event.wait(max(0.0, seconds - (time.monotonic() - _last_llm_call)))
    _last_llm_call = time.monotonic()
    return not stop_event.is_set()


def _open_jobs(db: Session) -> Query:
    """Vagas recentes, ainda sem decisão do usuário e nunca avisadas."""
    sent = db.query(Notification.job_id).filter(Notification.status == "sent")
    return (
        db.query(Job, JobScore)
        .join(JobScore, Job.id == JobScore.job_id)
        .filter(
            Job.status == "new",
            Job.last_seen_at >= datetime.now(UTC) - RECENT,
            Job.id.not_in(sent),
        )
    )


def job_is_relevant(job: Job) -> bool:
    """Confere a vaga salva com o perfil atual, que pode ter mudado desde a coleta."""
    return is_relevant(
        {
            "title": job.title,
            "description": job.description,
            "modality": job.modality,
            "seniority": job.seniority,
            "technologies": job.technologies,
        }
    )[0]


def evaluate_pending(db: Session) -> dict[str, int]:
    """Passa a fila pelo LLM. Sem LLM disponível, libera as vagas com a nota heurística."""
    from app.scoring.llm import get_llm_provider

    cfg = get_config()
    started = datetime.now(UTC)

    def queue() -> Query:
        return _open_jobs(db).filter(
            JobScore.heuristic_score >= get_config().score_threshold,
            JobScore.llm_score.is_(None),
            # cada vaga é tentada no máximo uma vez por rodada
            or_(JobScore.evaluated_at.is_(None), JobScore.evaluated_at < started),
        )

    def release_all() -> None:
        for _, score in queue().filter(JobScore.evaluated_at.is_(None)):
            score.evaluated_at = datetime.now(UTC)
        db.commit()

    if not get_llm_provider().is_enabled():
        release_all()
        return {"evaluated": 0, "waiting": 0}

    done = failures = 0
    while done < cfg.llm_max_per_run:
        # consulta de novo a cada volta: vagas coletadas no meio do caminho entram na fila
        row = (
            queue()
            .order_by(
                JobScore.evaluated_at.asc().nulls_first(),
                JobScore.heuristic_score.desc(),
                Job.first_seen_at.desc(),
            )
            .first()
        )
        if row is None:
            break
        job, score = row
        if not job_is_relevant(job):
            score.evaluated_at = datetime.now(UTC)
            db.commit()
            continue
        db.commit()  # não segura transação aberta durante a espera
        if not _wait_turn(cfg.llm_throttle_seconds):
            break
        score = score_and_persist(db, job, call_llm=True)
        db.commit()
        done += 1
        failures = 0 if score.llm_score is not None else failures + 1
        if failures >= MAX_FAILURES:
            logger.warning("LLM falhou %d vezes seguidas: usando a nota heurística", failures)
            release_all()
            break
    return {"evaluated": done, "waiting": queue().count()}


def _immediate_sent_today(db: Session) -> int:
    midnight = datetime.now(ZoneInfo(get_config().display_timezone)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    from_digest = Notification.payload["digest"].astext
    return (
        db.query(Notification.job_id)
        .filter(
            Notification.status == "sent",
            Notification.sent_at >= midnight,
            or_(from_digest.is_(None), from_digest != "true"),
        )
        .distinct()
        .count()
    )


def send_immediate(db: Session) -> int:
    """Avisa as melhores vagas já avaliadas, respeitando o limite diário."""
    cfg = get_config()
    remaining = cfg.immediate_daily_limit - _immediate_sent_today(db)
    if remaining <= 0:
        return 0
    candidates = (
        _open_jobs(db)
        .filter(
            JobScore.final_score >= cfg.immediate_threshold,
            JobScore.evaluated_at.is_not(None),
        )
        .order_by(JobScore.final_score.desc(), Job.first_seen_at.desc())
        .all()
    )
    providers = notifications.get_enabled_providers()
    picked = sent = failures = 0
    for job, score in candidates:
        if picked >= remaining or failures >= MAX_FAILURES or stop_event.is_set():
            break
        if not job_is_relevant(job):
            continue
        try:
            created = notifications.notify_job(db, job, score_payload(score), providers)
        except Exception as e:
            db.rollback()
            logger.warning("Notificação falhou job %s: %s", job.id, type(e).__name__)
            created = []
        if any(n.status == "sent" for n in created):
            sent += 1
            picked += 1
            failures = 0
        elif providers:
            failures += 1
        else:
            picked += 1  # sem canal configurado, só registra no histórico
    return sent


def evaluate_and_notify(db: Session) -> dict[str, Any]:
    refresh_outdated_scores(db)
    result = evaluate_pending(db)
    return {**result, "notifications_sent": send_immediate(db)}
