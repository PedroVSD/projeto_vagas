"""Filtro de relevância determinístico, aplicado antes de persistir a vaga."""

from __future__ import annotations

import re

from app.core.runtime_config import get_config
from app.services.normalization import (
    contains_term,
    extract_seniority,
    required_experience_years,
)

_SENIOR_TITLE = re.compile(r"\b(s[eê]nior|staff|principal|lead|head|l[íi]der)\b")


def is_relevant(job: dict) -> tuple[bool, str | None]:
    """Retorna (True, None) se relevante ou (False, motivo) para descartar.

    As regras vêm da configuração (painel > .env > YAML > padrão).
    """
    cfg = get_config()
    if not cfg.filter_enabled:
        return True, None

    title = job.get("title") or ""
    description = job.get("description") or ""
    hay = f"{title} {description}"

    for term in cfg.blocked_keywords:
        if contains_term(hay, term):
            return False, f"termo bloqueado ({term})"

    # só o título: descrições técnicas citam "time de marketing" e afins
    if not job.get("technologies") and any(contains_term(title, k) for k in cfg.non_tech_keywords):
        return False, "não técnica"

    # Só título ou dado estruturado da fonte bloqueiam. Descrições citam outros níveis
    # ("mentorar estagiários"), então um nível vindo só dela não descarta a vaga.
    accepted = cfg.accepted_seniorities
    level = extract_seniority(title)
    if level is None and job.get("seniority") != extract_seniority("", description):
        level = job.get("seniority")
    if level:
        if level not in accepted:
            return False, f"senioridade fora do perfil ({level})"
    elif not {"senior", "staff"} & set(accepted) and _SENIOR_TITLE.search(title.lower()):
        return False, "senioridade fora do perfil"
    elif not job.get("seniority") and not cfg.accept_unknown_seniority:
        return False, "senioridade não informada"

    modality = job.get("modality")
    if modality:
        if modality.replace("remoto_brasil", "remoto") not in cfg.accepted_modalities:
            return False, f"modalidade fora do perfil ({modality})"
    elif not cfg.accept_unknown_modality:
        return False, "modalidade não informada"

    years = required_experience_years(hay)
    if years >= cfg.max_experience_years:
        return False, f"exige {years}+ anos"

    return True, None
