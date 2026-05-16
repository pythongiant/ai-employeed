"""
Per-merchant work scheduler.

This is a deliberately small abstraction over a task queue. In v0 it executes
inline; in production you swap `InlineDispatcher` for `CeleryDispatcher` (or
RQ, Dramatiq, AWS SQS, etc.) without touching callers.

Why this shape:
  * Per-merchant tasks are the unit of work. Each is independent — sharding by
    `merchant_id` parallelizes trivially.
  * Each task is idempotent (see IngestionService and MarginBleedDetector) so
    retries are safe.
  * The dispatcher returns a handle the caller can await or fire-and-forget,
    matching how both modes (sync test, async prod) behave.

What this does NOT do (and what we'd add next):
  * Rate limiting per source (Shopify allows ~2 req/s/store on REST).
  * Backoff on 5xx — relies on the queue's native retry policy.
  * Webhook ingestion (we poll). At 10k merchants × 6h cadence that's fine;
    above that you flip to webhook-first and use this only for backfills.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, Future
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol


@dataclass
class JobResult:
    merchant_id: str
    job: str
    ok: bool
    payload: object | None = None
    error: str | None = None


class Dispatcher(Protocol):
    def submit(self, merchant_id: str, job: str, fn: Callable[[], object]) -> Future:
        ...


class InlineDispatcher:
    """Synchronous executor — fine for local dev, demos, and tests."""

    def submit(self, merchant_id: str, job: str, fn: Callable[[], object]) -> Future:
        f: Future = Future()
        try:
            f.set_result(JobResult(merchant_id, job, True, payload=fn()))
        except Exception as e:  # surface errors as JobResult, never let one tenant kill another
            f.set_result(JobResult(merchant_id, job, False, error=str(e)))
        return f


class ThreadedDispatcher:
    """In-process parallelism. Useful for stress tests up to ~hundreds of merchants."""

    def __init__(self, max_workers: int = 8):
        self.pool = ThreadPoolExecutor(max_workers=max_workers)

    def submit(self, merchant_id: str, job: str, fn: Callable[[], object]) -> Future:
        def _wrapped() -> JobResult:
            try:
                return JobResult(merchant_id, job, True, payload=fn())
            except Exception as e:
                return JobResult(merchant_id, job, False, error=str(e))
        return self.pool.submit(_wrapped)


# Production sketch — uncomment after `pip install celery redis`:
#
# from celery import Celery
# celery_app = Celery("ai_employees", broker="redis://localhost:6379/0")
#
# class CeleryDispatcher:
#     def submit(self, merchant_id: str, job: str, fn: Callable[[], object]) -> Future:
#         # Real impl would publish a JSON task envelope; the worker imports
#         # the corresponding service class and re-runs `fn` by name. We don't
#         # ship a worker here — see SCALE.md for the breakdown.
#         raise NotImplementedError


def fan_out(
    dispatcher: Dispatcher,
    merchant_ids: Iterable[str],
    job: str,
    factory: Callable[[str], Callable[[], object]],
) -> list[JobResult]:
    """
    Submit one job per merchant. Blocks until all finish.

    `factory(merchant_id)` returns the actual callable (lets us bind a
    fresh DB session per merchant in the worker).
    """
    futures = [dispatcher.submit(mid, job, factory(mid)) for mid in merchant_ids]
    return [f.result() for f in futures]
