# api/tasks.py
"""
Módulo de Definição de Tarefas Assíncronas (Celery).

Este módulo define as tarefas que serão executadas em segundo plano pelos
workers do Celery. A principal vantagem é desacoplar processos demorados
da API principal, garantindo que a API permaneça rápida e responsiva.

- `celery_app`: Instancia a aplicação Celery e carrega sua configuração
  a partir do módulo `api.celery_config`.

- `populate_sinapi_task`: É a tarefa principal, que atua como uma ponte entre
  a API e o toolkit `autosinapi`. Ela recebe os dicionários de configuração
  do endpoint da API e os repassa para a função `autosinapi.run_etl`.
  Todo o processo de download, processamento e carga de dados acontece
  aqui, de forma isolada do processo da API.
"""

import os
import logging
from celery import Celery
from sqlalchemy import text
import autosinapi

from . import etl_events
from .etl_events import ETLEvent

logger = logging.getLogger("autosinapi.tasks")

# Instancia o app Celery
celery_app = Celery('tasks')
celery_app.config_from_object('api.celery_config')


def run_populate_task(db_config: dict, sinapi_config: dict, lock_token: str = None,
                      task_id: str = None) -> dict:
    """Executa o ETL e libera o lock de posse ao final.

    Extraído do wrapper Celery para ser testável de forma isolada. A liberação
    do lock só ocorre se este processo for o dono (token confere), evitando
    corrida entre retentativas/workers distintos.

    Ao final, publica o evento de domínio `etl.completed` (adapter neutro,
    opt-in por `ETL_EVENT_WEBHOOK_URL`). A publicação é *best-effort*: falha
    do consumidor nunca altera o resultado nem a liberação do lock.
    """
    year = sinapi_config.get('year')
    month = sinapi_config.get('month')
    state = sinapi_config.get('state', 'SP')
    mode_suffix = 'sandbox' if os.getenv("AUTOSINAPI_SANDBOX") == "true" else 'prod'
    try:
        logger.info("Iniciando ETL para %s %s/%s (Modo: %s)...", state, month, year, mode_suffix)
        result = autosinapi.run_etl(
            db_config=db_config,
            sinapi_config=sinapi_config,
            mode='server'
        )
        if result.get("status") == "success":
            _invalidate_caches()
        _publish_etl_event(result, year, month, task_id)
        return result
    finally:
        # Libera o lock SOMENTE se este worker for o dono (token confere).
        from .populate_utils import release_populate_lock
        release_populate_lock(year, month, state, lock_token, sandbox=(mode_suffix == "sandbox"))


def _publish_etl_event(result: dict, year, month, task_id: str = None) -> None:
    """Publica `etl.completed` com o status terminal real da execução.

    Defesa em profundidade: envolve o publicador para que até um bug nele
    não comprometa o resultado do ETL nem a liberação do lock.
    """
    try:
        event = ETLEvent(
            year=int(year) if year is not None else 0,
            month=int(month) if month is not None else 0,
            status=str(result.get("status", "unknown")),
            task_id=task_id,
            records_inserted=result.get("records_inserted"),
        )
        etl_events.publish_etl_event(event)
    except Exception as exc:  # noqa: BLE001 — nunca propagar para o ETL
        logger.warning("Falha ao publicar etl.completed (ignorada): %s", exc)


def _invalidate_caches():
    """Invalida caches da API e do Kong após ETL bem-sucedido."""
    from .cache_utils import invalidate_cache
    n1 = invalidate_cache('cache:get_global_stats:*')
    n2 = invalidate_cache('cache:get_available_filters:*')
    n3 = invalidate_cache('respcache:*')
    logger.info(
        "Caches pós-ETL invalidados: API stats=%d filters=%d Kong=%d",
        n1, n2, n3
    )


@celery_app.task(bind=True, max_retries=3, default_retry_delay=300)
def populate_sinapi_task(self, db_config: dict, sinapi_config: dict, lock_token: str = None):
    """
    Ponte Celery para run_populate_task. Mantém a política de retentativa
    (específica do Celery) e delega a execução/liberação de lock. O
    `task_id` do Celery é repassado apenas como rastreio do evento de domínio.
    """
    result = run_populate_task(
        db_config, sinapi_config, lock_token=lock_token,
        task_id=getattr(self.request, "id", None),
    )

    if result.get("status") == "failure":
        msg = result.get("message", "")
        if "Too Many Requests" in msg or "429" in msg:
            raise self.retry(countdown=600)

    return result


