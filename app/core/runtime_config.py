"""Configuração efetiva: painel (banco) > .env > YAML > padrão.

`get_settings()` lê só o ambiente. Código de negócio deve usar `get_config()`, que junta
todas as camadas. O cache curto faz API e worker enxergarem mudanças sem reiniciar.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import SessionLocal

logger = logging.getLogger(__name__)

YAML_PATH = Path("config/search_queries.yaml")
CACHE_SECONDS = 5.0

# chave no YAML (seção, nome) -> campo em Settings
_YAML_FIELDS: dict[tuple[str, str], str] = {
    ("settings", "min_score_threshold"): "score_threshold",
    ("settings", "immediate_threshold"): "immediate_threshold",
    ("scheduler", "enabled"): "scheduler_enabled",
    ("scheduler", "interval_minutes"): "scheduler_interval_minutes",
    ("scheduler", "collect_on_start"): "scheduler_collect_on_start",
    ("scheduler", "digest_enabled"): "digest_enabled",
    ("scheduler", "digest_time"): "digest_time",
    ("throttling", "llm_throttle_seconds"): "llm_throttle_seconds",
    ("throttling", "telegram_throttle_seconds"): "telegram_throttle_seconds",
    ("display", "timezone"): "display_timezone",
    ("display", "date_format"): "display_date_format",
    ("display", "locale"): "display_locale",
}

_lock = threading.Lock()
_cache: tuple[Settings, Settings, float] | None = None  # (base, efetiva, expira em)
_last_overrides: dict[str, Any] = {}


def yaml_values(path: Path | None = None) -> dict[str, Any]:
    path = path or YAML_PATH
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}
    except (OSError, yaml.YAMLError) as e:
        logger.warning("YAML de configuração ilegível: %s", e)
        return {}
    return {
        field: data[section][name]
        for (section, name), field in _YAML_FIELDS.items()
        if isinstance(data.get(section), dict) and data[section].get(name) is not None
    }


def base_values() -> dict[str, Any]:
    """Valores sem o painel: .env por cima do YAML por cima dos padrões."""
    base = get_settings()
    values = base.model_dump()
    values.update({k: v for k, v in yaml_values().items() if k not in base.model_fields_set})
    return values


def load_overrides(db: Session) -> dict[str, Any]:
    from app.models.app_setting import AppSetting

    return {
        row.key: row.value for row in db.query(AppSetting).all() if row.key in Settings.model_fields
    }


def build_config(overrides: dict[str, Any]) -> Settings:
    """Valida o conjunto completo. Levanta ValidationError se algo não servir."""
    return Settings(**{**base_values(), **overrides})


def _build_tolerant(overrides: dict[str, Any]) -> Settings:
    """Descarta o que estiver inválido em vez de derrubar a aplicação."""
    try:
        return build_config(overrides)
    except ValidationError as e:
        bad = {str(err["loc"][0]) for err in e.errors() if err["loc"]}
        logger.error("Configuração inválida ignorada: %s", ", ".join(sorted(bad)) or "combinação")
        good = {k: v for k, v in overrides.items() if k not in bad} if bad else {}
        try:
            return build_config(good)
        except ValidationError:
            return get_settings()


def get_config() -> Settings:
    global _cache, _last_overrides
    base = get_settings()
    cached = _cache
    if cached and cached[0] is base and time.monotonic() < cached[2]:
        return cached[1]
    with _lock:
        cached = _cache
        if cached and cached[0] is base and time.monotonic() < cached[2]:
            return cached[1]
        try:
            with SessionLocal() as db:
                _last_overrides = load_overrides(db)
        except Exception as e:
            # banco fora do ar ou migração pendente: segue com o último estado conhecido
            logger.debug("Configuração do banco indisponível: %s", type(e).__name__)
        config = _build_tolerant(_last_overrides)
        _cache = (base, config, time.monotonic() + CACHE_SECONDS)
        return config


def invalidate_config() -> None:
    global _cache
    _cache = None


def save_overrides(db: Session, changes: dict[str, Any]) -> Settings:
    """Grava mudanças parciais; valor None remove o ajuste e volta à camada de baixo."""
    from app.models.app_setting import AppSetting

    merged = load_overrides(db)
    for key, value in changes.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    config = build_config(merged)
    normalized = config.model_dump(mode="json")

    for key, value in changes.items():
        row = db.get(AppSetting, key)
        if value is None:
            if row:
                db.delete(row)
        elif row:
            row.value = normalized[key]
        else:
            db.add(AppSetting(key=key, value=normalized[key]))
    db.commit()
    invalidate_config()
    return config
