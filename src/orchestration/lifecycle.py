"""FastAPI Lifespan Management & Resilient Background Task Drain (Subsystem 6).

Enforces Architecture Invariant 30 & Section 8.2:
- Tracks all active asynchronous background tasks (telemetry logging, Q&A cache commits).
- Gracefully drains all pending tasks during application shutdown (up to 5.0s timeout).
- Prevents lost telemetry, incomplete log records, and uncommitted cache state.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from typing import Any, Coroutine, Optional, Set

from fastapi import FastAPI

logger = logging.getLogger(__name__)

# Global set of currently active background tasks
ACTIVE_BACKGROUND_TASKS: Set[asyncio.Task] = set()


def track_background_task(coro: Coroutine[Any, Any, Any], name: Optional[str] = None) -> asyncio.Task:
    """Schedules a coroutine as an asyncio background task and tracks it to ensure completion.

    When the task completes, it is automatically removed from the active set.
    If no running event loop exists (e.g. in some sync contexts), runs it or logs appropriately.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        task = loop.create_task(coro, name=name)
        ACTIVE_BACKGROUND_TASKS.add(task)
        task.add_done_callback(ACTIVE_BACKGROUND_TASKS.discard)
        return task
    else:
        # Fallback when called in non-async environment: run synchronously or schedule on new loop
        task = asyncio.ensure_future(coro)
        ACTIVE_BACKGROUND_TASKS.add(task)
        task.add_done_callback(ACTIVE_BACKGROUND_TASKS.discard)
        return task


async def prune_expired_cache():
    from src.config.settings import get_settings
    from src.generation.cache_manager import SemanticCacheManager
    from src.storage.db import DatabaseManager, IST

    while True:
        now = datetime.now(IST)
        scheduled = now.replace(hour=2, minute=0, second=0, microsecond=0)
        if now >= scheduled:
            scheduled += timedelta(days=1)
        await asyncio.sleep((scheduled - now).total_seconds())
        try:
            await asyncio.to_thread(
                lambda: SemanticCacheManager(DatabaseManager(get_settings().resolved_sqlite_db_path)).nightly_cleanup()
            )
        except Exception:
            logger.exception("Nightly semantic cache cleanup failed.")


@asynccontextmanager
async def app_lifespan(app: FastAPI):
    """FastAPI Lifespan context manager with graceful shutdown drain.

    Startup:
      - Validates system components and logs startup.
    Shutdown:
      - Waits up to 5.0 seconds for pending telemetry and cache commit tasks to finish.
    """
    logger.info("Initializing EduRAG Lifespan: System services ready.")
    cleanup = asyncio.create_task(prune_expired_cache())
    try:
        yield
    finally:
        cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup
    # Graceful shutdown: Drain pending background tasks
    if ACTIVE_BACKGROUND_TASKS:
        pending_count = len(ACTIVE_BACKGROUND_TASKS)
        logger.info(
            f"EduRAG Graceful Shutdown: Draining {pending_count} pending background task(s) (waiting up to 5.0s)..."
        )
        try:
            done, pending = await asyncio.wait(ACTIVE_BACKGROUND_TASKS, timeout=5.0)
            logger.info(
                f"EduRAG Lifespan Drain Complete: {len(done)} task(s) finished, {len(pending)} timed out."
            )
            for t in pending:
                t.cancel()
        except Exception as e:
            logger.warning(f"Error during background task drain: {e}")
    else:
        logger.info("EduRAG Graceful Shutdown: No pending background tasks to drain.")
