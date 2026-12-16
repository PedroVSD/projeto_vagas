"""Fase 5 - Runner: pipeline Collect → Scoring → Notification (monólito modular).

Usado pelo scheduler e via CLI/API manual.
Justificativa APScheduler (README § Decisões): mais simples que Celery+Redis para MVP,
sem broker externo, in-process, fácil teste. Celery entra só se escalar para workers distribuídos.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.locks import PipelineBusyError, pipeline_lock
from app.services.ingestion import ingest_all
from app.sources.registry import get_enabled_sources

logger = logging.getLogger(__name__)


def run_pipeline(sources: list | None = None) -> dict[str, Any]:
    """Executa pipeline completo e retorna métricas.

    Pipeline (Fase 5): cada fonte -> fetch -> normalize -> dedup -> score -> notify
    (scoring e notificação já ocorrem dentro de ingest_all via ingest_source).
    Levanta PipelineBusyError se já houver uma coleta em andamento.
    """
    try:
        with pipeline_lock():
            return _run(get_enabled_sources() if sources is None else sources)
    except PipelineBusyError:
        raise
    except Exception as e:
        logger.exception("Pipeline falhou: %s", e)
        return {"error": str(e)}


def scheduled_pipeline() -> None:
    """Versão do scheduler: se já houver coleta em andamento, pula esta rodada."""
    try:
        run_pipeline()
    except PipelineBusyError:
        logger.info("Coleta agendada pulada: já existe uma em andamento")


def _run(sources: list) -> dict[str, Any]:
    start = time.time()
    started_at = datetime.now(UTC)
    source_names = [s.name for s in sources]
    logger.info("Pipeline start sources=%s", source_names)

    db: Session = SessionLocal()
    try:
        results = ingest_all(db, sources)

        # Métricas agregadas
        total_collected = sum(r.get("collected", 0) for r in results)
        total_new = sum(r.get("new", 0) for r in results)
        total_dup = sum(r.get("duplicates", 0) for r in results)
        total_err = sum(r.get("errors", 0) for r in results)

        # Observabilidade (§16 - Fase 7)
        # jobs scored já via ingestion; contar notificações e por fonte
        from app.core.metrics import record_run
        from app.models.notification import Notification

        try:
            sent = (
                db.query(Notification)
                .filter(Notification.status == "sent", Notification.sent_at >= started_at)
                .count()
            )
        except Exception:
            sent = 0

        elapsed = round(time.time() - start, 2)
        # erros por fonte
        errors_by_source = {r["source"]: r.get("errors", 0) for r in results}
        metrics = {
            "collected": total_collected,
            "new": total_new,
            "duplicates": total_dup,
            "discarded": sum(r.get("discarded", 0) for r in results),
            "errors": total_err,
            "errors_by_source": errors_by_source,
            "notifications_sent": sent,
            "elapsed_s": elapsed,
            "sources": results,
        }
        # logging estruturado (Fase 7) - não expõe secrets
        logger.info("Pipeline done metrics=%s", metrics, extra={"metrics": metrics})
        try:
            record_run(metrics)
        except Exception:
            pass
        return metrics
    finally:
        db.close()


def run_digest() -> dict[str, Any]:
    """Gera e envia o digest diário com as vagas que ainda não foram enviadas."""
    from app.notifications.service import build_digest, get_enabled_providers, send_digest

    db = SessionLocal()
    try:
        digest = build_digest(db)
        providers = get_enabled_providers()
        if not providers:
            logger.info("Digest não enviado: nenhum provider habilitado")
            return {**digest, "sent": {}}
        sent = send_digest(db, digest, providers)
        logger.info("Digest: vagas=%d envio=%s", len(digest["top"]), sent)
        return {**digest, "sent": sent}
    finally:
        db.close()
