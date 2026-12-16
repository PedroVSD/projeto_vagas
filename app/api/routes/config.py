"""API de configuração usada pelo painel."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.config import Settings, get_settings
from app.core.config_schema import FIELDS, SECTIONS, bounds
from app.core.runtime_config import (
    build_config,
    load_overrides,
    save_overrides,
    yaml_values,
)
from app.services.query_service import get_configured_queries
from app.sources.registry import SOURCE_INFO

router = APIRouter(prefix="/config", tags=["config"])


class ConfigUpdate(BaseModel):
    values: dict[str, Any]


def _describe(config: Settings, overrides: dict[str, Any]) -> dict[str, Any]:
    values = config.model_dump(mode="json")
    from_env = get_settings().model_fields_set
    from_yaml = yaml_values()

    def field(meta: dict[str, Any]) -> dict[str, Any]:
        key = meta["key"]
        if key in overrides:
            origin = "panel"
        elif key in from_env:
            origin = "env"
        elif key in from_yaml or key == "search_queries":
            origin = "yaml"
        else:
            origin = "default"
        out = {**meta, **bounds(key), "origin": origin}
        if meta["type"] == "secret":
            # segredos nunca saem da API
            out["is_set"] = bool(values[key])
        elif key == "search_queries" and values[key] is None:
            out["value"] = get_configured_queries()
        else:
            out["value"] = values[key]
        return out

    return {
        "sections": [{**s, "fields": [field(f) for f in s["fields"]]} for s in SECTIONS],
        "auth_enabled": bool(get_settings().api_token),
    }


@router.get("", summary="Configuração atual, com origem de cada valor")
def read_config(db: Session = Depends(get_db)):
    overrides = load_overrides(db)
    try:
        config = build_config(overrides)
    except ValidationError:
        # valor salvo ficou inválido: mostra o que está de fato em vigor
        from app.core.runtime_config import get_config

        config = get_config()
    return _describe(config, overrides)


@router.put("", summary="Altera configurações; null volta ao valor do .env/YAML/padrão")
def update_config(update: ConfigUpdate, db: Session = Depends(get_db)):
    unknown = [k for k in update.values if k not in FIELDS]
    if unknown:
        raise HTTPException(422, {"errors": {k: "configuração desconhecida" for k in unknown}})
    bad_sources = set(update.values.get("enabled_sources") or []) - set(SOURCE_INFO)
    if bad_sources:
        raise HTTPException(422, {"errors": {"enabled_sources": "fonte desconhecida"}})
    try:
        config = save_overrides(db, update.values)
    except ValidationError as e:
        errors: dict[str, str] = {}
        for err in e.errors():
            # sem `input`: poderia ecoar um segredo
            path = [str(p) for p in err["loc"]]
            detail = " › ".join(path[1:])
            message = _translate(err)
            errors.setdefault(
                path[0] if path else "_", f"{detail}: {message}" if detail else message
            )
        raise HTTPException(422, {"errors": errors}) from None
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(503, "Não foi possível gravar no banco") from None
    return _describe(config, load_overrides(db))


def _translate(err: dict[str, Any]) -> str:
    ctx = err.get("ctx") or {}
    match err["type"]:
        case "greater_than_equal":
            return f"o mínimo é {ctx['ge']}"
        case "less_than_equal":
            return f"o máximo é {ctx['le']}"
        case "int_parsing" | "int_type" | "int_from_float":
            return "informe um número inteiro"
        case "string_too_short":
            return f"use ao menos {ctx['min_length']} caracteres"
        case "string_too_long":
            return f"use no máximo {ctx['max_length']} caracteres"
        case "literal_error":
            return "opção inválida"
        case "value_error":
            return str(ctx.get("error", "valor inválido"))
    return "valor inválido"
