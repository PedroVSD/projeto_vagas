"""Fluxos com Postgres real (pulados sem TEST_DATABASE_URL)."""

from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from app.core import runtime_config
from app.core.locks import Leadership, PipelineBusyError, pipeline_lock
from app.main import app
from app.models import AppSetting, Job, JobScore, Notification
from app.scoring.llm import LLMClassification
from app.services import evaluation
from app.services.evaluation import evaluate_and_notify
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


def collect(db, source):
    """Coleta completa: grava, analisa e avisa."""
    metrics = ingest_source(db, source)
    evaluate_and_notify(db)
    return metrics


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
    collect(db, source)
    collect(db, source)
    assert provider.send.call_count == 1
    assert db.query(Notification).one().status == "sent"


def test_failed_notification_is_retried_on_same_row(db, provider):
    provider.send.return_value = False
    source = FakeSource("a", [job(1)])
    collect(db, source)
    provider.send.return_value = True
    collect(db, source)
    assert db.query(Notification).one().status == "sent"


def test_without_provider_creates_single_pending(db):
    source = FakeSource("a", [job(1)])
    collect(db, source)
    collect(db, source)
    assert db.query(Notification).one().provider == "none"


def test_digest_sends_pending_jobs_once(db, provider):
    from app.workers.runner import run_digest

    runtime_config.save_overrides(db, {"immediate_threshold": 100, "score_base": 10})
    collect(db, FakeSource("a", [job(1), job(2, "Junior Software Engineer")]))
    provider.send.assert_not_called()

    digest = run_digest()
    assert len(digest["top"]) == 2 and digest["sent"] == {"telegram": True}
    assert "https://x.test/1" in provider.send.call_args.args[0]["body"]
    assert run_digest()["top"] == []


def llm_mock(**values):
    llm = Mock()
    llm.is_enabled.return_value = True
    base = dict.fromkeys(
        ["relevance_score", "seniority_match", "area_match", "technology_match", "remote_match"], 0
    )
    llm.classify.return_value = LLMClassification(
        **{**base, "overall_match": 10, "recommendation": "consider", "reason": "x", **values}
    )
    return llm


@pytest.fixture
def no_wait(monkeypatch):
    waits = []
    monkeypatch.setattr(evaluation, "_wait_turn", lambda s: waits.append(s) or True)
    return waits


def test_llm_result_survives_and_is_not_repeated(db, provider, no_wait):
    llm = llm_mock()
    source = FakeSource("a", [job(1)])
    with patch("app.scoring.llm.get_llm_provider", return_value=llm):
        collect(db, source)
        collect(db, source)
    score = db.query(JobScore).one()
    assert llm.classify.call_count == 1
    assert score.llm_score == 10
    assert score.final_score == round(score.heuristic_score * 0.7 + 3)
    assert score.classification != "excelente"


def test_llm_queue_waits_takes_best_first_and_leaves_the_rest(db, provider, no_wait):
    runtime_config.save_overrides(db, {"llm_max_per_run": 2, "immediate_daily_limit": 10})
    jobs = [
        job(1, "Junior Backend", technologies=["SQL"], modality="hibrido"),
        job(2),
        job(3, "Junior MLOps"),
    ]
    llm = llm_mock(overall_match=95, recommendation="apply")
    with patch("app.scoring.llm.get_llm_provider", return_value=llm):
        ingest_source(db, FakeSource("a", jobs))
        result = evaluate_and_notify(db)
        assert (result["evaluated"], result["waiting"]) == (2, 1)
        seen = {c.args[0]["title"] for c in llm.classify.call_args_list}
        assert seen == {"Junior Data Engineer", "Junior MLOps"}
        # a que ficou na fila não é avisada sem análise
        assert provider.send.call_count == 2
        assert evaluate_and_notify(db)["evaluated"] == 1
    assert len(no_wait) == 3


def test_llm_outage_falls_back_to_heuristic(db, provider, no_wait):
    llm = llm_mock()
    llm.classify.return_value = None
    jobs = [job(n, f"Junior Data Engineer {n}") for n in range(5)]
    with patch("app.scoring.llm.get_llm_provider", return_value=llm):
        collect(db, FakeSource("a", jobs))
    assert llm.classify.call_count == evaluation.MAX_FAILURES
    assert provider.send.call_count == 5


def test_daily_limit_sends_best_and_leaves_rest_to_digest(db, provider):
    from app.workers.runner import run_digest

    runtime_config.save_overrides(db, {"immediate_daily_limit": 2})
    jobs = [job(n, f"Junior Data Engineer {n}") for n in range(4)]
    collect(db, FakeSource("a", jobs))
    evaluate_and_notify(db)
    assert provider.send.call_count == 2
    assert len(run_digest()["top"]) == 2
    # os envios do resumo não contam no limite imediato
    assert evaluation._immediate_sent_today(db) == 2


