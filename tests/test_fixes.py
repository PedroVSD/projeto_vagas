"""Regressões de filtro, score, digest, segredos no log e acesso."""

import logging
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import runtime_config
from app.core.config import get_settings
from app.main import app
from app.notifications.formatting import format_job_message
from app.notifications.service import format_digest, notify_job
from app.scoring.filters import is_relevant
from app.scoring.heuristic import score_job
from app.services.normalization import extract_technologies, required_experience_years

_saved: dict = {}


@pytest.fixture(autouse=True)
def _fake_panel(monkeypatch):
    _saved.clear()
    monkeypatch.setattr(runtime_config, "load_overrides", lambda db: dict(_saved))


def override(**values):
    """Simula valores salvos no painel."""
    _saved.clear()
    _saved.update(values)
    runtime_config.invalidate_config()


@pytest.mark.parametrize(
    ("text", "years"),
    [
        ("exige 10+ anos", 10),
        ("8 years of professional experience", 8),
        ("5 anos de experiência com Python", 5),
        ("empresa com 10 anos de mercado", 0),
        ("50+ years in business", 0),
    ],
)
def test_required_experience_years(text, years):
    assert required_experience_years(text) == years


def test_description_mentions_do_not_discard():
    job = {
        "title": "Data Engineer",
        "description": "Principal responsabilidade: pipelines. You will lead projects and "
        "mentor each intern.",
        "seniority": "intern",  # extraído só da descrição
        "technologies": ["Python"],
    }
    assert is_relevant(job)[0] is True
    assert is_relevant({**job, "title": "Lead Data Engineer"})[0] is False


def test_structured_seniority_still_discards():
    job = {"title": "Programa 2027", "description": "Venha!", "seniority": "intern"}
    assert is_relevant(job)[0] is False


def test_filter_follows_panel():
    intern = {"title": "Estágio em dados", "seniority": "intern", "modality": "presencial"}
    assert is_relevant(intern)[0] is False
    override(accepted_seniorities=["intern"], accepted_modalities=["presencial"])
    assert is_relevant(intern)[0] is True
    override(blocked_keywords=["C++"])
    assert is_relevant({"title": "Junior C++ Developer", "seniority": "junior"})[0] is False


def test_custom_weights_and_technologies():
    override(
        score_base=0,
        tech_scores={"Rust": 12},
        area_scores={"security engineer": 7},
        seniority_scores={},
        modality_scores={},
    )
    assert "Rust" in extract_technologies("Experiência com Rust")
    result = score_job({"title": "Security Engineer", "technologies": ["Rust"]})
    assert result["final_score"] == 19


def test_invalid_saved_value_is_ignored():
    override(score_base="abc", tech_cap=10)
    cfg = runtime_config.get_config()
    assert (cfg.score_base, cfg.tech_cap) == (30, 10)


def test_env_beats_yaml(monkeypatch):
    assert runtime_config.get_config().telegram_throttle_seconds == 10  # do YAML
    monkeypatch.setenv("TELEGRAM_THROTTLE_SECONDS", "33")
    get_settings.cache_clear()
    assert runtime_config.get_config().telegram_throttle_seconds == 33


def test_digest_text_contains_jobs():
    digest = {
        "total": 10,
        "highly_relevant": 3,
        "relevant": 2,
        "discarded": 1,
        "top": [{"job_id": 1, "title": "Vaga X", "company": "Y", "score": 80, "url": "http://v"}],
    }
    subject, body = format_digest(digest)
    assert format_job_message({"subject": subject, "body": body}) == (subject, body)
    assert "Vaga X" in body and "http://v" in body


def test_below_immediate_is_not_sent_now():
    provider = Mock()
    assert notify_job(Mock(), Mock(), {"final_score": 65}, [provider]) == []
    provider.send.assert_not_called()


@pytest.mark.parametrize("failure", ["status", "network"])
def test_telegram_token_never_logged(caplog, failure):
    from app.notifications import telegram

    real_client = httpx.Client

    def handler(request):
        if failure == "network":
            raise httpx.ConnectError(f"falha em {request.url}")
        return httpx.Response(401, json={"ok": False})

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    with caplog.at_level(logging.DEBUG), patch.object(telegram.httpx, "Client", client):
        assert telegram.TelegramProvider("TOKEN-SECRETO", "1").send({"title": "t"}) is False
    assert caplog.text
    assert "TOKEN-SECRETO" not in caplog.text


def test_prompt_is_bounded_and_uses_profile():
    from app.scoring.llm import _build_user_prompt, system_prompt

    text = "a" * 50_000
    assert len(_build_user_prompt({"description": text, "requirements": text})) < 6_000
    override(llm_candidate_profile="Pleno em Rust")
    assert "Pleno em Rust" in system_prompt()


def test_linkedin_filters_follow_profile():
    from app.sources.registry import build_source

    assert (build_source("linkedin").experience, build_source("linkedin").workplace) == (
        "2,3",
        "2,3",
    )
    override(accepted_seniorities=["senior"], accepted_modalities=["presencial"])
    source = build_source("linkedin")
    assert (source.experience, source.workplace) == ("4", "1")


def test_every_source_builds():
    from app.sources.registry import SOURCE_NAMES, build_source

    for name in SOURCE_NAMES:
        assert build_source(name).name == name


def test_pick_queries_balances_and_respects_panel():
    from app.services.query_service import pick_queries

    override(
        search_queries=[
            {"query": "rust 1", "family": "a"},
            {"query": "rust 2", "family": "a"},
            {"query": "dados", "family": "b"},
            {"query": "off", "family": "c", "enabled": False},
            {"query": "x OR y", "family": "d", "kind": "boolean"},
        ]
    )
    assert pick_queries(10) == ["rust 1", "dados", "rust 2"]
    assert pick_queries(3, include_boolean=True) == ["rust 1", "dados", "x OR y"]


def test_access_rules(monkeypatch):
    client = TestClient(app)
    assert client.get("/worker/status").status_code == 200
    evil = {"Origin": "https://evil.example"}
    assert client.post("/notifications/test", headers=evil).status_code == 403
    same = {"Origin": "http://testserver"}
    assert client.post("/notifications/test", headers=same).status_code == 200
    assert client.get("/health", headers={"Host": "evil.example"}).status_code == 400

    monkeypatch.setenv("API_TOKEN", "segredo")
    get_settings.cache_clear()
    assert client.get("/health").status_code == 200
    assert client.get("/config").status_code == 401
    assert client.get("/worker/status").status_code == 401
    good = {"Authorization": "Bearer segredo"}
    assert client.get("/worker/status", headers=good).status_code == 200


def test_schema_matches_settings():
    from app.core.config import Settings
    from app.core.config_schema import FIELDS

    infra = {
        "app_name",
        "app_env",
        "debug",
        "log_level",
        "log_format",
        "api_port",
        "api_token",
        "cors_origins",
        "allowed_hosts",
        "database_url",
        "display_locale",
        "custom_sources",  # gerenciado pela tela Fontes
    }
    assert set(FIELDS) == set(Settings.model_fields) - infra
