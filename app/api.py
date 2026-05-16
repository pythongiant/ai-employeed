from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from .db import db_session, init_db
from .services.agent import MarginBleedDetector
from .services.chat import ChatService
from .services.ingestor import IngestionService
from .services.webhooks import WebhookError, WebhookReceiver


app = FastAPI(title="AI Employees v0", version="0.1.0")


@app.on_event("startup")
def startup() -> None:
    init_db()


def get_db() -> Session:
    with db_session() as session:
        yield session


class IngestRequest(BaseModel):
    merchant_id: str
    since: datetime | None = None
    credentials: dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    merchant_id: str
    question: str


class AgentRequest(BaseModel):
    merchant_id: str
    lookback_days: int = 30


class WebhookRequest(BaseModel):
    merchant_id: str
    payload: dict[str, Any]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/ingest")
def ingest(payload: IngestRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    service = IngestionService(db, payload.merchant_id, payload.credentials)
    return service.sync(payload.since)


@app.post("/chat")
def chat(payload: ChatRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    service = ChatService(db, merchant_id=payload.merchant_id)
    return service.answer(payload.merchant_id, payload.question)


@app.post("/agent/margin-bleed")
def agent_margin_bleed(payload: AgentRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    detector = MarginBleedDetector(db, payload.merchant_id)
    return detector.run(lookback_days=payload.lookback_days)


@app.post("/webhook/{source}")
def webhook(source: str, payload: WebhookRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        receiver = WebhookReceiver(db, source, payload.merchant_id)
        return receiver.ingest(payload.payload)
    except WebhookError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/metrics")
def metrics(db: Session = Depends(get_db)) -> dict[str, Any]:
    return ChatService(db).list_available_metrics()


@app.get("/merchants")
def merchants(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(
        text("SELECT DISTINCT merchant_id FROM events ORDER BY merchant_id")
    ).all()
    return {"merchants": [r[0] for r in rows]}


@app.get("/events/count")
def events_count(merchant_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(
        text(
            "SELECT source, event_type, COUNT(*) AS n "
            "FROM events WHERE merchant_id = :m "
            "GROUP BY source, event_type"
        ),
        {"m": merchant_id},
    ).mappings().all()
    return {"merchant_id": merchant_id, "by_source": [dict(r) for r in rows]}
