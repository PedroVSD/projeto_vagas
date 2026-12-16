"""Queries de busca: definidas no painel ou, sem isso, em config/search_queries.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml  # type: ignore

from app.core.runtime_config import get_config


def load_queries_from_yaml(
    path: str | Path = "config/search_queries.yaml",
) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {"simple": [], "boolean": [], "search_profiles": {}, "settings": {}}
    with p.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {
        "simple": data.get("simple", []),
        "boolean": data.get("boolean", []),
        "search_profiles": data.get("search_profiles", {}),
        "settings": data.get("settings", {}),
    }


def get_all_queries(path: str | Path = "config/search_queries.yaml") -> list[dict[str, Any]]:
    data = load_queries_from_yaml(path)
    return data["simple"] + data["boolean"]


def get_search_profiles(path: str | Path = "config/search_queries.yaml") -> dict[str, Any]:
    """Retorna search_profiles do YAML (markdown/buscas_booleanas_vagas.md §11)."""
    return load_queries_from_yaml(path).get("search_profiles", {})


def get_queries_by_family(
    family: str, path: str | Path = "config/search_queries.yaml"
) -> list[dict[str, Any]]:
    return [q for q in get_all_queries(path) if q.get("family") == family]


def get_configured_queries() -> list[dict[str, Any]]:
    """Queries em vigor no formato {query, family, kind, enabled}, inclusive desativadas."""
    configured = get_config().search_queries
    if configured is not None:
        return [q.model_dump() for q in configured]
    data = load_queries_from_yaml()
    return [
        {"query": q["query"], "family": q.get("family") or "geral", "kind": kind, "enabled": True}
        for kind in ("simple", "boolean")
        for q in data[kind]
        if q.get("query")
    ]


def pick_queries(limit: int, include_boolean: bool = False) -> list[str]:
    """Escolhe até `limit` queries ativas, alternando famílias para cobrir todas as áreas."""
    by_family: dict[str, list[str]] = {}
    for q in get_configured_queries():
        if q["enabled"] and (include_boolean or q["kind"] == "simple"):
            by_family.setdefault(q["family"], []).append(q["query"])
    picked: list[str] = []
    while by_family and len(picked) < limit:
        for family in list(by_family):
            picked.append(by_family[family].pop(0))
            if not by_family[family]:
                del by_family[family]
            if len(picked) >= limit:
                break
    return picked
