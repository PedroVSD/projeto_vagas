"""Serviço de notificação: envio imediato e digest diário, com histórico no banco."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.runtime_config import get_config
from app.models.job import Job
from app.models.job_score import JobScore
from app.models.notification import Notification
from app.notifications.email import EmailProvider
from app.notifications.formatting import format_br_date
from app.notifications.telegram import TelegramProvider

logger = logging.getLogger(__name__)


def get_enabled_providers() -> list:
    return [p for p in (TelegramProvider(), EmailProvider()) if p.is_enabled()]


def should_notify(
    score: dict | None,
    threshold: int | None = None,
    immediate_threshold: int | None = None,
) -> tuple[bool, str]:
    """Decide o canal: 'immediate' vai na hora, 'digest' espera o resumo diário."""
    if not score:
        return False, "sem score"
    cfg = get_config()
    thr = threshold if threshold is not None else cfg.score_threshold
    imm = immediate_threshold if immediate_threshold is not None else cfg.immediate_threshold
    final = score.get("final_score", 0)
    if final >= imm:
        return True, "immediate"
    if final >= thr:
        return True, "digest"
    return False, "abaixo threshold"


def _channel(provider: Any) -> str | None:
    value = getattr(provider, "chat_id", None) or getattr(provider, "smtp_to", None)
    return str(value)[:100] if value else None


def _notification_for(db: Session, job_id: int, provider: str) -> Notification | None:
    """Registro existente da vaga no provider; o enviado tem precedência."""
    query = db.query(Notification).filter(
        Notification.job_id == job_id, Notification.provider == provider
    )
    return query.filter(Notification.status == "sent").first() or query.first()


def notify_job(
    db: Session, job: Job, score: dict, providers: list | None = None
) -> list[Notification]:
    """Envia na hora vagas acima do limiar imediato. As demais ficam para o digest."""
    ok, mode = should_notify(score)
    if not ok or mode != "immediate":
        logger.debug("Job %s sem envio imediato: %s", job.id, mode)
        return []

    if providers is None:
        providers = get_enabled_providers()

    first_seen = job.first_seen_at
    company = job.company.name if job.company else "Empresa"
    payload = {
        "job_id": job.id,
        "title": job.title,
        "company": company,
        "company_name": company,
        "url": job.url,
        "location": job.location,
        "modality": job.modality,
        "seniority": job.seniority,
        "technologies": job.technologies,
        "first_seen_at": format_br_date(first_seen),
        "first_seen_at_iso": (
            first_seen.isoformat() if isinstance(first_seen, datetime) else first_seen
        ),
        "description": job.description,
        "score": score,
    }

    created: list[Notification] = []
    # sem provider configurado, um único registro pendente marca a vaga no histórico
    for provider in providers or [None]:
        name = provider.name if provider else "none"
        notif = _notification_for(db, job.id, name)
        if notif is not None and (notif.status == "sent" or provider is None):
            continue
        if notif is None:
            notif = Notification(job_id=job.id, provider=name, status="pending")
            db.add(notif)
        notif.channel = _channel(provider)
        notif.payload = payload
        # grava antes de enviar: o envio pode esperar o throttling
        db.commit()

        if provider is not None:
            sent = provider.send(payload)
            notif.status = "sent" if sent else "failed"
            notif.sent_at = datetime.now(UTC) if sent else None
            db.commit()
        created.append(notif)
    return created


def build_digest(db: Session, limit: int | None = None) -> dict[str, Any]:
    """Estatísticas gerais + melhores vagas novas que ainda não foram enviadas."""
    from app.scoring.filters import is_relevant

    cfg = get_config()
    limit = limit or cfg.digest_limit
    final = JobScore.final_score

    already_sent = db.query(Notification.job_id).filter(Notification.status == "sent")
    candidates = (
        db.query(Job, JobScore)
        .join(JobScore, Job.id == JobScore.job_id)
        .filter(final >= cfg.score_threshold, Job.status == "new", Job.id.not_in(already_sent))
        # as que ainda esperam a análise ficam por último
        .order_by(JobScore.evaluated_at.is_(None), final.desc(), Job.first_seen_at.desc())
    )
    top: list[dict[str, Any]] = []
    for job, score in candidates.yield_per(100):
        # vagas antigas podem não atender ao perfil atual
        if not is_relevant(
            {
                "title": job.title,
                "description": job.description,
                "modality": job.modality,
                "seniority": job.seniority,
                "technologies": job.technologies,
            }
        )[0]:
            continue
        top.append(
            {
                "job_id": job.id,
                "title": job.title,
                "company": job.company.name if job.company else "",
                "score": score.final_score,
                "classification": score.classification,
                "url": job.url,
            }
        )
        if len(top) >= limit:
            break

    def count(*conditions: Any) -> int:
        return db.query(JobScore).filter(*conditions).count()

    return {
        "total": db.query(Job).count(),
        "highly_relevant": count(final >= cfg.band_very_relevant),
        "relevant": count(final >= cfg.band_relevant, final < cfg.band_very_relevant),
        "discarded": count(final < cfg.band_maybe),
        "top": top,
    }


def format_digest(digest: dict[str, Any]) -> tuple[str, str]:
    """Retorna (assunto, corpo) em texto puro."""
    lines = [
        f"{digest['total']} vagas no banco: {digest['highly_relevant']} muito relevantes, "
        f"{digest['relevant']} relevantes",
        "",
    ]
    if digest["top"]:
        lines.append("Melhores vagas ainda não enviadas:")
        for i, j in enumerate(digest["top"], 1):
            lines += ["", f"{i}. {j['title'][:150]} — {j['company'][:80]} [{j['score']}/100]"]
            lines.append(j["url"])
    else:
        lines.append("Nenhuma vaga nova dentro do perfil desde o último resumo.")
    return "Resumo diário — Job Finder", "\n".join(lines)


def send_digest(db: Session, digest: dict[str, Any], providers: list) -> dict[str, bool]:
    """Envia o digest e registra as vagas incluídas, para não repeti-las."""
    subject, body = format_digest(digest)
    job_ids = [item["job_id"] for item in digest["top"]]
    results: dict[str, bool] = {}
    for provider in providers:
        try:
            sent = bool(provider.send({"subject": subject, "body": body, "job_ids": job_ids}))
        except Exception as e:
            logger.warning("Digest falhou em %s: %s", provider.name, type(e).__name__)
            sent = False
        results[provider.name] = sent
        if not sent:
            continue
        for item in digest["top"]:
            notif = _notification_for(db, item["job_id"], provider.name)
            if notif is None:
                notif = Notification(job_id=item["job_id"], provider=provider.name)
                db.add(notif)
            notif.channel = _channel(provider)
            notif.payload = {"digest": True, **item}
            notif.status = "sent"
            notif.sent_at = datetime.now(UTC)
        db.commit()
    return results
