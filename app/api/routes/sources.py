"""API de fontes e ingestão."""

from __future__ import annotations

import itertools
import re
import unicodedata

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.config import CustomSourceItem, SourceFields
from app.core.locks import pipeline_lock
from app.core.runtime_config import get_config, save_overrides
from app.services.ingestion import ingest_all, ingest_source
from app.services.query_service import get_configured_queries
from app.sources.base import JobSource
from app.sources.custom import KIND_LABELS, CustomSource, SourceError, detect
from app.sources.registry import (
    SOURCE_INFO,
    active_sources,
    get_enabled_sources,
    get_source_by_name,
    known_sources,
)
from app.workers.runner import run_evaluation

router = APIRouter(prefix="/sources", tags=["sources"])


def _source_or_404(name: str) -> JobSource:
    source = get_source_by_name(name)
    if source is None:
        raise HTTPException(404, f"Fonte '{name}' não encontrada")
    return source


@router.get("", summary="Lista fontes disponíveis")
def list_sources():
    active = set(active_sources())
    builtin = [
        {
            "name": name,
            "label": description.split(",")[0],
            "description": description,
            "group": group,
            "enabled": name in active,
            "custom": False,
        }
        for name, (description, group) in SOURCE_INFO.items()
    ]
    custom = [
        {
            "name": item.id,
            "label": item.name,
            "description": f"{KIND_LABELS[item.kind]}, {item.url}",
            "group": "Adicionadas por você",
            "enabled": item.enabled,
            "custom": True,
        }
        for item in get_config().custom_sources
    ]
    return {"sources": custom + builtin}


class NewSource(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=8, max_length=2000)
    fields: SourceFields | None = None

    @field_validator("name", "url")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class SourceState(BaseModel):
    enabled: bool


def _resolve(new: NewSource) -> CustomSourceItem:
    """Reconhece o formato da URL e gera um identificador livre."""
    if not new.name:
        raise SourceError("Dê um nome à fonte")
    if not re.match(r"https?://[^/\s]+", new.url):
        raise SourceError("A URL deve começar com http:// ou https://")
    cfg = get_config()
    if any(item.url == new.url for item in cfg.custom_sources):
        raise SourceError("Esta URL já foi adicionada")
    kind, api_url = detect(new.url, cfg.source_timeout)
    ascii_name = unicodedata.normalize("NFD", new.name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:60] or "fonte"
    taken = set(known_sources())
    candidates = (f"custom-{slug}{f'-{n}' if n > 1 else ''}" for n in itertools.count(1))
    return CustomSourceItem(
        id=next(c for c in candidates if c not in taken),
        name=new.name,
        url=new.url,
        api_url=api_url,
        kind=kind,
        fields=new.fields if kind == "json" else None,
    )


def _save_custom(db: Session, items: list[CustomSourceItem]) -> None:
    save_overrides(db, {"custom_sources": [i.model_dump() for i in items]})


@router.post("/custom/test", summary="Testa uma fonte nova sem salvar")
def test_custom(new: NewSource):
    item = _resolve(new)
    source = CustomSource(item, timeout=get_config().source_timeout)
    return {"kind": KIND_LABELS[item.kind], **_preview(source)}


@router.post("/custom", status_code=201, summary="Adiciona uma fonte")
def add_custom(new: NewSource, db: Session = Depends(get_db)):
    item = _resolve(new)
    # só entra se conseguir ser lida
    found = len(CustomSource(item, timeout=get_config().source_timeout).fetch_jobs())
    _save_custom(db, [*get_config().custom_sources, item])
    return {"name": item.id, "kind": KIND_LABELS[item.kind], "collected": found}


@router.delete("/custom/{source_name}", status_code=204, summary="Remove uma fonte adicionada")
def remove_custom(source_name: str, db: Session = Depends(get_db)):
    """As vagas já coletadas continuam no banco."""
    items = get_config().custom_sources
    remaining = [i for i in items if i.id != source_name]
    if len(remaining) == len(items):
        raise HTTPException(404, f"Fonte '{source_name}' não encontrada")
    _save_custom(db, remaining)


@router.patch("/{source_name}", summary="Ativa ou pausa uma fonte na coleta automática")
def set_enabled(source_name: str, state: SourceState, db: Session = Depends(get_db)):
    cfg = get_config()
    if source_name in SOURCE_INFO:
        current = [n for n in cfg.enabled_sources if n != source_name]
        names = [*current, source_name] if state.enabled else current
        save_overrides(db, {"enabled_sources": names})
    elif source_name in known_sources():
        for item in cfg.custom_sources:
            if item.id == source_name:
                item = item.model_copy(update={"enabled": state.enabled})
                _save_custom(db, [item if i.id == item.id else i for i in cfg.custom_sources])
    else:
        raise HTTPException(404, f"Fonte '{source_name}' não encontrada")
    return {"name": source_name, "enabled": state.enabled}


@router.post("/ingest", summary="Ingere vagas das fontes ativas (ou das informadas)")
def ingest(
    background: BackgroundTasks,
    sources: list[str] | None = None,
    db: Session = Depends(get_db),
):
    unknown = set(sources or []) - set(known_sources())
    if unknown:
        raise HTTPException(404, f"Fontes não encontradas: {', '.join(sorted(unknown))}")
    with pipeline_lock():
        results = ingest_all(db, get_enabled_sources(sources or None))
    background.add_task(run_evaluation)
    return {"results": results}


@router.post("/ingest/{source_name}", summary="Ingere vagas de uma fonte específica")
def ingest_one(source_name: str, background: BackgroundTasks, db: Session = Depends(get_db)):
    source = _source_or_404(source_name)
    with pipeline_lock():
        metrics = ingest_source(db, source)
    background.add_task(run_evaluation)
    return metrics


@router.get("/preview/{source_name}", summary="Preview normalizado + scoring sem persistir")
def preview(source_name: str):
    return {"source": source_name, **_preview(_source_or_404(source_name))}


def _preview(src: JobSource) -> dict:
    from app.scoring.filters import is_relevant
    from app.scoring.heuristic import score_job

    raws = src.fetch_jobs()
    norms = [src.normalize_job(r) for r in raws[:5]]
    preview_list = []
    for n in norms:
        job = {
            "title": n.title,
            "description": n.description,
            "location": n.location,
            "modality": n.modality,
            "seniority": n.seniority,
            "technologies": n.technologies,
        }
        s = score_job(job)
        relevant, reason = is_relevant(job)
        preview_list.append(
            {
                "title": n.title,
                "company": n.company_name,
                "url": n.url,
                "location": n.location,
                "modality": n.modality,
                "seniority": n.seniority,
                "technologies": n.technologies,
                "fingerprint": n.fingerprint[:16] + "..." if n.fingerprint else None,
                "score": s["final_score"],
                "classification": s["classification"],
                "relevant": relevant,
                "discard_reason": reason,
                "breakdown": s["breakdown"],
            }
        )
    return {"collected": len(raws), "preview": preview_list}


@router.get("/queries", summary="Lista queries configuradas")
def list_queries():
    queries = get_configured_queries()
    return {"total": len(queries), "queries": queries}
