"""Fluxos com Postgres real (pulados sem TEST_DATABASE_URL)."""

from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from app.core import runtime_config
from app.core.locks import Leadership, PipelineBusyError, pipeline_lock
from app.main import app
from app.models import AppSetting, Job, JobScore, Notification
from app.scoring.llm import LLMClassification
from app.services import score_service
from app.services.ingestion import ingest_source
from app.sources.base import JobSource, NormalizedJob, RawJob


class FakeSource(JobSource):
    def __init__(self, name, jobs):
        self.name = name
        self.jobs = jobs

    def fetch_jobs(self):
        return [RawJob(j["url"], j["title"], "Acme", j["url"], raw_payload=j) for j in self.jobs]

    def normalize_job(self, raw):
        base = {
            "company_name": "Acme",
            "description": "Python e SQL",
            "location": "Remote",
            "modality": "remoto",
            "seniority": "junior",
            "technologies": ["Python", "SQL"],
        }
        return NormalizedJob(**{**base, **raw.raw_payload})


def job(n, title="Junior Data Engineer", **extra):
    return {"url": f"https://x.test/{n}", "title": title, **extra}


@pytest.fixture
def provider():
    p = Mock(chat_id="1")
    p.name = "telegram"
    p.send.return_value = True
    with patch("app.notifications.service.get_enabled_providers", return_value=[p]):
        yield p


def test_ingest_filters_and_isolates_errors(db, provider):
    jobs = [
        job(1),
        job(2, "Junior Quebrada", technologies=[{"nao": "serializa"}]),
        job(3, "Senior Data Engineer", seniority="senior"),
        job(4, "Junior Backend Python", location="L" * 900, description="nul\x00 python"),
    ]
    metrics = ingest_source(db, FakeSource("a", jobs))
    assert (metrics["new"], metrics["discarded"], metrics["errors"]) == (2, 1, 1)
    assert {j.title for j in db.query(Job)} == {"Junior Data Engineer", "Junior Backend Python"}
    assert db.query(JobScore).count() == 2


def test_same_job_from_two_sources(db, provider):
    ingest_source(db, FakeSource("a", [job(1), job(2)]))
    metrics = ingest_source(db, FakeSource("b", [job(9, location="Worldwide", description="x")]))
    assert metrics["duplicates"] == 1
    # na mesma fonte, URLs diferentes continuam sendo vagas diferentes
    assert db.query(Job).count() == 2
    assert {j.description for j in db.query(Job)} == {"Python e SQL"}


def test_immediate_sent_once(db, provider):
    source = FakeSource("a", [job(1)])
    ingest_source(db, source)
    ingest_source(db, source)
    assert provider.send.call_count == 1
    assert db.query(Notification).one().status == "sent"


def test_failed_notification_is_retried_on_same_row(db, provider):
    provider.send.return_value = False
    source = FakeSource("a", [job(1)])
    ingest_source(db, source)
    provider.send.return_value = True
    ingest_source(db, source)
    assert db.query(Notification).one().status == "sent"


def test_without_provider_creates_single_pending(db):
    source = FakeSource("a", [job(1)])
    ingest_source(db, source)
    ingest_source(db, source)
    assert db.query(Notification).one().provider == "none"


def test_digest_sends_pending_jobs_once(db, provider):
    from app.workers.runner import run_digest

    runtime_config.save_overrides(db, {"immediate_threshold": 100, "score_base": 10})
    ingest_source(db, FakeSource("a", [job(1), job(2, "Junior Software Engineer")]))
    provider.send.assert_not_called()

    digest = run_digest()
    assert len(digest["top"]) == 2 and digest["sent"] == {"telegram": True}
    assert "https://x.test/1" in provider.send.call_args.args[0]["body"]
    assert run_digest()["top"] == []


