from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import requests

from ..config import get_settings
from ..models import Event


@dataclass(frozen=True)
class ConnectorResult:
    records: list[dict[str, Any]]


class BaseConnector(ABC):
    """
    Shared abstraction for all SaaS sources.

    A connector can fetch from a live HTTP endpoint or from a local fixture file.
    Subclasses only need to implement `normalize`.
    """

    source_name: str

    def __init__(self, merchant_id: str, credentials: dict[str, Any] | None = None):
        self.merchant_id = merchant_id
        self.credentials = credentials or {}
        self.settings = get_settings()

    @abstractmethod
    def fetch_raw(self, since: datetime) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def normalize(self, raw: dict[str, Any]) -> Event:
        raise NotImplementedError

    def sync(self, since: datetime) -> list[Event]:
        return [self.normalize(row) for row in self.fetch_raw(since)]

    def _fetch_json(self, url: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        headers = dict(self.credentials.get("headers", {}))
        timeout = self.settings.request_timeout_s
        response = requests.get(url, params=params, headers=headers, timeout=timeout)
        response.raise_for_status()
        payload = response.json()

        if isinstance(payload, list):
            return payload

        for key in ("data", "items", "results", "orders", "shipments", "ads"):
            value = payload.get(key)
            if isinstance(value, list):
                return value

        raise ValueError(f"Unsupported payload shape from {url}: expected list or wrapper object")

    def _load_fixture(self, path: str | None) -> list[dict[str, Any]]:
        if not path:
            return []
        p = Path(path)
        if not p.exists():
            return []
        return json.loads(p.read_text(encoding="utf-8"))

    @staticmethod
    def _parse_ts(value: Any) -> datetime:
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        if not value:
            return datetime.now(timezone.utc)
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    @staticmethod
    def _first(*values: Any, default: Any = None) -> Any:
        for value in values:
            if value is not None and value != "":
                return value
        return default
