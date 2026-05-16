from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings
from .models import Base


def get_engine() -> Engine:
    settings = get_settings()
    connect_args = {}
    if settings.database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    return create_engine(settings.database_url, future=True, echo=False, connect_args=connect_args)


_ENGINE = None
_SESSION_FACTORY = None


def engine() -> Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = get_engine()
    return _ENGINE


def session_factory() -> sessionmaker[Session]:
    global _SESSION_FACTORY
    if _SESSION_FACTORY is None:
        _SESSION_FACTORY = sessionmaker(bind=engine(), autoflush=False, autocommit=False, future=True)
    return _SESSION_FACTORY


@contextmanager
def db_session() -> Iterator[Session]:
    session = session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    Base.metadata.create_all(bind=engine())
    # Helpful indexes for the common access paths.
    with engine().begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_events_merchant_source_ts ON events (merchant_id, source, ts)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_events_merchant_order_id ON events (merchant_id, order_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_events_merchant_sku ON events (merchant_id, sku)"))
