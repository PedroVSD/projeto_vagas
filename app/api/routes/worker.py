"""Fase 5 - API worker/scheduler."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Request

from app.core.runtime_config import get_config
from app.workers.runner import (
    run_digest,
    run_evaluation,
    run_followup,
    run_pipeline,
    run_weekly,
)

router = APIRouter(prefix="/worker", tags=["worker"])


@router.get("/status", summary="Status do scheduler")
def status(request: Request):
    s = get_config()
    manager = getattr(request.app.state, "scheduler", None)
    return {
        "scheduler_enabled": s.scheduler_enabled,
        "interval_minutes": s.scheduler_interval_minutes,
        "digest_enabled": s.digest_enabled,
        "digest_time": s.digest_time,
        "followup_enabled": s.followup_enabled,
        "followup_days": s.followup_days,
        "weekly_summary_enabled": s.weekly_summary_enabled,
        "weekly_summary_day": s.weekly_summary_day,
        "collect_on_start": s.scheduler_collect_on_start,
        "timezone": s.display_timezone,
        # estado real deste processo; se não for o líder, outro worker está agendando
        "process": manager.describe() if manager else None,
    }


@router.post("/run", summary="Executa pipeline manualmente (coleta+scoring+notificação)")
def run(background: BackgroundTasks):
    """Responde ao fim da coleta; análise do LLM e avisos continuam em segundo plano."""
    metrics = run_pipeline()
    background.add_task(run_evaluation, metrics)
    return metrics


@router.post("/digest", summary="Executa digest manualmente")
def digest():
    data = run_digest()
    return data


@router.post("/followup", summary="Envia agora o lembrete de candidaturas paradas")
def followup():
    return run_followup()


@router.post("/weekly", summary="Envia agora o resumo semanal das candidaturas")
def weekly():
    return run_weekly()
