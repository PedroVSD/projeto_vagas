"""Lembretes, resumo semanal e números das candidaturas."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app.main import app
from app.models import Job
from app.services import tracking
from app.services.applications import set_status
from app.services.ingestion import ingest_source
from tests.test_integration import FakeSource, job


def test_region_uses_location_then_source():
    assert tracking.region_of("São Paulo, SP", "linkedin") == "brasil"
    assert tracking.region_of("Remote - Brazil", "remoteok") == "brasil"
    assert tracking.region_of("Curitiba - PR", None) == "brasil"
    assert tracking.region_of("Berlin, Germany", "arbeitnow") == "exterior"
    assert tracking.region_of("Remote", "remoteok") == "exterior"
    assert tracking.region_of(None, "gupy") == "brasil"
    # siglas que também são de estados dos EUA ou de países não contam
    assert tracking.region_of("Barcelona, ES", "landingjobs") == "exterior"
    assert tracking.region_of("Boston, MA", "greenhouse") == "exterior"


def test_weekly_message_is_plain_and_pluralized():
    week = dict.fromkeys(
        ("applied", "applied_abroad", "interviews", "closed", "relevant", "relevant_abroad"), 0
    ) | {"active_applied": 1, "active_interview": 2, "saved": 1, "stale": 0}
    week |= {"applied": 3, "applied_abroad": 2, "interviews": 1, "relevant": 10}
    subject, body = tracking.format_weekly(week, 10)
    assert subject == "Resumo da semana — Job Finder"
    assert "- 3 candidaturas enviadas, 2 do exterior" in body
    assert "- 1 entrevista marcada" in body
    assert "- 10 vagas novas no seu perfil\n" in body
    assert "Em andamento: 1 candidatura e 2 entrevistas." in body
    assert "1 vaga salva espera candidatura." in body
    assert "sem novidade" not in body


def test_telegram_uses_buttons_from_payload():
    from app.notifications.telegram import TelegramProvider

    rows = [[{"text": "1. Entrevista", "callback_data": "job:3:interview"}]]
    assert TelegramProvider("t", "1")._keyboard({"body": "x", "buttons": rows}) == rows


def test_interview_date_follows_status():
    j = Job(status="new")
    set_status(j, "interview")
    assert j.applied_at and j.interview_at
    set_status(j, "closed")
    assert j.interview_at and j.applied_at
    set_status(j, "applied")
    assert j.interview_at is None and j.applied_at
    set_status(j, "dismissed")
    assert j.applied_at is None


def _provider():
    p = Mock()
    p.name = "telegram"
    p.send.return_value = True
    return p


def _jobs(db, *specs):
    ingest_source(db, FakeSource("remoteok", [job(i, **s) for i, s in enumerate(specs)]))
    return db.query(Job).order_by(Job.id).all()


def test_followup_reminds_once_per_interval(db):
    now = datetime.now(UTC)
    old, fresh, saved = _jobs(db, {}, {}, {})
    for j, status in ((old, "applied"), (fresh, "applied"), (saved, "saved")):
        set_status(j, status)
    old.status_changed_at = old.applied_at = now - timedelta(days=12)
    saved.status_changed_at = now - timedelta(days=30)
    db.commit()

    p = _provider()
    assert tracking.send_followups(db, [p], now)["jobs"] == 1
    payload = p.send.call_args.args[0]
    assert "Candidatura enviada, sem novidade há 12 dias" in payload["body"]
    assert old.url in payload["body"]
    assert [b["callback_data"] for b in payload["buttons"][0]] == [
        f"job:{old.id}:interview",
        f"job:{old.id}:closed",
    ]
    # já lembrado: só volta depois de mais um intervalo
    assert tracking.send_followups(db, [p], now + timedelta(days=1))["jobs"] == 0
    assert tracking.send_followups(db, [p], now + timedelta(days=11))["jobs"] == 2


def test_followup_is_retried_when_sending_fails(db):
    (j,) = _jobs(db, {})
    set_status(j, "interview")
    j.status_changed_at = datetime.now(UTC) - timedelta(days=20)
    db.commit()
    p = _provider()
    p.send.return_value = False
    assert tracking.send_followups(db, [p])["sent"] == {"telegram": False}
    p.send.return_value = True
    result = tracking.send_followups(db, [p])
    assert result == {"jobs": 1, "sent": {"telegram": True}}
    assert "Entrevista, sem novidade há 20 dias" in p.send.call_args.args[0]["body"]


def test_followup_click_marks_interview_and_undo_returns_to_applied(db):
    from app.notifications.telegram_bot import apply_click

    (j,) = _jobs(db, {})
    set_status(j, "applied")
    db.commit()
    assert apply_click(f"job:{j.id}:interview") == ("Entrevista registrada", "interview")
    assert apply_click(f"job:{j.id}:interview")[1] == "applied"
    assert apply_click(f"job:{j.id}:closed")[1] == "closed"


def test_stats_and_weekly(db):
    now = datetime.now(UTC)
    br, abroad, other = _jobs(
        db, {"location": "São Paulo, SP"}, {"location": "Berlin, Germany"}, {}
    )
    set_status(br, "applied")
    set_status(abroad, "interview")
    set_status(other, "saved")
    abroad.applied_at = now - timedelta(days=8)
    db.commit()

    s = TestClient(app).get("/jobs/stats").json()
    assert s["by_status"] == {"saved": 1, "applied": 1, "interview": 1, "closed": 0, "dismissed": 0}
    assert (s["applied_total"], s["interviews_total"], s["stale"]) == (2, 1, 0)
    assert len(s["weeks"]) == 12 and sum(w["applied"] for w in s["weeks"]) == 2
    assert s["weeks"][-1]["week"] <= now.date().isoformat()
    assert s["regions"]["brasil"]["applied"] == 1
    assert s["regions"]["exterior"] == {
        "collected": 2,
        "recommended": s["regions"]["exterior"]["recommended"],
        "applied": 1,
        "interviews": 1,
    }
    assert s["sources"][0]["label"] == "Remote OK" and s["sources"][0]["collected"] == 3

    week = tracking.build_weekly(db, now)
    # a candidatura de 8 dias atrás fica fora; a entrevista de hoje entra
    assert (week["applied"], week["applied_abroad"], week["interviews"]) == (1, 0, 1)
    assert (week["active_applied"], week["active_interview"], week["saved"]) == (1, 1, 1)


def test_manual_followup_and_weekly_without_provider(db):
    client = TestClient(app)
    assert client.post("/worker/followup").json() == {"sent": {}}
    assert client.post("/worker/weekly").json() == {"sent": {}}
