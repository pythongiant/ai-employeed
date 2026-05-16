"""
Honest eval: shows what works, what doesn't, and what we know to flag.

Runs without a Together API key. The first half pokes the citation auditor
with adversarial answers. The second runs the agent over the fixtures and
checks the expected SKU is flagged.

Usage:
    python scripts/eval.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Make `app.*` importable when run from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import db_session, init_db  # noqa: E402
from app.services.agent import MarginBleedDetector  # noqa: E402
from app.services.chat import ChatService, audit_citations  # noqa: E402
from app.services.ingestor import IngestionService  # noqa: E402
from app.services.sql_guard import SQLGuardError, parameterize_merchant_id  # noqa: E402
from app.services.webhooks import WebhookReceiver  # noqa: E402


def header(s: str) -> None:
    print(f"\n=== {s} ===")


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{(' — ' + detail) if detail else ''}")
    return ok


def eval_citations() -> int:
    header("citation contract")
    passed = 0
    failed = 0

    allowed = {("shopify", "order_1001"), ("meta_ads", "ad_A_2026-05-01")}

    cases = [
        {
            "name": "valid citation passes through",
            "answer": "Revenue from SKU-A was ₹299 [shopify:order_1001].",
            "expect_uncited": 0,
            "expect_invalid": 0,
            "expect_redacted_contains": "₹299 [shopify:order_1001]",
        },
        {
            "name": "uncited number is redacted",
            "answer": "Total revenue last week was ₹84,200.",
            "expect_uncited": 1,
            "expect_invalid": 0,
            "expect_redacted_contains": "[uncited:",
        },
        {
            "name": "fake citation flagged as invalid AND number redacted",
            "answer": "Spend was ₹1,390 [meta_ads:does_not_exist].",
            "expect_uncited": 1,
            "expect_invalid": 1,
            "expect_redacted_contains": "[uncited:",
        },
        {
            "name": "mixed: one cited, one not",
            "answer": "Revenue ₹299 [shopify:order_1001] vs spend ₹1,390 with no cite.",
            "expect_uncited": 1,
            "expect_invalid": 0,
            "expect_redacted_contains": "[uncited:",
        },
        {
            "name": "qualitative answer (no numbers) passes clean",
            "answer": "SKU-A has a margin problem; review pricing and zones.",
            "expect_uncited": 0,
            "expect_invalid": 0,
            "expect_redacted_contains": "SKU-A",
        },
    ]

    for c in cases:
        a = audit_citations(c["answer"], allowed)
        ok = (
            len(a.uncited_numbers) == c["expect_uncited"]
            and len(a.invalid_citations) == c["expect_invalid"]
            and c["expect_redacted_contains"] in a.redacted_text
        )
        if check(c["name"], ok, f"uncited={a.uncited_numbers} invalid={a.invalid_citations}"):
            passed += 1
        else:
            failed += 1

    print(f"  citation cases: {passed} pass / {failed} fail")
    return failed


def eval_agent() -> int:
    header("margin bleed agent")
    failed = 0
    merchant = "demo_merchant"

    init_db()
    with db_session() as s:
        IngestionService(s, merchant).sync()
    with db_session() as s:
        result = MarginBleedDetector(s, merchant).run(lookback_days=60)

    print(json.dumps(result["summary"], indent=2))

    flagged_skus = {f["sku"] for f in result["findings"]}
    if not check(
        "SKU-A is flagged as margin-negative",
        "SKU-A" in flagged_skus,
        f"flagged={sorted(flagged_skus)}",
    ):
        failed += 1
    if not check(
        "SKU-B is NOT flagged (healthy margin)",
        "SKU-B" not in flagged_skus,
        f"flagged={sorted(flagged_skus)}",
    ):
        failed += 1
    if not check(
        "linked ad spend is attributed to SKU-A",
        any(f["sku"] == "SKU-A" and f["linked_spend_inr"] > 0 for f in result["findings"]),
    ):
        failed += 1
    return failed


def eval_sql_param() -> int:
    """The merchant_id bind must override anything the LLM puts in the SQL."""
    header("parameterised SQL — tenant isolation")
    failed = 0

    rewrite_cases = [
        (
            "rewrites a matching literal to a bind",
            "SELECT * FROM events WHERE merchant_id = 'demo_merchant'",
            "demo_merchant",
            ":merchant_id",
        ),
        (
            "overrides a foreign-tenant literal",
            "SELECT * FROM events WHERE merchant_id = 'other_tenant' AND sku = 'X'",
            "demo_merchant",
            ":merchant_id",
        ),
        (
            "injects WHERE when none exists",
            "SELECT COUNT(*) FROM events",
            "demo_merchant",
            "WHERE merchant_id = :merchant_id",
        ),
        (
            "appends AND when WHERE exists without merchant_id",
            "SELECT * FROM events WHERE sku = 'SKU-A'",
            "demo_merchant",
            "AND merchant_id = :merchant_id",
        ),
        (
            "rewrites merchant_id IN (...) to bound equality",
            "SELECT * FROM events WHERE merchant_id IN ('a', 'b')",
            "demo_merchant",
            "merchant_id = :merchant_id",
        ),
    ]
    for name, sql_in, mid, expected_substr in rewrite_cases:
        try:
            g = parameterize_merchant_id(sql_in, mid)
            ok = expected_substr in g.sql and g.params == {"merchant_id": mid}
            if not check(name, ok, f"rewritten={g.sql!r}"):
                failed += 1
        except Exception as e:
            check(name, False, f"raised {type(e).__name__}: {e}")
            failed += 1

    reject_cases = [
        ("rejects DROP", "DROP TABLE events"),
        ("rejects INSERT", "INSERT INTO events VALUES (1)"),
        ("rejects non-events query", "SELECT * FROM sqlite_master"),
        ("rejects multiple statements", "SELECT * FROM events; SELECT 1"),
    ]
    for name, sql_in in reject_cases:
        try:
            parameterize_merchant_id(sql_in, "demo_merchant")
            check(name, False, "guard accepted a forbidden statement")
            failed += 1
        except SQLGuardError:
            check(name, True)

    # End-to-end: the cross-tenant literal returns zero rows for the caller.
    merchant = "demo_merchant"
    init_db()
    with db_session() as s:
        IngestionService(s, merchant).sync()
    with db_session() as s:
        chat = ChatService(s, merchant_id=merchant)
        own_rows = chat.query_metrics(
            "SELECT COUNT(*) AS n FROM events WHERE merchant_id = 'demo_merchant'"
        )
        cross_rows = chat.query_metrics(
            "SELECT COUNT(*) AS n FROM events WHERE merchant_id = 'evil_tenant'"
        )
    if not check(
        "cross-tenant literal in SQL returns the CALLER's rows, not the evil one's",
        own_rows[0]["n"] == cross_rows[0]["n"] and own_rows[0]["n"] > 0,
        f"own={own_rows[0]['n']} cross={cross_rows[0]['n']}",
    ):
        failed += 1

    return failed


def eval_webhook() -> int:
    """A pushed payload should land once and dedupe on replay."""
    header("webhook ingestion")
    failed = 0
    merchant = "webhook_merchant"
    payload = {
        "id": "wh_shopify_001",
        "created_at": "2026-05-15T10:00:00Z",
        "total_price": 499,
        "currency": "INR",
        "order_id": "wh_shopify_001",
        "sku": "SKU-WH",
        "cogs_estimate_inr": 200,
        "line_items": [{"sku": "SKU-WH", "quantity": 1, "price": 499}],
    }

    init_db()
    with db_session() as s:
        receiver = WebhookReceiver(s, "shopify", merchant)
        first = receiver.ingest(payload)
        second = receiver.ingest(payload)  # replay

    if not check("first push inserts", first["status"] == "inserted", str(first)):
        failed += 1
    if not check("replay is deduped", second["status"] == "duplicate", str(second)):
        failed += 1

    # And the event is queryable through the same path the puller writes to.
    with db_session() as s:
        chat = ChatService(s, merchant_id=merchant)
        rows = chat.query_metrics("SELECT source_id, amount_inr FROM events WHERE sku = 'SKU-WH'")
    if not check(
        "webhook-ingested row is queryable",
        len(rows) == 1 and rows[0]["source_id"] == "wh_shopify_001",
        f"rows={rows}",
    ):
        failed += 1

    return failed


def eval_known_gaps() -> int:
    """Where we know it breaks. Print, don't fail."""
    header("known gaps (eval honesty)")
    print("  - Citation auditor matches numbers naively. '₹4.2L' parses as one token,")
    print("    but '4.2 lakh rupees' as words may be missed. Acceptable for v0; a")
    print("    proper fix is an NER pass over the answer.")
    print("  - Webhook receiver does not yet verify HMAC signatures from Shopify/Meta.")
    print("    The dedupe key and normalize path are correct; signature verification")
    print("    is a settings-level addition (per-merchant secret).")
    print("  - Connectors are pull-based with no rate limiter. At 10k tenants this")
    print("    flattens Shopify before it ever pages.")
    print("  - Together AI's tool-calling support varies by model. Llama-3.3-70B works;")
    print("    smaller open models drop tool_calls silently.")
    return 0


def main() -> int:
    failed = 0
    failed += eval_citations()
    failed += eval_sql_param()
    failed += eval_webhook()
    failed += eval_agent()
    eval_known_gaps()
    print(f"\nresult: {'all checks passed' if failed == 0 else f'{failed} check(s) failed'}")
    return failed


if __name__ == "__main__":
    sys.exit(main())
