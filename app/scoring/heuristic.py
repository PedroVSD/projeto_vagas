"""Fase 3 - Scoring heurístico 0-100 (spec §6).

Regras com cap por categoria para evitar keyword stuffing.
"""

from __future__ import annotations

import re

from app.core.runtime_config import get_config
from app.services.normalization import contains_term, required_experience_years

# Área (§6) - detecção por keywords no título+descrição
_ENG = r"\b(?:engenh(?:eir[oa]|aria)|ingenier[oa]|ingenier[íi]a) (?:de |en )?"

AREA_KEYWORDS: dict[str, list[str]] = {
    "mlops": [r"\bmlops\b", r"\bmachine learning operations\b"],
    "ml_engineering": [
        r"\bmachine learning engineer\b",
        r"\bml engineer\b",
        r"\bmlops engineer\b",
        _ENG + r"(?:machine learning|aprendizado de m[áa]quina|ml)\b",
    ],
    "data_engineering": [r"\bdata engineer", _ENG + r"da[dt]os\b"],
    "software_engineering": [
        r"\bsoftware engineer",
        r"\b(?:software|python|java|web|full.?stack|front.?end|back.?end) developer\b",
        _ENG + r"software\b",
        r"\bdesenvolvedor(?:a|\(a\)|/a)?(?!\w)(?! de neg[óo]cios)",
        r"\bdesarrollador(?:a|\(a\)|/a)?(?!\w)(?! de negocios)",
        r"\bprogramador(?:a|\(a\)|/a)?(?!\w)",
    ],
    "data_science": [
        r"\bdata scientist\b",
        r"\bdata science\b",
        r"\bcientista de dados\b",
        r"\bci[êe]ncia de dados\b",
        r"\bcient[íi]fic[oa] de datos\b",
        r"\bciencia de datos\b",
    ],
    "ai_engineering": [
        r"\bai engineer\b",
        r"\bintelligence engineer\b",
        _ENG + r"(?:ia|intelig[êe]ncia artificial|inteligencia artificial)\b",
    ],
    "golang": [
        r"\bgolang\b",
        r"\bgo developer\b",
        r"\bgo engineer\b",
        r"\bdesenvolvedor go\b",
        r"\bdesarrollador go\b",
        r"\bbackend go\b",
    ],
    "backend": [r"\bback.?end\b"],
    "devops_platform": [r"\bdevops\b", r"\bplatform engineer\b", r"\bplatform engineering\b"],
    "analytics_engineering": [r"\banalytics engineer\b"],
    "data_analyst": [r"\bdata analyst\b", r"\banalista de da[dt]os\b"],
}


def _match_any(text: str, patterns: list[str]) -> bool:
    low = text.lower()
    return any(re.search(p, low) for p in patterns)


def score_seniority(seniority: str | None) -> tuple[int, dict]:
    if not seniority:
        return 0, {"seniority": None, "points": 0, "reason": "não informado, confiança reduzida"}
    pts = get_config().seniority_scores.get(seniority, 0)
    return pts, {"seniority": seniority, "points": pts}


def _area_matches(text: str, area: str) -> bool:
    patterns = AREA_KEYWORDS.get(area)
    # área criada pelo painel: busca literal pelo nome
    return _match_any(text, patterns) if patterns else contains_term(text, area.replace("_", " "))


def has_technical_match(title: str, technologies: list[str] | None) -> bool:
    """Área de interesse no título ou tecnologias suficientes da lista pontuada."""
    cfg = get_config()
    if any(pts > 0 and _area_matches(title, area) for area, pts in cfg.area_scores.items()):
        return True
    known = {t for t in technologies or [] if cfg.tech_scores.get(t, 0) > 0}
    return len(known) >= cfg.min_technologies


def score_area(title: str, description: str | None) -> tuple[int, dict]:
    hay = f"{title} {description or ''}"
    best_area = None
    best_pts = 0
    for area, pts in get_config().area_scores.items():
        if _area_matches(hay, area):
            if pts > best_pts:
                best_pts = pts
                best_area = area
    # se múltiplas áreas, pega maior; poderia somar com cap, mas spec sugere área única prioritária
    return best_pts, {"area": best_area, "points": best_pts}


