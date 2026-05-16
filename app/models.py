from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Event(Base):
    """
    Universal data model.

    Every row carries provenance (`source`, `source_id`) and common fields for
    cross-source joins. Source-specific data lives in `meta` and `raw`.
    """

    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint(
            "merchant_id", "source", "source_id", "event_type",
            name="uq_event_provenance",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    merchant_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)

    source: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    source_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)

    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)

    amount_inr: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)

    order_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    sku: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    campaign_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    adset_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)

    shipping_cost_inr: Mapped[float | None] = mapped_column(Float, nullable=True)
    cogs_estimate_inr: Mapped[float | None] = mapped_column(Float, nullable=True)
    cod_flag: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    pincode: Mapped[str | None] = mapped_column(String(16), nullable=True)

    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )
