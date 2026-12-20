"""Formatação de mensagens por vaga (spec §9)."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.core.runtime_config import get_config

MODALITY = {
    "remoto": "Remoto",
    "remoto_brasil": "Remoto (Brasil/LatAm)",
    "hibrido": "Híbrido",
    "presencial": "Presencial",
}
SENIORITY = {
    "intern": "Estágio",
    "trainee": "Trainee",
    "entry_level": "Entry-level",
    "junior": "Júnior",
    "pleno": "Pleno",
    "senior": "Sênior",
    "staff": "Staff",
}
CLASSIFICATION = {
    "excelente": "excelente",
    "muito_relevante": "muito relevante",
    "relevante": "relevante",
    "talvez_relevante": "talvez relevante",
    "ignorar": "pouco relevante",
}
PENALTY = {
    "presencial": "vaga presencial",
    "nao_tecnica": "título com termo não técnico",
    "sem_perfil_tecnico": "sem área ou tecnologias do seu perfil",
}


def _shorten(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def _penalty_label(key: str) -> str:
    if key.startswith("experiencia_"):
        return f"pede {key.split('_')[1]}+ anos de experiência"
    return PENALTY.get(key, key.replace("_", " "))


def format_job_message(job: dict, score: dict | None = None) -> tuple[str, str]:
    """Retorna (assunto, corpo) curtos, em texto puro, para email e Telegram."""
    # mensagem pronta (ex.: digest)
    if job.get("body"):
        return job.get("subject") or "Job Finder", job["body"]

    score = score or {}
    llm = score.get("llm") or (score.get("tech_breakdown") or {}).get("llm") or {}
    title = job.get("title") or "Vaga"
    company = job.get("company") or job.get("company_name") or "Empresa"
    final = score.get("final_score")
    subject = f"{title} — {company}" + (f" [{final}/100]" if final is not None else "")

    modality, seniority = job.get("modality"), job.get("seniority")
    facts = [
        CLASSIFICATION.get(score.get("classification") or "", "").capitalize(),
        MODALITY.get(modality or "", modality),
        SENIORITY.get(seniority or "", seniority),
        job.get("location"),
    ]
    lines = [" · ".join(f for f in facts if f)]

    techs = [str(t) for t in (llm.get("matching_skills") or job.get("technologies") or [])]
    if llm.get("reason"):
        lines += ["", f"Por que combina: {_shorten(llm['reason'], 400)}"]
    if techs:
        lines += ["", f"Tecnologias: {', '.join(techs[:6])}"]
    missing = [str(m) for m in (llm.get("missing_requirements") or [])[:4]]
    missing += [_penalty_label(k) for k in score.get("penalties") or {}]
    if missing:
        lines.append(f"O que falta: {_shorten(', '.join(missing), 300)}")

    found = format_br_date(job.get("first_seen_at") or job.get("created_at"))
    lines += ["", f"Candidatura: {job.get('url') or ''}", f"Encontrada em {found}"]
    return subject, "\n".join(lines).strip()


def format_br_date(value) -> str:
    """Converte data p/ padrão brasileiro usando config YAML/env. Já formatada passa direto."""
    if not value:
        return "hoje"
    # se já está no formato BR (contém "/" e "às"), retorna direto - evita re-parse
    if isinstance(value, str) and "/" in value and "às" in value:
        return value
    dt = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return value
    if dt is None:
        return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    cfg = get_config()
    return dt.astimezone(ZoneInfo(cfg.display_timezone)).strftime(cfg.display_date_format)
