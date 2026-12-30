"""Event contracts, routing and the outbox. Events carry IDs and paths, never email content."""
import uuid
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from .models import Outbox, now
from .telemetry import correlation_id

SERVICES = ("mail", "classification", "attachment", "po_processing", "sap_adapter", "inquiry", "workflow", "reporting")

ROUTES: dict[str, tuple[str, ...]] = {
    "email.received": ("classification",),
    "email.classified": ("attachment", "inquiry", "workflow"),
    "email.review_required": ("workflow",),
    "document.extracted": ("po_processing",),
    "document.failed": ("workflow",),
    "po.validate_requested": ("po_processing",),
    "po.validated": ("workflow",),
    "po.review_required": ("workflow",),
    "po.simulate_requested": ("sap_adapter",),
    "po.create_requested": ("sap_adapter",),
    "po.check_requested": ("sap_adapter",),
    "po.simulated": ("workflow", "reporting"),
    "po.booked": ("workflow", "reporting"),
    "po.create_unknown": ("workflow",),
    "po.status_changed": ("reporting",),
    "reply.requested": ("mail",),
}


class Reason(BaseModel):
    """Why a person must look: names the exact field."""
    model_config = ConfigDict(extra="forbid")
    code: str
    message: str
    field: str | None = None
    line: int | None = None


class Data(BaseModel):
    """Contract for every event body. Unknown members are refused."""
    model_config = ConfigDict(extra="forbid")
    po_id: uuid.UUID | None = None
    run: int | None = None
    attachment_id: uuid.UUID | None = None
    category: str | None = None
    state: str | None = None
    reasons: list[Reason] = []
    sap_order: str | None = None
    attempt: int | None = None
    deadline: datetime | None = None
    check: int | None = None
    reply_id: str | None = None
    version: str | None = None


NEEDS: dict[str, set[str]] = {
    "document.failed": {"attachment_id", "reasons"}, "email.classified": {"category"},
    "email.review_required": {"reasons"}, "po.review_required": {"po_id", "run", "reasons"},
    "po.booked": {"po_id", "run", "sap_order"}, "po.create_requested": {"po_id", "run", "attempt"},
    "po.create_unknown": {"po_id", "run", "attempt"}, "po.check_requested": {"po_id", "run", "attempt", "deadline"},
    "reply.requested": {"reply_id"}, "po.status_changed": {"po_id", "run", "state"},
    **{t: {"po_id", "run"} for t in ("po.validate_requested", "po.validated", "po.simulate_requested", "po.simulated")},
}


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: str
    email_id: uuid.UUID
    correlation_id: str
    occurred_at: datetime = Field(default_factory=now)
    data: Data = Data()
    only: str | None = None  # set when a dead letter is sent again to one service

    def targets(self) -> tuple[str, ...]:
        return (self.only,) if self.only else ROUTES[self.type]


def emit(s: Session, type_: str, email_id, delay: float = 0, **data) -> Event:
    """Write the event in the caller's transaction (outbox pattern)."""
    if type_ not in ROUTES:
        raise ValueError(f"unknown event {type_}")
    missing = [n for n in NEEDS.get(type_, ()) if data.get(n) in (None, [])]
    if missing:
        raise ValueError(f"{type_} lacks {missing}")
    e = Event(type=type_, email_id=email_id, correlation_id=correlation_id.get() or str(email_id), data=Data(**data))
    s.add(Outbox(event=e.model_dump(mode="json"), available_at=now() + timedelta(seconds=delay)))
    return e
