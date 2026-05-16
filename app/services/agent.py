from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


@dataclass
class MarginFinding:
    sku: str
    orders: int
    avg_revenue_inr: float
    avg_cogs_estimate_inr: float
    avg_shipping_cost_inr: float
    avg_contribution_margin_inr: float
    linked_spend_inr: float
    recommendation: str


class MarginBleedDetector:
    """
    Autonomous agent scaffold.

    It watches the data, finds SKUs with negative contribution margin, and
    proposes an ops-saving action. It does not execute any external action.
    """

    def __init__(self, session: Session, merchant_id: str):
        self.session = session
        self.merchant_id = merchant_id

    def run(self, lookback_days: int = 30) -> dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(days=lookback_days)

        rows = self.session.execute(
            text(
                """
                SELECT
                    o.sku AS sku,
                    COUNT(*) AS orders,
                    AVG(COALESCE(o.amount_inr, 0)) AS avg_revenue_inr,
                    AVG(COALESCE(o.cogs_estimate_inr, 0)) AS avg_cogs_estimate_inr,
                    AVG(COALESCE(s.shipping_cost_inr, 0)) AS avg_shipping_cost_inr
                FROM events o
                LEFT JOIN events s
                    ON s.merchant_id = o.merchant_id
                   AND s.source = 'shiprocket'
                   AND s.event_type = 'shipment'
                   AND s.order_id = o.order_id
                WHERE o.merchant_id = :merchant_id
                  AND o.source = 'shopify'
                  AND o.event_type = 'order'
                  AND o.ts >= :since
                  AND o.sku IS NOT NULL
                GROUP BY o.sku
                HAVING COUNT(*) > 0
                ORDER BY orders DESC
                """
            ),
            {"merchant_id": self.merchant_id, "since": since},
        ).mappings().all()

        findings: list[MarginFinding] = []
        for row in rows:
            avg_margin = float(row["avg_revenue_inr"] or 0) - float(row["avg_cogs_estimate_inr"] or 0) - float(row["avg_shipping_cost_inr"] or 0)
            if avg_margin < 0:
                spend = self._linked_spend_for_sku(str(row["sku"]), since)
                rec = self._build_recommendation(str(row["sku"]), avg_margin, spend)
                findings.append(
                    MarginFinding(
                        sku=str(row["sku"]),
                        orders=int(row["orders"]),
                        avg_revenue_inr=float(row["avg_revenue_inr"] or 0),
                        avg_cogs_estimate_inr=float(row["avg_cogs_estimate_inr"] or 0),
                        avg_shipping_cost_inr=float(row["avg_shipping_cost_inr"] or 0),
                        avg_contribution_margin_inr=avg_margin,
                        linked_spend_inr=spend,
                        recommendation=rec,
                    )
                )

        return {
            "merchant_id": self.merchant_id,
            "lookback_days": lookback_days,
            "trigger": "negative_contribution_margin_by_sku",
            "run_at": datetime.now(timezone.utc).isoformat(),
            "findings": [asdict(f) for f in findings],
            "summary": self._summary(findings),
        }

    def _linked_spend_for_sku(self, sku: str, since: datetime) -> float:
        row = self.session.execute(
            text(
                """
                SELECT COALESCE(SUM(COALESCE(amount_inr, 0)), 0) AS spend
                FROM events
                WHERE merchant_id = :merchant_id
                  AND source = 'meta_ads'
                  AND event_type = 'ad_spend'
                  AND ts >= :since
                  AND sku = :sku
                """
            ),
            {"merchant_id": self.merchant_id, "since": since, "sku": sku},
        ).mappings().first()
        return float(row["spend"] or 0) if row else 0.0

    def _build_recommendation(self, sku: str, avg_margin: float, spend: float) -> str:
        if spend > 0:
            return (
                f"Pause or reduce paid acquisition for SKU {sku}. "
                f"Average contribution margin is ₹{abs(avg_margin):.0f} negative and linked ad spend is ₹{spend:.0f}."
            )
        return (
            f"Review pricing, shipping slabs, or COGS for SKU {sku}. "
            f"Average contribution margin is ₹{abs(avg_margin):.0f} negative."
        )

    def _summary(self, findings: list[MarginFinding]) -> dict[str, Any]:
        return {
            "flagged_skus": len(findings),
            "total_estimated_negative_margin_inr": round(sum(abs(f.avg_contribution_margin_inr) * f.orders for f in findings), 2),
            "top_finding": asdict(findings[0]) if findings else None,
        }