def test_llm_result_survives_and_is_not_repeated(db, provider):
    llm = Mock()
    llm.is_enabled.return_value = True
    llm.classify.return_value = LLMClassification(
        relevance_score=0,
        seniority_match=0,
        area_match=0,
        technology_match=0,
        remote_match=0,
        overall_match=10,
        recommendation="consider",
        reason="x",
    )
    source = FakeSource("a", [job(1)])
    score_service._last_llm_call = 0
    with patch("app.scoring.llm.get_llm_provider", return_value=llm):
        ingest_source(db, source)
        score_service._last_llm_call = 0
        ingest_source(db, source)
    score = db.query(JobScore).one()
    assert llm.classify.call_count == 1
    assert score.llm_score == 10
    assert score.final_score == round(score.heuristic_score * 0.7 + 3)
    assert score.classification != "excelente"


def test_config_api_roundtrip(db):
    client = TestClient(app)

    def fields():
        sections = client.get("/config").json()["sections"]
        return {f["key"]: f for s in sections for f in s["fields"]}

    assert len(fields()["search_queries"]["value"]) > 20
    r = client.put(
        "/config",
        json={"values": {"telegram_bot_token": "SEGREDO", "score_threshold": 55, "tech_cap": 30}},
    )
    assert r.status_code == 200
    assert "SEGREDO" not in r.text and "SEGREDO" not in client.get("/config").text
    assert fields()["telegram_bot_token"]["is_set"] is True
    assert fields()["score_threshold"]["origin"] == "panel"
    assert runtime_config.get_config().score_threshold == 55

    client.put("/config", json={"values": {"telegram_bot_token": None, "tech_cap": None}})
    assert fields()["telegram_bot_token"]["is_set"] is False
    assert fields()["tech_cap"]["value"] == 25
    assert [s.key for s in db.query(AppSetting)] == ["score_threshold"]


@pytest.mark.parametrize(
    ("values", "key"),
    [
        ({"score_threshold": 400}, "score_threshold"),
        ({"score_threshold": 80, "immediate_threshold": 50}, "_"),
        ({"digest_time": "25:00"}, "digest_time"),
        ({"database_url": "x"}, "database_url"),
        ({"api_token": "x"}, "api_token"),
        ({"enabled_sources": ["nada"]}, "enabled_sources"),
        ({"tech_scores": {"Python": "muito"}}, "tech_scores"),
    ],
)
def test_config_api_rejects(db, values, key):
    r = TestClient(app).put("/config", json={"values": values})
    assert r.status_code == 422
    assert key in r.json()["detail"]["errors"]
    assert db.query(AppSetting).count() == 0


def test_pipeline_lock_is_exclusive(db):
    with pipeline_lock():
        with pytest.raises(PipelineBusyError), pipeline_lock():
            pass
        assert TestClient(app).post("/worker/run").status_code == 409
    with pipeline_lock():
        pass


def test_only_one_scheduler_leads_and_follows_config(db):
    from app.workers.scheduler import SchedulerManager

    first, second = SchedulerManager(), SchedulerManager(Leadership())
    try:
        first.start()
        second.start()
        assert first.describe()["next_pipeline"] is not None
        assert second.describe()["next_pipeline"] is None

        runtime_config.save_overrides(db, {"digest_enabled": False})
        first.sync()
        assert first.describe()["next_digest"] is None
        runtime_config.save_overrides(db, {"scheduler_enabled": False})
        first.sync()
        assert first.describe()["next_pipeline"] is None

        runtime_config.save_overrides(db, {"scheduler_enabled": True})
        first.shutdown()
        second.sync()
        assert second.describe()["next_pipeline"] is not None
    finally:
        first.shutdown()
        second.shutdown()


def test_recompute_all_applies_new_weights(db, provider):
    ingest_source(db, FakeSource("a", [job(1)]))
    runtime_config.save_overrides(db, {"score_base": -50})
    before = db.query(JobScore).one().final_score
    assert TestClient(app).post("/scoring/recompute-all?scope=all").json() == {"recomputed": 1}
    db.expire_all()
    assert db.query(JobScore).one().final_score < before
