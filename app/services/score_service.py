"""Scoring: heurística + LLM opcional.

A coleta só calcula a heurística. O LLM é chamado pela fila em `evaluation.py`, uma vez por
vaga: o resultado fica salvo e é reaproveitado quando ela reaparece nas coletas seguintes.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.runtime_config import get_config
from app.models.job import Job
from app.models.job_score import JobScore
from app.scoring.heuristic import classify_score, score_job

logger = logging.getLogger(__name__)

# Aumente ao mudar as regras no código: as notas antigas são recalculadas ao iniciar.
RULES_VERSION = 1


def _call_llm(job: Job) -> dict | None:
    """Classifica com o LLM; None se desligado ou com falha."""
    if not get_config().llm_enabled:
        return None
    try:
        from app.scoring.llm import get_llm_provider

        provider = get_llm_provider()
        if not provider.is_enabled():
            return None
        result = provider.classify(
            {
                "title": job.title,
                "company": job.company.name if job.company else "",
                "location": job.location,
                "modality": job.modality,
                "seniority": job.seniority,
                "description": job.description,
                "technologies": job.technologies,
                "url": job.url,
            }
        )
        return result.model_dump() if result else None
    except Exception as e:
        logger.warning("LLM classify falhou job %s: %s", job.id, e)
        return None


def _blend(heuristic: int, llm: dict) -> int:
    cfg = get_config()
    if (
        llm.get("recommendation") == "ignore"
        and cfg.llm_ignore_keeps_heuristic
        and heuristic >= cfg.band_very_relevant
    ):
        return heuristic
    weight = cfg.llm_weight / 100
    final = round(heuristic * (1 - weight) + llm["overall_match"] * weight)
    return max(0, min(100, final))


def score_and_persist(db: Session, job: Job, *, call_llm: bool = False) -> JobScore:
    """Calcula e grava o score, reaproveitando a análise do LLM já salva.

    call_llm: pede uma análise nova, se a vaga atingir o score mínimo.
    """
    result = score_job(
        {
            "title": job.title,
            "description": job.description,
            "location": job.location,
            "modality": job.modality,
            "seniority": job.seniority,
            "technologies": job.technologies,
        }
    )
    heuristic = result["heuristic_score"]

    score = db.query(JobScore).filter(JobScore.job_id == job.id).first()
    saved = (score.tech_breakdown or {}).get("llm") if score else None
    llm = saved
    if call_llm and heuristic >= get_config().score_threshold:
        # se a nova chamada falhar, o resultado anterior continua valendo
        llm = _call_llm(job) or saved

    if score is None:
        score = JobScore(job_id=job.id)
        db.add(score)

    final = _blend(heuristic, llm) if llm else heuristic
    if not result["technical_match"]:
        final = min(final, heuristic)  # o LLM não resgata vaga fora da área
    if call_llm:
        score.evaluated_at = datetime.now(UTC)
    score.rules_version = RULES_VERSION
    score.heuristic_score = heuristic
    score.llm_score = llm["overall_match"] if llm else None
    score.final_score = final
    score.classification = classify_score(final)
    score.seniority_breakdown = result["seniority_breakdown"]
    score.area_breakdown = result["area_breakdown"]
    score.modality_breakdown = result["modality_breakdown"]
    score.penalties = result["penalties"]
    score.tech_breakdown = {**result["tech_breakdown"], **({"llm": llm} if llm else {})}
    db.flush()
    return score


def score_payload(score: JobScore) -> dict:
    """Formato usado pelas notificações."""
    return {
        "final_score": score.final_score,
        "classification": score.classification,
        "area_breakdown": score.area_breakdown,
        "penalties": score.penalties,
        "tech_breakdown": score.tech_breakdown,
        "llm": (score.tech_breakdown or {}).get("llm"),
        "heuristic_score": score.heuristic_score,
        "llm_score": score.llm_score,
    }


def score_all(db: Session, *, only_unscored: bool = True) -> int:
    """Pontua vagas do banco sem chamar o LLM (pode ser muita vaga de uma vez)."""
    query = db.query(Job)
    if only_unscored:
        query = query.outerjoin(JobScore, Job.id == JobScore.job_id).filter(JobScore.id.is_(None))
    jobs = query.all()
    for job in jobs:
        score_and_persist(db, job)
    db.commit()
    return len(jobs)


def refresh_outdated_scores(db: Session) -> int:
    """Recalcula, sem chamar o LLM, as notas feitas com regras antigas."""
    jobs = db.query(Job).join(JobScore).filter(JobScore.rules_version < RULES_VERSION).all()
    for job in jobs:
        score_and_persist(db, job)
    db.commit()
    if jobs:
        logger.info("Notas recalculadas com as regras atuais: %d", len(jobs))
    return len(jobs)
