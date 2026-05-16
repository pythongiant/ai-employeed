from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from ..models import Event
from .base import BaseConnector


class MetaAdsConnector(BaseConnector):
    source_name = "meta_ads"

    def fetch_raw(self, since: datetime) -> list[dict[str, Any]]:
        fixture = self._load_fixture(self.settings.meta_ads_fixture_path)
        if fixture:
            return [r for r in fixture if self._parse_ts(r.get("ts", r.get("date_start", since))) >= since]

        url = self.settings.meta_ads_events_url
        if not url:
            return []

        return self._fetch_json(url, params={"since": since.isoformat(), "merchant_id": self.merchant_id})

    def normalize(self, raw: dict[str, Any]) -> Event:
        spend = raw.get("spend_inr", raw.get("spend", raw.get("amount_inr")))
        spend = float(spend) if spend is not None else None

        return Event(
            id=str(uuid.uuid4()),
            merchant_id=self.merchant_id,
            source=self.source_name,
            source_id=str(self._first(raw.get("id"), raw.get("ad_id"), raw.get("campaign_id"), default=uuid.uuid4())),
            event_type="ad_spend",
            ts=self._parse_ts(raw.get("ts") or raw.get("date_start") or raw.get("date") or raw.get("created_at")),
            amount_inr=spend,
            currency=self._first(raw.get("currency"), default="INR"),
            order_id=str(self._first(raw.get("order_id")) or "") or None,
            sku=self._first(raw.get("sku"), raw.get("promoted_sku")),
            campaign_id=self._first(raw.get("campaign_id"), raw.get("campaign_name")),
            adset_id=self._first(raw.get("adset_id"), raw.get("adset_name")),
            shipping_cost_inr=None,
            cogs_estimate_inr=None,
            cod_flag=None,
            pincode=None,
            meta=dict(raw.get("meta") or {}),
            raw=raw,
        )
