"""Scheduler APScheduler: coleta periódica + digest diário.

Roda dentro da API e/ou no worker dedicado. Só o processo que detém a liderança agenda
tarefas; os outros ficam de reserva. A configuração é reavaliada a cada poucos segundos,
então mudanças no painel valem sem reiniciar.
"""

from __future__ import annotations

import logging
import signal
import threading

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.locks import Leadership
from app.core.logging import setup_logging
from app.core.runtime_config import get_config
from app.notifications.telegram_bot import TelegramBot
from app.services import evaluation
from app.workers.runner import (
    run_digest,
    run_followup,
    run_score_refresh,
    run_weekly,
    scheduled_pipeline,
)

setup_logging()
logger = logging.getLogger(__name__)

SYNC_SECONDS = 15


class SchedulerManager:
    def __init__(self, leadership: Leadership | None = None):
        self.scheduler = BackgroundScheduler(timezone="UTC")
        self.leadership = leadership or Leadership()
        self._applied: dict[str, tuple] = {}
        self._started_once = False
        self._refreshed = False
        # só o líder lê os cliques: o Telegram não aceita dois leitores do mesmo bot
        self.bot = TelegramBot(should_run=lambda: self.leadership.is_held)

    def start(self) -> None:
        evaluation.stop_event.clear()
        self.scheduler.add_job(
            self.sync, IntervalTrigger(seconds=SYNC_SECONDS), id="sync", max_instances=1
        )
        self.scheduler.start()
        self.sync()
        self.bot.start()
        logger.info("Scheduler iniciado")

    def shutdown(self, wait: bool = False) -> None:
        evaluation.stop_event.set()
        self.bot.stop()
        if self.scheduler.running:
            self.scheduler.shutdown(wait=wait)
        self.leadership.release()

    def sync(self) -> None:
        """Alinha as tarefas agendadas à configuração atual."""
        cfg = get_config()
        leader = self.leadership.hold()
        active = leader and cfg.scheduler_enabled
        if leader and not self._refreshed:
            self._refreshed = True
            self.scheduler.add_job(run_score_refresh, DateTrigger(), id="refresh_scores")

        self._apply(
            "pipeline",
            (cfg.scheduler_interval_minutes,) if active else None,
            scheduled_pipeline,
            lambda: IntervalTrigger(minutes=cfg.scheduler_interval_minutes),
        )
        hour, minute = map(int, cfg.digest_time.split(":"))
        self._apply(
            "digest",
            (hour, minute, cfg.display_timezone) if active and cfg.digest_enabled else None,
            run_digest,
            lambda: CronTrigger(hour=hour, minute=minute, timezone=cfg.display_timezone),
        )
        # lembretes e resumo semanal saem alguns minutos depois do digest, sem disputar o envio
        later = (hour * 60 + minute + 5) % (24 * 60)
        at = (later // 60, later % 60, cfg.display_timezone)
        self._apply(
            "followup",
            at if active and cfg.followup_enabled else None,
            run_followup,
            lambda: CronTrigger(hour=at[0], minute=at[1], timezone=at[2]),
        )
        weekly = (*at, cfg.weekly_summary_day)
        self._apply(
            "weekly",
            weekly if active and cfg.weekly_summary_enabled else None,
            run_weekly,
            lambda: CronTrigger(day_of_week=weekly[3], hour=at[0], minute=at[1], timezone=at[2]),
        )
        if active and not self._started_once:
            self._started_once = True
            if cfg.scheduler_collect_on_start:
                self.scheduler.add_job(scheduled_pipeline, DateTrigger(), id="initial")

    def _apply(self, job_id: str, signature: tuple | None, func, make_trigger) -> None:
        if self._applied.get(job_id) == signature:
            return
        if signature is None:
            self.scheduler.remove_job(job_id)
            del self._applied[job_id]
            logger.info("Scheduler: %s desativado", job_id)
            return
        self.scheduler.add_job(
            func,
            make_trigger(),
            id=job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )
        self._applied[job_id] = signature
        logger.info("Scheduler: %s agendado %s", job_id, signature)

    def describe(self) -> dict:
        """Estado real neste processo, para a API."""
        jobs = {j.id: j.next_run_time for j in self.scheduler.get_jobs() if j.id != "sync"}
        return {
            "leader": self.leadership.is_held,
            "next_pipeline": jobs.get("pipeline"),
            "next_digest": jobs.get("digest"),
            "next_followup": jobs.get("followup"),
            "next_weekly": jobs.get("weekly"),
        }


def start_scheduler(block: bool = True) -> SchedulerManager:
    manager = SchedulerManager()
    stop = threading.Event()
    if block:
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    manager.start()
    if block:
        stop.wait()
        logger.info("Scheduler parando")
        manager.shutdown()
    return manager


if __name__ == "__main__":
    start_scheduler(block=True)
