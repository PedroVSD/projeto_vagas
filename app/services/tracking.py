"""Números das candidaturas: painel, lembretes de candidaturas paradas e resumo semanal."""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from app.core.runtime_config import get_config
from app.models.job import Job
from app.models.job_score import JobScore
from app.models.job_source import JobSource
from app.sources.registry import SOURCE_INFO

logger = logging.getLogger(__name__)

ACTIVE = ("applied", "interview")
TRACKED = ("saved", "applied", "interview", "closed", "dismissed")
FOLLOWUP_LIMIT = 10
WEEKS = 12

_BRAZIL = re.compile(
    r"\b(brasil|brazil|s[ãa]o paulo|rio de janeiro|belo horizonte|curitiba|porto alegre|"
    r"recife|florian[óo]polis|bras[íi]lia|campinas|salvador|fortaleza|goi[âa]nia|manaus|"
    r"bel[ée]m|vit[óo]ria|joinville|ribeir[ãa]o preto|uberl[âa]ndia)\b",
    re.IGNORECASE,
)
# só siglas de estado que não são também de estados dos EUA ou de países (MA, PA, ES, SE...)
_UF = re.compile(r"(,|-|/)\s*(AC|AP|AM|BA|CE|DF|GO|MG|PB|PI|RJ|RN|RR|RS|SP|TO)\b")


def region_of(location: str | None, source: str | None) -> str:
    """'brasil' ou 'exterior', pelo local da vaga e, sem ele, pela fonte."""
    if location and (_BRAZIL.search(location) or _UF.search(location)):
        return "brasil"
    if SOURCE_INFO.get(source or "", ("", ""))[1] == "Brasil":
        return "brasil"
    return "exterior"


def _source_label(name: str | None) -> tuple[str, str]:
    """(nome para exibir, grupo)."""
    if name in SOURCE_INFO:
        description, group = SOURCE_INFO[name]
        return description.split(",")[0], group
    custom = {item.id: item.name for item in get_config().custom_sources}
    if name in custom:
        return custom[name], "Adicionadas por você"
    return name or "Sem fonte", "Outras"


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _last_change():
    # GREATEST ignora nulos no Postgres
    return func.greatest(Job.reminded_at, Job.status_changed_at)


def _stale_query(db: Session, now: datetime | None = None):
    cutoff = _now(now) - timedelta(days=get_config().followup_days)
    return db.query(Job).filter(Job.status.in_(ACTIVE), _last_change() <= cutoff)


def stale_count(db: Session, now: datetime | None = None) -> int:
    return _stale_query(db, now).count()


def stats(db: Session, now: datetime | None = None) -> dict[str, Any]:
    """Tudo o que a tela de candidaturas mostra em números."""
    cfg = get_config()
    now = _now(now)
    tz = ZoneInfo(cfg.display_timezone)

    by_status = Counter(dict(db.query(Job.status, func.count()).group_by(Job.status).all()))

    # candidaturas por semana (começando na segunda, no fuso do painel)
    today = now.astimezone(tz).date()
    first_week = today - timedelta(days=today.weekday(), weeks=WEEKS - 1)
    start = datetime.combine(first_week, datetime.min.time(), tz)
    weekly = Counter()
    for (applied_at,) in db.query(Job.applied_at).filter(Job.applied_at >= start):
        day = applied_at.astimezone(tz).date()
        weekly[day - timedelta(days=day.weekday())] += 1
    weeks = [
        {"week": (week := first_week + timedelta(weeks=i)).isoformat(), "applied": weekly[week]}
        for i in range(WEEKS)
    ]

    # aproveitamento por fonte e por região
    rows = (
        db.query(
            JobSource.name,
            Job.location,
            Job.applied_at,
            Job.interview_at,
            JobScore.final_score,
        )
        .select_from(Job)
        .outerjoin(JobSource, Job.source_id == JobSource.id)
        .outerjoin(JobScore, JobScore.job_id == Job.id)
    )
    empty = {"collected": 0, "recommended": 0, "applied": 0, "interviews": 0}
    sources: dict[str | None, dict[str, int]] = defaultdict(lambda: dict(empty))
    regions: dict[str, dict[str, int]] = {"brasil": dict(empty), "exterior": dict(empty)}
    for source, location, applied_at, interview_at, score in rows.yield_per(1000):
        for bucket in (sources[source], regions[region_of(location, source)]):
            bucket["collected"] += 1
            bucket["recommended"] += score is not None and score >= cfg.score_threshold
            bucket["applied"] += applied_at is not None
            bucket["interviews"] += interview_at is not None

    source_rows = []
    for name, values in sources.items():
        label, group = _source_label(name)
        source_rows.append({"name": name, "label": label, "group": group, **values})
    source_rows.sort(key=lambda r: (-r["applied"], -r["recommended"], -r["collected"]))

    applied_total = db.query(Job).filter(Job.applied_at.isnot(None)).count()
    interviews_total = db.query(Job).filter(Job.interview_at.isnot(None)).count()
    return {
        "by_status": {s: by_status[s] for s in TRACKED},
        "applied_total": applied_total,
        "interviews_total": interviews_total,
        "stale": stale_count(db, now),
        "followup_days": cfg.followup_days,
        "weeks": weeks,
        "regions": regions,
        "sources": source_rows,
    }


