"""Ingestão: coleta -> normalização -> filtro -> deduplicação -> score heurístico.

LLM e avisos vêm depois, em `evaluation.py`, quando já se sabe quais são as melhores.
Cada vaga tem a própria transação: um registro problemático não afeta os demais.
"""

from __future__ import annotations

import logging
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.runtime_config import get_config
from app.models.company import Company
from app.models.job import Job
from app.models.job_source import JobSource as JobSourceModel
from app.scoring.filters import is_relevant
from app.services.deduplication import build_fingerprint
from app.services.score_service import score_and_persist
from app.sources.base import JobSource, NormalizedJob, RawJob

logger = logging.getLogger(__name__)

# janela para considerar que duas fontes publicaram a mesma vaga
CROSS_SOURCE_WINDOW = timedelta(days=45)


def _clean(value: str | None, limit: int | None = None) -> str | None:
    """Remove NUL (rejeitado pelo Postgres) e respeita o tamanho da coluna."""
    if value is None:
        return None
    value = value.replace("\x00", "")
    return value[:limit] if limit else value


def _get_or_create_company(db: Session, name: str) -> Company:
    c = db.query(Company).filter(Company.name == name).first()
    if c is None:
        c = Company(name=name)
        db.add(c)
        db.flush()
    return c


def _get_or_create_source_model(db: Session, source: JobSource) -> JobSourceModel:
    m = db.query(JobSourceModel).filter(JobSourceModel.name == source.name).first()
    if m is None:
        m = JobSourceModel(name=source.name, enabled=True, config={})
        db.add(m)
        db.flush()
    return m


def _is_remote(modality: str | None) -> bool:
    return bool(modality) and modality.startswith("remoto")


def _find_existing(db: Session, norm: NormalizedJob, source_id: int) -> Job | None:
    """Procura por fingerprint, URL e, por fim, a mesma vaga publicada em outra fonte."""
    existing = db.query(Job).filter(Job.fingerprint == norm.fingerprint).first()
    if existing is None:
        existing = db.query(Job).filter(Job.url == norm.url).first()
    if existing is not None:
        return existing

    candidates = (
        db.query(Job)
        .join(Company, Job.company_id == Company.id)
        .filter(
            func.lower(Company.name) == norm.company_name.lower(),
            func.lower(Job.title) == norm.title.lower(),
            Job.source_id != source_id,
            Job.last_seen_at >= datetime.now(UTC) - CROSS_SOURCE_WINDOW,
        )
        .all()
    )
    for job in candidates:
        same_place = (job.location or "").lower() == (norm.location or "").lower()
        if same_place or (_is_remote(job.modality) and _is_remote(norm.modality)):
            return job
    return None


def _reason_group(reason: str | None) -> str:
    """Agrupa variações do mesmo motivo: "exige 8+ anos" e "exige 10+ anos" contam juntas."""
    reason = reason or "outro"
    return "experiência exigida" if reason.startswith("exige ") else reason


def _process(db: Session, norm: NormalizedJob, source_id: int) -> tuple[str, str | None]:
    """Grava uma vaga. Retorna ('new' | 'duplicates' | 'discarded', motivo do descarte)."""
    norm.title = _clean(norm.title, 500) or "Sem título"
    norm.company_name = _clean(norm.company_name, 255) or "Desconhecida"
    norm.location = _clean(norm.location, 255)
    norm.description = _clean(norm.description)
    norm.fingerprint = norm.fingerprint or build_fingerprint(
        norm.company_name, norm.title, norm.location, norm.url, norm.description
    )

    relevant, reason = is_relevant(
        {
            "title": norm.title,
            "description": norm.description,
            "modality": norm.modality,
            "seniority": norm.seniority,
            "technologies": norm.technologies,
        }
    )
    if not relevant:
        logger.debug("Vaga descartada (%s): %s", reason, norm.title)
        return "discarded", _reason_group(reason)

    job = _find_existing(db, norm, source_id)
    outcome = "duplicates" if job else "new"
    if job is None:
        job = Job(
            fingerprint=norm.fingerprint,
            title=norm.title,
            company_id=_get_or_create_company(db, norm.company_name).id,
            source_id=source_id,
            url=norm.url,
            description=norm.description,
            location=norm.location,
            modality=norm.modality,
            seniority=norm.seniority,
            technologies=norm.technologies,
            raw_payload=norm.raw_payload,
        )
        db.add(job)
        db.flush()
    else:
        job.last_seen_at = datetime.now(UTC)
        # o conteúdo só é atualizado pela fonte de origem, para não alternar entre versões
        if job.source_id == source_id:
            job.description = norm.description or job.description
            job.technologies = norm.technologies or job.technologies
            job.modality = norm.modality or job.modality
            job.seniority = norm.seniority or job.seniority
        db.flush()

    score_and_persist(db, job)
    db.commit()
    return outcome, None


def ingest_source(db: Session, source: JobSource, raws: list[RawJob] | None = None) -> dict:
    """Ingere uma fonte e retorna as métricas. `raws`: vagas já lidas, para não buscar de novo."""
    source_id = _get_or_create_source_model(db, source).id
    db.commit()

    if raws is None:
        raws = source.fetch_jobs()
    reasons: Counter[str] = Counter()
    counts = {"new": 0, "duplicates": 0, "discarded": 0, "errors": 0}
    for raw in raws:
        try:
            outcome, reason = _process(db, source.normalize_job(raw), source_id)
            counts[outcome] += 1
            if reason:
                reasons[reason] += 1
        except Exception as e:
            db.rollback()
            logger.exception("Erro ao ingerir job %s: %s", raw.url if raw else "?", e)
            counts["errors"] += 1

    db.query(JobSourceModel).filter(JobSourceModel.id == source_id).update(
        {"last_run_at": datetime.now(UTC)}
    )
    db.commit()

    metrics = {
        "source": source.name,
        "collected": len(raws),
        **counts,
        "discard_reasons": dict(reasons.most_common()),
    }
    logger.info("Ingest %s: %s", source.name, metrics)
    return metrics


def ingest_all(db: Session, sources: list[JobSource]) -> list[dict]:
    """Lê as fontes em paralelo; a gravação é sequencial, na ordem das fontes."""
    results: list[dict] = []
    if not sources:
        return results
    with ThreadPoolExecutor(max_workers=get_config().source_workers) as pool:
        fetches = [(s, pool.submit(s.fetch_jobs)) for s in sources]
        for s, fetch in fetches:
            results.append(_ingest_fetched(db, s, fetch))
    return results


def _ingest_fetched(db: Session, s: JobSource, fetch: Future[list[RawJob]]) -> dict:
    try:
        return ingest_source(db, s, fetch.result())
    except Exception as e:
        db.rollback()
        logger.exception("Fonte %s falhou completamente: %s", s.name, e)
        return {
            "source": s.name,
            "collected": 0,
            "new": 0,
            "duplicates": 0,
            "discarded": 0,
            "errors": 1,
            "error": str(e),
        }
