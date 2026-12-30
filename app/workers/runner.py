"""Fase 5 - Runner: coleta (`run_pipeline`) e, em seguida, análise e avisos (`run_evaluation`).

Usado pelo scheduler e via CLI/API manual.
Justificativa APScheduler (README § Decisões): mais simples que Celery+Redis para MVP,
sem broker externo, in-process, fácil teste. Celery entra só se escalar para workers distribuídos.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Any

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.locks import PipelineBusyError, evaluation_lock, pipeline_lock
from app.services.evaluation import evaluate_and_notify
from app.services.ingestion import ingest_all
from app.sources.registry import get_enabled_sources

logger = logging.getLogger(__name__)


def run_pipeline(sources: list | None = None) -> dict[str, Any]:
    """Coleta as fontes e retorna métricas: fetch -> normalize -> filtro -> dedup -> score.

    Não envia avisos: chame `run_evaluation` depois.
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


def run_evaluation(metrics: dict[str, Any] | None = None) -> None:
    """Análise do LLM e avisos. Pode levar minutos; nunca levanta exceção.

    Se outra já estiver rodando, sai: ela mesma pega as vagas que acabaram de entrar.
    metrics: execução que originou a chamada, completada com o resultado.
    """
    try:
        with evaluation_lock() as acquired:
            if not acquired:
                logger.info("Análise já em andamento: as vagas novas entram na mesma fila")
                return
            with SessionLocal() as db:
                result = evaluate_and_notify(db)
        logger.info("Análise concluída: %s", result)
        if metrics is not None:
            metrics.update(result)
    except Exception as e:
        logger.error("Análise falhou: %s", type(e).__name__, exc_info=True)


def scheduled_pipeline() -> None:
    """Versão do scheduler: se já houver coleta em andamento, pula esta rodada."""
    try:
        run_evaluation(run_pipeline())
    except PipelineBusyError:
        logger.info("Coleta agendada pulada: já existe uma em andamento")


def _run(sources: list) -> dict[str, Any]:
    start = time.time()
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
        from app.core.metrics import record_run

        reasons: Counter[str] = Counter()
        for r in results:
            reasons.update(r.get("discard_reasons", {}))

        elapsed = round(time.time() - start, 2)
        # erros por fonte
        errors_by_source = {r["source"]: r.get("errors", 0) for r in results}
        metrics = {
            "collected": total_collected,
            "new": total_new,
            "duplicates": total_dup,
            "discarded": sum(r.get("discarded", 0) for r in results),
            "discard_reasons": dict(reasons.most_common()),
            "errors": total_err,
            "errors_by_source": errors_by_source,
            # completado por run_evaluation
            "notifications_sent": 0,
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
    from app.services.score_service import refresh_outdated_scores

    db = SessionLocal()
    try:
        refresh_outdated_scores(db)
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


def run_score_refresh() -> None:
    """Recalcula notas feitas com regras antigas, uma vez depois de atualizar o sistema."""
    from app.services.score_service import refresh_outdated_scores

    with SessionLocal() as db:
        refresh_outdated_scores(db)


def _send_tracking(kind: str) -> dict[str, Any]:
    from app.notifications import service as notifications
    from app.services import tracking

    send = tracking.send_followups if kind == "followup" else tracking.send_weekly
    with SessionLocal() as db:
        providers = notifications.get_enabled_providers()
        if not providers:
            logger.info("%s não enviado: nenhum provider habilitado", kind)
            return {"sent": {}}
        result = send(db, providers)
    logger.info("%s: %s", kind, result)
    return result


def run_followup() -> dict[str, Any]:
    """Lembra candidaturas sem novidade há alguns dias."""
    return _send_tracking("followup")


def run_weekly() -> dict[str, Any]:
    """Resumo semanal das candidaturas."""
    return _send_tracking("weekly")