@celery_app.task(acks_late=True, max_retries=1, default_retry_delay=3600)
def schedule_monthly_etl():
    """Periodic task (Celery beat): compute & dispatch ETL for each ETL_STATES."""
    from .config import settings
    from .populate_utils import compute_target_month, parse_etl_states, dispatch_populate

    try:
        year, month = compute_target_month(settings.ETL_LOOKBACK_MONTHS)
        states = parse_etl_states(settings.ETL_STATES)

        if not states:
            logger.warning("ETL_STATES is empty; no ETL dispatched")
            return {"dispatched": 0, "reason": "no states configured"}

        dispatched = 0
        for state in states:
            result = dispatch_populate(year, month, state)
            if result is not None:
                dispatched += 1
                logger.info("ETL dispatched: %s %02d/%d task=%s", state, month, year, result["task_id"])
            else:
                logger.info("ETL skipped (lock held): %s %02d/%d", state, month, year)

        logger.info("schedule_monthly_etl done: %d/%d dispatched", dispatched, len(states))
        return {"dispatched": dispatched, "total": len(states)}
    except Exception as exc:
        logger.error("schedule_monthly_etl failed: %s", exc, exc_info=True)
        try:
            import sentry_sdk
            sentry_sdk.capture_exception(exc)
        except ImportError:
            pass
        raise


@celery_app.task(acks_late=True, max_retries=3, default_retry_delay=120)
def generate_embeddings_task(model_slug: str = "bge_m3",
                             tipo_items: list = ("insumo", "composicao")):
    """Gera/popula embeddings vetoriais (ADR-006 / STORY-SRC-004, Fase 4).

    Lê os itens ATIVOS de cada tipo, gera embeddings em lotes via
    `EmbeddingProvider` (bge-m3 no notebook, fallback nomic local) e faz
    upsert na tabela `vec_<dims>_<slug>`. Degrada graciosamente quando a
    extensão vector não existe ou o provider está fora (sem 5xx/crash).
    """
    from .config import settings
    from .database import SessionLocal
    from .vector_store import (
        VECTOR_MODELS,
        EmbeddingProvider,
        ensure_vector_table,
        get_embedding_table,
        refresh_row_count,
        upsert_batch,
    )

    if model_slug not in VECTOR_MODELS:
        logger.warning("generate_embeddings_task: modelo desconhecido %s", model_slug)
        return {"status": "skipped", "reason": f"unknown model {model_slug}"}

    meta = VECTOR_MODELS[model_slug]
    db = SessionLocal()
    try:
        tname = ensure_vector_table(db, meta["dims"], model_slug)
        if tname is None:
            logger.warning("generate_embeddings_task: pgvector indisponível; pulando")
            return {"status": "skipped", "reason": "pgvector unavailable"}
        provider = EmbeddingProvider()
        batch_size = settings.EMBEDDING_BATCH_SIZE
        totals = {}
        for tipo in tipo_items:
            rows = db.execute(
                text(
                    f"""
                    SELECT codigo, descricao
                    FROM {get_embedding_table(tipo)}
                    WHERE status = 'ATIVO' AND descricao IS NOT NULL
                    ORDER BY codigo
                    """
                )
            ).fetchall()
            embedded = 0
            n = len(rows)
            for i in range(0, n, batch_size):
                chunk = rows[i:i + batch_size]
                texts = [r.descricao for r in chunk]
                vectors = provider.embed(texts)
                if not vectors or len(vectors) != len(chunk):
                    logger.warning("embed lote devolveu %d vecs p/ %d itens (tipo=%s)",
                                   len(vectors or []), len(chunk), tipo)
                    continue
                embedded += upsert_batch(
                    db, tname, tipo,
                    [(int(r.codigo), vec) for r, vec in zip(chunk, vectors)],
                )
            totals[tipo] = embedded
            logger.info("generate_embeddings_task %s: %d/%d embedded", tipo, embedded, n)
        refresh_row_count(db, meta["dims"], model_slug)
        return {"status": "success", "model": model_slug, "embedded": totals}
    finally:
        db.close()


# ══════════════════════════════════════════════════════════════════════════════
# Mercado Pago — reconciliação (Fase A do adapter do painel CMS/CRM)
# ══════════════════════════════════════════════════════════════════════════════
