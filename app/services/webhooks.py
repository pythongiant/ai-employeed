"""
Webhook ingestion path.

Shopify and Meta Ads both push, so polling 10k tenants every 6h is wasted
work — the source already knows when something changed. This receiver takes a
single payload, runs it through the same `normalize()` the puller uses, and
relies on the existing `(merchant_id, source, source_id, event_type)` unique
constraint for idempotency. Replays are safe.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..connectors.base import BaseConnector
from ..connectors.meta_ads import MetaAdsConnector
from ..connectors.shiprocket import ShiprocketConnector
from ..connectors.shopify import ShopifyConnector


CONNECTOR_BY_SOURCE: dict[str, type[BaseConnector]] = {
    ShopifyConnector.source_name: ShopifyConnector,
    ShiprocketConnector.source_name: ShiprocketConnector,
    MetaAdsConnector.source_name: MetaAdsConnector,
}


class WebhookError(ValueError):
    pass


class WebhookReceiver:
    def __init__(self, session: Session, source: str, merchant_id: str):
        if source not in CONNECTOR_BY_SOURCE:
            raise WebhookError(f"Unknown webhook source: {source!r}")
        if not merchant_id:
            raise WebhookError("merchant_id is required on every webhook.")
        self.session = session
        self.source = source
        self.merchant_id = merchant_id
        self.connector = CONNECTOR_BY_SOURCE[source](merchant_id)

    def ingest(self, payload: dict[str, Any]) -> dict[str, Any]:
        """
        Normalise one webhook payload into an Event and insert it.

        Dedupe is performed against `(merchant_id, source, source_id, event_type)`
        — the same unique key the puller relies on. Returns the inserted/duplicate
        verdict so the caller can ack or log accordingly.
        """
        if not isinstance(payload, dict):
            raise WebhookError("Webhook payload must be a JSON object.")

        event = self.connector.normalize(payload)

        existing = self.session.execute(
            text(
                "SELECT id FROM events "
                "WHERE merchant_id = :m AND source = :s "
                "  AND source_id = :sid AND event_type = :et"
            ),
            {
                "m": event.merchant_id,
                "s": event.source,
                "sid": event.source_id,
                "et": event.event_type,
            },
        ).first()
        if existing:
            return {
                "status": "duplicate",
                "source": event.source,
                "source_id": event.source_id,
                "event_type": event.event_type,
            }

        self.session.add(event)
        self.session.flush()
        return {
            "status": "inserted",
            "source": event.source,
            "source_id": event.source_id,
            "event_type": event.event_type,
            "id": event.id,
        }