def _broadcast(providers: list, payload: dict[str, Any]) -> dict[str, bool]:
    results: dict[str, bool] = {}
    for provider in providers:
        try:
            results[provider.name] = bool(provider.send(payload))
        except Exception as e:
            logger.warning("Envio falhou em %s: %s", provider.name, type(e).__name__)
            results[provider.name] = False
    return results


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _company(job: Job) -> str:
    return job.company.name if job.company else "Empresa"


def send_followups(db: Session, providers: list, now: datetime | None = None) -> dict[str, Any]:
    """Lembra as candidaturas sem mudança há `followup_days`. Repete no mesmo intervalo."""
    now = _now(now)
    days = get_config().followup_days
    jobs = (
        _stale_query(db, now)
        .options(selectinload(Job.company))
        .order_by(_last_change())
        .limit(FOLLOWUP_LIMIT)
        .all()
    )
    if not jobs:
        return {"jobs": 0, "sent": {}}

    lines = [f"Sem novidade há {days} dias ou mais. Se já teve resposta, marque abaixo."]
    buttons = []
    for i, job in enumerate(jobs, 1):
        if job.status == "interview":
            what = "Entrevista"
            row = [{"text": f"{i}. Encerrada", "callback_data": f"job:{job.id}:closed"}]
        else:
            what = "Candidatura enviada"
            row = [
                {"text": f"{i}. Entrevista", "callback_data": f"job:{job.id}:interview"},
                {"text": "Encerrada", "callback_data": f"job:{job.id}:closed"},
            ]
        idle = (now - job.status_changed_at).days if job.status_changed_at else days
        lines += ["", f"{i}. {job.title[:150]} — {_company(job)[:80]}"]
        lines += [f"{what}, sem novidade há {_plural(idle, 'dia', 'dias')}", job.url]
        buttons.append(row)

    subject = _plural(len(jobs), "candidatura parada", "candidaturas paradas")
    sent = _broadcast(
        providers, {"subject": subject.capitalize(), "body": "\n".join(lines), "buttons": buttons}
    )
    if any(sent.values()):
        for job in jobs:
            job.reminded_at = now
        db.commit()
    return {"jobs": len(jobs), "sent": sent}


def build_weekly(db: Session, now: datetime | None = None) -> dict[str, int]:
    cfg = get_config()
    now = _now(now)
    since = now - timedelta(days=7)

    def count(*conditions: Any) -> int:
        return db.query(Job).filter(*conditions).count()

    def abroad(query) -> int:
        rows = query.with_entities(Job.location, JobSource.name).outerjoin(
            JobSource, Job.source_id == JobSource.id
        )
        return sum(region_of(location, source) == "exterior" for location, source in rows)

    applied = db.query(Job).filter(Job.applied_at >= since)
    relevant = (
        db.query(Job)
        .join(JobScore, JobScore.job_id == Job.id)
        .filter(Job.first_seen_at >= since, JobScore.final_score >= cfg.score_threshold)
    )
    return {
        "applied": applied.count(),
        "applied_abroad": abroad(applied),
        "interviews": count(Job.interview_at >= since),
        "closed": count(Job.status == "closed", Job.status_changed_at >= since),
        "relevant": relevant.count(),
        "relevant_abroad": abroad(relevant),
        "active_applied": count(Job.status == "applied"),
        "active_interview": count(Job.status == "interview"),
        "saved": count(Job.status == "saved"),
        "stale": stale_count(db, now),
    }


def format_weekly(week: dict[str, int], followup_days: int) -> tuple[str, str]:
    def abroad(n: int) -> str:
        return f", {n} do exterior" if n else ""

    lines = [
        "Nos últimos 7 dias:",
        f"- {_plural(week['applied'], 'candidatura enviada', 'candidaturas enviadas')}"
        + abroad(week["applied_abroad"]),
        f"- {_plural(week['interviews'], 'entrevista marcada', 'entrevistas marcadas')}",
        f"- {_plural(week['closed'], 'candidatura encerrada', 'candidaturas encerradas')}",
        f"- {_plural(week['relevant'], 'vaga nova', 'vagas novas')} no seu perfil"
        + abroad(week["relevant_abroad"]),
        "",
        f"Em andamento: {_plural(week['active_applied'], 'candidatura', 'candidaturas')} e "
        f"{_plural(week['active_interview'], 'entrevista', 'entrevistas')}.",
    ]
    if week["saved"]:
        lines.append(
            f"{_plural(week['saved'], 'vaga salva espera', 'vagas salvas esperam')} candidatura."
        )
    if week["stale"]:
        lines.append(
            f"{_plural(week['stale'], 'candidatura está', 'candidaturas estão')} sem novidade "
            f"há {followup_days} dias ou mais."
        )
    return "Resumo da semana — Job Finder", "\n".join(lines)


def send_weekly(db: Session, providers: list, now: datetime | None = None) -> dict[str, Any]:
    week = build_weekly(db, now)
    subject, body = format_weekly(week, get_config().followup_days)
    return {**week, "sent": _broadcast(providers, {"subject": subject, "body": body})}