def score_modality(modality: str | None) -> tuple[int, dict]:
    if not modality:
        return 0, {"modality": None, "points": 0}
    pts = get_config().modality_scores.get(modality, 0)
    return pts, {"modality": modality, "points": pts}


def score_technologies(technologies: list[str] | None) -> tuple[int, dict]:
    cfg = get_config()
    cap = cfg.tech_cap
    if not technologies:
        return 0, {"technologies": [], "points": 0, "cap": cap}
    pts = 0
    breakdown: dict[str, int] = {}
    for t in technologies:
        v = cfg.tech_scores.get(t, cfg.tech_default_points)
        breakdown[t] = v
        pts += v
    capped = min(pts, cap)
    return capped, {"technologies": breakdown, "raw": pts, "points": capped, "cap": cap}


def score_penalties(
    title: str,
    description: str | None,
    location: str | None,
    modality: str | None,
) -> tuple[int, dict]:
    cfg = get_config()
    hay = f"{title} {description or ''}".lower()
    penalties: dict[str, int] = {}

    if required_experience_years(hay) >= cfg.experience_penalty_years:
        penalties[f"experiencia_{cfg.experience_penalty_years}_anos"] = -cfg.experience_penalty
    if modality == "presencial":
        penalties["presencial"] = -cfg.onsite_penalty
    if any(contains_term(title, k) for k in cfg.non_tech_keywords):
        penalties["nao_tecnica"] = -cfg.non_tech_penalty

    penalties = {k: v for k, v in penalties.items() if v}
    total = sum(penalties.values())
    return total, penalties


def classify_score(final: int) -> str:
    cfg = get_config()
    if final >= cfg.band_excellent:
        return "excelente"
    if final >= cfg.band_very_relevant:
        return "muito_relevante"
    if final >= cfg.band_relevant:
        return "relevante"
    if final >= cfg.band_maybe:
        return "talvez_relevante"
    return "ignorar"


def score_job(job: dict) -> dict:
    """Calcula score 0-100 para job dict.

    Keys: title, description, location, modality, seniority, technologies.
    Retorna breakdown completo.
    """
    title = job.get("title") or ""
    desc = job.get("description")
    loc = job.get("location")
    modality = job.get("modality")
    seniority = job.get("seniority")
    techs = job.get("technologies")

    s_sen, b_sen = score_seniority(seniority)
    s_area, b_area = score_area(title, desc)
    s_mod, b_mod = score_modality(modality)
    s_tech, b_tech = score_technologies(techs)
    s_pen, b_pen = score_penalties(title, desc, loc, modality)

    # Base (padrão 30) como neutro para evitar negativo excessivo.
    # Júnior típico: 25+25+20+15=85 -> excelente; sênior: -50-10+25=-35 -> 0 após clamp.
    raw = s_sen + s_area + s_mod + s_tech + s_pen
    # Adiciona base 30: júnior típico 85+30=115 -> cap 100.
    # Sem base seria 85 -> muito_relevante (razoável). Mantemos base 30 e clamp 0-100.
    cfg = get_config()
    base = cfg.score_base
    final = raw + base
    final = max(0, min(100, final))

    # senioridade e modalidade sozinhas não bastam para recomendar ou notificar
    technical = not cfg.require_technical_match or has_technical_match(title, techs)
    ceiling = max(0, cfg.score_threshold - 1)
    if not technical and final > ceiling:
        b_pen = {**b_pen, "sem_perfil_tecnico": ceiling - final}
        final = ceiling

    return {
        "heuristic_score": final,
        "final_score": final,
        "technical_match": technical,
        "classification": classify_score(final),
        "breakdown": {
            "seniority": b_sen,
            "area": b_area,
            "modality": b_mod,
            "technologies": b_tech,
            "penalties": b_pen,
            "raw_sum": raw,
            "base": base,
        },
        "seniority_breakdown": b_sen,
        "area_breakdown": b_area,
        "modality_breakdown": b_mod,
        "tech_breakdown": b_tech,
        "penalties": b_pen,
    }
