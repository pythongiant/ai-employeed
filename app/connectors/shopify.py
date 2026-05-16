from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from ..models import Event
from .base import BaseConnector


class ShopifyConnector(BaseConnector):
    source_name = "shopify"

    def fetch_raw(self, since: datetime) -> list[dict[str, Any]]:
        fixture = self._load_fixture(self.settings.shopify_fixture_path)
        if fixture:
            return [r for r in fixture if self._parse_ts(r.get("created_at", r.get("ts", since))) >= since]

        url = self.settings.shopify_events_url
        if not url:
            return []

        return self._fetch_json(url, params={"since": since.isoformat(), "merchant_id": self.merchant_id})

    def normalize(self, raw: dict[str, Any]) -> Event:
        line_items = raw.get("line_items") or []
        first_item = line_items[0] if line_items else {}
        amount = self._first(raw.get("total_price"), raw.get("amount_inr"), default=None)
        amount = float(amount) if amount is not None else None
        cogs = raw.get("cogs_estimate_inr")
        cogs = float(cogs) if cogs is not None else None

        return Event(
            id=str(uuid.uuid4()),
            merchant_id=self.merchant_id,
            source=self.source_name,
            source_id=str(self._first(raw.get("id"), raw.get("order_id"), raw.get("source_id"), default=uuid.uuid4())),
            event_type="order",
            ts=self._parse_ts(raw.get("created_at") or raw.get("ts")),
            amount_inr=amount,
            currency=self._first(raw.get("currency"), default="INR"),
            order_id=str(self._first(raw.get("order_id"), raw.get("id"), default="")) or None,
            sku=self._first(raw.get("sku"), first_item.get("sku")),
            campaign_id=self._first(raw.get("campaign_id")),
            adset_id=self._first(raw.get("adset_id")),
            shipping_cost_inr=None,
            cogs_estimate_inr=cogs,
            cod_flag=bool(raw.get("cod_flag")) if raw.get("cod_flag") is not None else None,
            pincode=str(self._first(raw.get("pincode")) or "") or None,
            meta=dict(raw.get("meta") or {}),
            raw=raw,
        )