def test_non_technical_job_is_never_sent(db, provider):
    from app.workers.runner import run_digest

    admin = job(1, "Assistente Administrativo Júnior", technologies=[], description="Planilhas")
    collect(db, FakeSource("a", [admin]))
    provider.send.assert_not_called()
    assert run_digest()["top"] == []


def test_old_scores_are_refreshed(db, provider):
    ingest_source(db, FakeSource("a", [job(1)]))
    db.query(JobScore).update({"rules_version": 0, "final_score": 1})
    db.commit()
    evaluate_and_notify(db)
    assert db.query(JobScore).one().final_score > 1


def test_ingest_all_reads_in_parallel_and_isolates_failures(db):
    import threading

    from app.services.ingestion import ingest_all

    together = threading.Barrier(2, timeout=5)

    class Slow(FakeSource):
        def fetch_jobs(self):
            together.wait()  # só passa se as duas fontes forem lidas ao mesmo tempo
            return super().fetch_jobs()

    class Broken(FakeSource):
        def fetch_jobs(self):
            raise RuntimeError("fora do ar")

    senior = job(3, "Senior Data Engineer", seniority="senior")
    results = ingest_all(
        db, [Slow("a", [job(1)]), Slow("b", [job(2, "Junior MLOps"), senior]), Broken("c", [])]
    )
    assert [r["source"] for r in results] == ["a", "b", "c"]
    assert [r["new"] for r in results] == [1, 1, 0]
    assert results[1]["discard_reasons"] == {"senioridade fora do perfil (senior)": 1}
    assert results[2]["error"] == "fora do ar"


def test_application_tracking(db, provider):
    ingest_source(db, FakeSource("a", [job(1), job(2, "Junior MLOps")]))
    client = TestClient(app)
    first = db.query(Job).filter(Job.url.endswith("/1")).one().id

    r = client.patch(f"/jobs/{first}", json={"status": "applied", "notes": " falar com Ana "})
    assert r.json()["applied_at"] and r.json()["notes"] == "falar com Ana"
    applied_at = r.json()["applied_at"]
    r = client.patch(f"/jobs/{first}", json={"status": "interview"})
    assert (r.json()["applied_at"], r.json()["notes"]) == (applied_at, "falar com Ana")

    assert [j["id"] for j in client.get("/jobs/applications").json()["items"]] == [first]
    assert first not in [j["id"] for j in client.get("/jobs/recommended").json()["items"]]
    assert client.get("/jobs?status=interview").json()["total"] == 1

    # só a vaga sem decisão é avisada, mesmo que a outra reapareça na coleta
    collect(db, FakeSource("a", [job(1), job(2, "Junior MLOps")]))
    assert [c.args[0]["title"] for c in provider.send.call_args_list] == ["Junior MLOps"]
    db.expire_all()
    assert db.get(Job, first).status == "interview"

    assert client.patch(f"/jobs/{first}", json={"status": "new"}).json()["applied_at"] is None
    assert client.patch(f"/jobs/{first}", json={"status": "x"}).status_code == 422
    assert client.patch("/jobs/999", json={"status": "saved"}).status_code == 404


def test_telegram_click_updates_and_undoes(db):
    from app.notifications.telegram_bot import apply_click

    ingest_source(db, FakeSource("a", [job(1)]))
    job_id = db.query(Job).one().id
    assert apply_click(f"job:{job_id}:applied")[1] == "applied"
    assert apply_click(f"job:{job_id}:applied")[1] == "new"
    assert apply_click("job:999:saved")[1] is None
    assert apply_click(f"job:{job_id}:interview; drop")[1] is None


def test_migration_keeps_data(db):
    from alembic import command
    from alembic.config import Config

    ingest_source(db, FakeSource("a", [job(1)]))
    db.query(JobScore).update({"llm_score": 80})
    db.commit()
    db.close()
    cfg = Config("alembic.ini")
    command.downgrade(cfg, "002")
    command.upgrade(cfg, "head")
    score = db.query(JobScore).one()
    assert score.evaluated_at is not None and score.rules_version == 0
    assert db.query(Job).one().status == "new"


def test_manual_run_evaluates_in_background(db, provider):
    with patch("app.workers.runner.get_enabled_sources", return_value=[FakeSource("a", [job(1)])]):
        r = TestClient(app).post("/worker/run")
    assert r.json()["new"] == 1
    assert provider.send.call_count == 1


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
