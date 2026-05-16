from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from ..models import Event
from .base import BaseConnector


class ShiprocketConnector(BaseConnector):
    source_name = "shiprocket"

    def fetch_raw(self, since: datetime) -> list[dict[str, Any]]:
        fixture = self._load_fixture(self.settings.shiprocket_fixture_path)
        if fixture:
            return [r for r in fixture if self._parse_ts(r.get("shipped_at", r.get("ts", since))) >= since]

        url = self.settings.shiprocket_events_url
        if not url:
            return []

        return self._fetch_json(url, params={"since": since.isoformat(), "merchant_id": self.merchant_id})

    def normalize(self, raw: dict[str, Any]) -> Event:
        shipping_cost = raw.get("shipping_cost_inr", raw.get("amount_inr"))
        shipping_cost = float(shipping_cost) if shipping_cost is not None else None

        return Event(
            id=str(uuid.uuid4()),
            merchant_id=self.merchant_id,
            source=self.source_name,
            source_id=str(self._first(raw.get("id"), raw.get("shipment_id"), raw.get("awb_number"), default=uuid.uuid4())),
            event_type="shipment",
            ts=self._parse_ts(raw.get("shipped_at") or raw.get("ts") or raw.get("created_at")),
            amount_inr=shipping_cost,
            currency=self._first(raw.get("currency"), default="INR"),
            order_id=str(self._first(raw.get("order_id"), raw.get("reference_id"), raw.get("order_no"), default="")) or None,
            sku=self._first(raw.get("sku")),
            campaign_id=self._first(raw.get("campaign_id")),
            adset_id=self._first(raw.get("adset_id")),
            shipping_cost_inr=shipping_cost,
            cogs_estimate_inr=None,
            cod_flag=bool(raw.get("cod_flag")) if raw.get("cod_flag") is not None else None,
            pincode=str(self._first(raw.get("pincode"), raw.get("delivery_pincode")) or "") or None,
            meta=dict(raw.get("meta") or {}),
            raw=raw,
        )
