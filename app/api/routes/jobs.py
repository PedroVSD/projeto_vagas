from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Query as OrmQuery
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_db
from app.core.runtime_config import get_config
from app.models.job import Job
from app.models.job_score import JobScore
from app.schemas.job import JobListResponse, JobResponse, JobStatus, JobUpdate
from app.services import tracking
from app.services.applications import set_status

router = APIRouter(prefix="/jobs", tags=["jobs"])

MATCH_LEVELS = {
    "high": ["excelente", "muito_relevante"],
    "medium": ["relevante"],
    "low": ["talvez_relevante", "ignorar"],
}


def _with_details(query: OrmQuery) -> OrmQuery:
    return query.options(
        selectinload(Job.company), selectinload(Job.source), selectinload(Job.score)
    )


@router.get("", response_model=JobListResponse, summary="Lista vagas")
def list_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    seniority: str | None = None,
    modality: str | None = None,
    match: Literal["high", "medium", "low"] | None = None,
    status: JobStatus | None = None,
    db: Session = Depends(get_db),
):
    query = db.query(Job)
    if seniority:
        query = query.filter(Job.seniority == seniority)
    if modality:
        query = query.filter(Job.modality == modality)
    if status:
        query = query.filter(Job.status == status)
    if match:
        levels = MATCH_LEVELS[match]
        query = query.join(JobScore, Job.id == JobScore.job_id).filter(
            JobScore.classification.in_(levels)
        )

    total = query.count()
    items = (
        _with_details(query)
        .order_by(Job.first_seen_at.desc(), Job.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return JobListResponse(items=items, total=total)


@router.get("/recommended", response_model=JobListResponse, summary="Vagas recomendadas")
def recommended_jobs(
    threshold: int | None = Query(default=None, ge=0, le=100),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Vagas ainda sem decisão. Sem threshold, usa o score mínimo da configuração."""
    if threshold is None:
        threshold = get_config().score_threshold

    query = (
        db.query(Job)
        .join(JobScore, Job.id == JobScore.job_id)
        .filter(JobScore.final_score >= threshold, Job.status == "new")
    )
    total = query.count()
    items = _with_details(query).order_by(JobScore.final_score.desc()).limit(limit).all()

    # Fallback: se não houver scores ainda, retorna lista vazia com mensagem implícita
    return JobListResponse(items=items, total=total)


@router.get("/applications", response_model=JobListResponse, summary="Vagas em acompanhamento")
def applications(db: Session = Depends(get_db)):
    """Todas as que já receberam uma decisão, da mudança mais recente para a mais antiga."""
    query = db.query(Job).filter(Job.status != "new")
    items = _with_details(query).order_by(Job.status_changed_at.desc()).limit(500).all()
    return JobListResponse(items=items, total=query.count())


@router.get("/stats", summary="Números das candidaturas")
def application_stats(db: Session = Depends(get_db)):
    """Andamento, candidaturas por semana e aproveitamento por fonte e região."""
    return tracking.stats(db)


@router.get("/{job_id}", response_model=JobResponse, summary="Detalhe da vaga")
def get_job(job_id: int, db: Session = Depends(get_db)):
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.patch("/{job_id}", response_model=JobResponse, summary="Atualiza status e anotações")
def update_job(job_id: int, changes: JobUpdate, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Vaga não encontrada")
    if changes.status is not None:
        set_status(job, changes.status)
    if "notes" in changes.model_fields_set:
        job.notes = (changes.notes or "").replace("\x00", "").strip() or None
    db.commit()
    return job


@router.get("/search/text", response_model=JobListResponse, summary="Busca no título")
def search_jobs(q: str = Query(..., min_length=2), db: Session = Depends(get_db)):
    query = db.query(Job).filter(Job.title.icontains(q, autoescape=True))
    items = _with_details(query).order_by(Job.first_seen_at.desc()).limit(100).all()
    return JobListResponse(items=items, total=query.count())
