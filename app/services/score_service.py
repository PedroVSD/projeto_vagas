"""Scoring: heurística + LLM opcional.

O LLM só é chamado para vagas candidatas e uma vez por vaga: o resultado fica salvo e é
reaproveitado quando a vaga reaparece nas coletas seguintes.
"""

from __future__ import annotations

import logging
import time

from sqlalchemy.orm import Session

from app.core.runtime_config import get_config
from app.models.job import Job
from app.models.job_score import JobScore
from app.scoring.heuristic import classify_score, score_job

logger = logging.getLogger(__name__)

_last_llm_call: float = 0.0


def _call_llm(job: Job, respect_throttle: bool) -> dict | None:
    """Classifica com o LLM; None se desligado, em throttling ou com falha."""
    global _last_llm_call
    cfg = get_config()
    if not cfg.llm_enabled:
        return None
    if respect_throttle and time.time() - _last_llm_call < cfg.llm_throttle_seconds:
        logger.info("LLM em throttling: job %s fica para uma próxima coleta", job.id)
        return None
    try:
        from app.scoring.llm import get_llm_provider

        provider = get_llm_provider()
        if not provider.is_enabled():
            return None
        _last_llm_call = time.time()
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


def score_and_persist(
    db: Session, job: Job, *, force_llm: bool = False, allow_llm: bool = True
) -> JobScore:
    """Calcula e grava o score.

    force_llm: ignora resultado salvo e throttling (ação manual).
    allow_llm: False evita novas chamadas, mas mantém o resultado já salvo.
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
    if allow_llm and heuristic >= get_config().score_threshold and (force_llm or not saved):
        # se a nova chamada falhar, o resultado anterior continua valendo
        llm = _call_llm(job, respect_throttle=not force_llm) or saved

    if score is None:
        score = JobScore(job_id=job.id)
        db.add(score)

    final = _blend(heuristic, llm) if llm else heuristic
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
        score_and_persist(db, job, allow_llm=False)
    db.commit()
    return len(jobs)
