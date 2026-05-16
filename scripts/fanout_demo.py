"""
Tiny demo of the per-merchant fan-out pattern.

Spawns N synthetic merchants, runs ingest + agent for each through the
ThreadedDispatcher, prints how long it took. This is the harness you'd point
at 10k tenants and watch break — see SCALE.md for what breaks first.

Usage:
    python scripts/fanout_demo.py --merchants 50 --workers 8
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import db_session, init_db
from app.services.agent import MarginBleedDetector
from app.services.ingestor import IngestionService
from app.services.scheduler import ThreadedDispatcher, fan_out


def run_for_merchant(merchant_id: str) -> dict:
    with db_session() as s:
        ingest = IngestionService(s, merchant_id).sync()
    with db_session() as s:
        agent = MarginBleedDetector(s, merchant_id).run()
    return {"ingest": ingest, "agent_findings": len(agent["findings"])}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--merchants", type=int, default=10)
    p.add_argument("--workers", type=int, default=4)
    args = p.parse_args()

    init_db()
    dispatcher = ThreadedDispatcher(max_workers=args.workers)
    merchant_ids = [f"tenant_{i:05d}" for i in range(args.merchants)]

    t0 = time.perf_counter()
    results = fan_out(
        dispatcher,
        merchant_ids,
        job="ingest_then_agent",
        factory=lambda mid: (lambda mid=mid: run_for_merchant(mid)),
    )
    elapsed = time.perf_counter() - t0

    ok = sum(1 for r in results if r.ok)
    print(f"ran {len(results)} merchants in {elapsed:.2f}s with {args.workers} workers "
          f"({ok} ok, {len(results) - ok} failed)")
    failures = [r for r in results if not r.ok][:3]
    for r in failures:
        print(f"  failure {r.merchant_id}: {r.error}")


if __name__ == "__main__":
    main()
