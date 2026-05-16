from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..connectors.meta_ads import MetaAdsConnector
from ..connectors.shiprocket import ShiprocketConnector
from ..connectors.shopify import ShopifyConnector
from ..models import Event


class IngestionService:
    """
    Pulls from every registered connector and writes normalized events.

    Idempotent: re-running the same window does not produce duplicates,
    because (merchant_id, source, source_id, event_type) is unique.
    """

    def __init__(self, session: Session, merchant_id: str, credentials: dict | None = None):
        self.session = session
        self.merchant_id = merchant_id
        self.credentials = credentials or {}

    def connectors(self):
        return [
            ShopifyConnector(self.merchant_id, self.credentials.get("shopify")),
            ShiprocketConnector(self.merchant_id, self.credentials.get("shiprocket")),
            MetaAdsConnector(self.merchant_id, self.credentials.get("meta_ads")),
        ]

    def _existing_keys(self, source: str) -> set[tuple[str, str]]:
        rows = self.session.execute(
            text(
                "SELECT source_id, event_type FROM events "
                "WHERE merchant_id = :m AND source = :s"
            ),
            {"m": self.merchant_id, "s": source},
        ).all()
        return {(r[0], r[1]) for r in rows}

    def sync(self, since: datetime | None = None) -> dict:
        since = since or (datetime.now(timezone.utc) - timedelta(days=60))
        per_source_inserted: dict[str, int] = {}
        per_source_skipped: dict[str, int] = {}

        for connector in self.connectors():
            existing = self._existing_keys(connector.source_name)
            events = connector.sync(since)

            inserted = 0
            skipped = 0
            for event in events:
                key = (event.source_id, event.event_type)
                if key in existing:
                    skipped += 1
                    continue
                self.session.add(event)
                existing.add(key)
                inserted += 1

            per_source_inserted[connector.source_name] = inserted
            per_source_skipped[connector.source_name] = skipped

        self.session.flush()
        return {
            "merchant_id": self.merchant_id,
            "since": since.isoformat(),
            "inserted": sum(per_source_inserted.values()),
            "skipped_as_duplicate": sum(per_source_skipped.values()),
            "per_source_inserted": per_source_inserted,
            "per_source_skipped": per_source_skipped,
        }
