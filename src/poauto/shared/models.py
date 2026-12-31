"""One schema. The docstring of each table names the service that writes it."""
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (BigInteger, Date, DateTime, ForeignKey, Index, Integer, Numeric, Sequence, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), dict: JSONB, list: JSONB, str: Text,
                           uuid.UUID: UUID(as_uuid=True), date: Date}


outbox_seq = Sequence("outbox_seq", metadata=Base.metadata)


def pk():
    return mapped_column(primary_key=True, default=uuid.uuid4)


class Email(Base):
    """Mail service. Classification writes only category, language and flags."""
    __tablename__ = "emails"
    id: Mapped[uuid.UUID] = pk()
    item_id: Mapped[str] = mapped_column(unique=True)
    message_id: Mapped[str | None] = mapped_column(index=True)
    content_hash: Mapped[str]
    thread_key: Mapped[str] = mapped_column(index=True)
    sender: Mapped[str] = mapped_column(index=True)
    sender_name: Mapped[str] = mapped_column(default="")
    subject: Mapped[str] = mapped_column(default="")
    body_text: Mapped[str] = mapped_column(default="")
    dmarc: Mapped[str] = mapped_column(default="none")
    auto_generated: Mapped[bool] = mapped_column(default=False)
    repeat_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("emails.id"))
    flags: Mapped[list] = mapped_column(default=list)
    category: Mapped[str | None] = mapped_column(index=True)
    language: Mapped[str | None]
    translation: Mapped[str | None]
    storage_prefix: Mapped[str]
    correlation_id: Mapped[str]
    received_at: Mapped[datetime] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)
    purged_at: Mapped[datetime | None]


class MailboxCursor(Base):
    """Mail service."""
    __tablename__ = "mailbox_cursors"
    name: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class Reply(Base):
    """Mail service. The row is written before sending; an unclear send is never repeated."""
    __tablename__ = "replies"
    BY_HAND = "hand:"  # starts the request key of a reply that a person wrote
    id: Mapped[uuid.UUID] = pk()
    request_key: Mapped[str] = mapped_column(unique=True)
    email_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("emails.id"), index=True)  # empty: a person started this email
    recipient: Mapped[str]
    thread_key: Mapped[str] = mapped_column(index=True)
    subject: Mapped[str]
    body: Mapped[str]
    status: Mapped[str]
    reason: Mapped[str] = mapped_column(default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class Attachment(Base):
    """Attachment service. One row per file; the mail body is a row too."""
    __tablename__ = "attachments"
    id: Mapped[uuid.UUID] = pk()
    email_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("emails.id"), index=True)
    name: Mapped[str]
    kind: Mapped[str]
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str]
    scan: Mapped[str] = mapped_column(default="pending")
    role: Mapped[str] = mapped_column(default="unknown")
    path: Mapped[str]
    view_path: Mapped[str | None]
    blocks_path: Mapped[str | None]
    ai_read: Mapped[bool] = mapped_column(default=False, server_default=text("false"))  # read from an image by the AI: a person must approve
    error: Mapped[str | None]


ACTIVE = "state NOT IN ('rejected','cancelled','failed')"


class PurchaseOrder(Base):
    """PO processing writes the data. Only the workflow service changes state."""
    __tablename__ = "purchase_orders"
    __table_args__ = (
        Index("uq_active_customer_po", "customer_id", "po_key", unique=True,
              postgresql_where=text(f"{ACTIVE} AND kind = 'po' AND customer_id IS NOT NULL AND po_key IS NOT NULL")),
        UniqueConstraint("email_id", "source_key"),
    )
    id: Mapped[uuid.UUID] = pk()
    email_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("emails.id"), index=True)
    attachment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("attachments.id"))
    source_key: Mapped[str]
    kind: Mapped[str] = mapped_column(default="po")
    state: Mapped[str] = mapped_column(index=True)
    run: Mapped[int] = mapped_column(default=1)
    customer_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"), index=True)
    po_number: Mapped[str | None]
    po_key: Mapped[str | None] = mapped_column(index=True)
    ship_to_code: Mapped[str | None]
    currency: Mapped[str | None] = mapped_column(String(3))
    net_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    total: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    simulation: Mapped[dict | None]
    waivers: Mapped[list] = mapped_column(default=list)
    create_attempt: Mapped[int] = mapped_column(default=0)
    auto_booked: Mapped[bool] = mapped_column(default=False)
    approved_by: Mapped[str | None]
    sap_order: Mapped[str | None] = mapped_column(index=True)
    wrong_order: Mapped[bool] = mapped_column(default=False)
    # Counted once, when the order is booked: how many fields were read, and how many of them right.
    fields_total: Mapped[int | None]
    fields_right: Mapped[int | None]
    claimed_by: Mapped[str | None]
    claimed_at: Mapped[datetime | None]
    prompt_version: Mapped[str | None]
    model_version: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)
    finished_at: Mapped[datetime | None]


class LineItem(Base):
    """PO processing. Typed values, rebuilt from field_values at each validation."""
    __tablename__ = "po_line_items"
    __table_args__ = (UniqueConstraint("po_id", "line_no"),
                      Index("ix_po_line_items_history", "sku", "po_id", postgresql_include=["quantity", "price"]))
    id: Mapped[uuid.UUID] = pk()
    po_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    line_no: Mapped[int]
    sku: Mapped[str | None]
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 3))
    unit: Mapped[str | None]
    price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    delivery_date: Mapped[date | None]


class FieldValue(Base):
    """PO processing writes AI values, reviewers write human ones. Old values stay with current = false."""
    __tablename__ = "field_values"
    __table_args__ = (Index("uq_current_field", "po_id", "line_no", "name", unique=True,
                            postgresql_where=text("current")),)
    id: Mapped[uuid.UUID] = pk()
    po_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    line_no: Mapped[int] = mapped_column(default=0)
    name: Mapped[str]
    value: Mapped[str | None]
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), default=Decimal(0))
    source: Mapped[str]
    set_by: Mapped[str]
    position: Mapped[dict | None]
    current: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=now)


class StepRun(Base):
    """Every service, through shared.steps."""
    __tablename__ = "step_runs"
    __table_args__ = (UniqueConstraint("entity", "step", "input_version"),)
    id: Mapped[uuid.UUID] = pk()
    entity: Mapped[str] = mapped_column(index=True)
    step: Mapped[str]
    input_version: Mapped[str]
    attempt: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(default="running")
    started_at: Mapped[datetime] = mapped_column(default=now)
    ended_at: Mapped[datetime | None]
    error: Mapped[str | None]


class ReviewTask(Base):
    """Workflow service."""
    __tablename__ = "review_tasks"
    __table_args__ = (Index("ix_review_tasks_open", "opened_at", postgresql_where=text("closed_at IS NULL")),)
    id: Mapped[uuid.UUID] = pk()
    po_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    email_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("emails.id"), index=True)
    type: Mapped[str] = mapped_column(default="review")
    reasons: Mapped[list] = mapped_column(default=list)
    assignee: Mapped[str | None]
    opened_at: Mapped[datetime] = mapped_column(default=now, index=True)
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[str | None]
    outcome: Mapped[str | None]


class SapCall(Base):
    """SAP adapter. A create row is committed before the call is made."""
    __tablename__ = "sap_calls"
    id: Mapped[uuid.UUID] = pk()
    request_key: Mapped[str] = mapped_column(unique=True)
    po_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    operation: Mapped[str]
    request: Mapped[dict]
    response: Mapped[dict | None]
    outcome: Mapped[str] = mapped_column(default="pending")
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)
    ended_at: Mapped[datetime | None]


class ShadowResult(Base):
    """SAP adapter. What staff keyed by hand, compared with what the app read."""
    __tablename__ = "shadow_results"
    po_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("purchase_orders.id"), primary_key=True)
    sap_order: Mapped[str]
    differences: Mapped[list]
    compared_at: Mapped[datetime] = mapped_column(default=now)


class Outbox(Base):
    __tablename__ = "outbox"
    id: Mapped[uuid.UUID] = pk()
    seq: Mapped[int] = mapped_column(BigInteger, server_default=text("nextval('outbox_seq')"))
    event: Mapped[dict]
    available_at: Mapped[datetime] = mapped_column(default=now)
    published_at: Mapped[datetime | None] = mapped_column(index=True)


class BusMessage(Base):
    """Local stand-in for Service Bus queues."""
    __tablename__ = "bus_messages"
    __table_args__ = (UniqueConstraint("service", "event_id"),
                      Index("ix_bus_ready", "service", "status", "available_at"))
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    service: Mapped[str]
    event_id: Mapped[str]
    key: Mapped[str]
    event: Mapped[dict]
    status: Mapped[str] = mapped_column(default="ready")
    deliveries: Mapped[int] = mapped_column(default=0)
    available_at: Mapped[datetime] = mapped_column(default=now)
    locked_until: Mapped[datetime | None]
    lock_token: Mapped[str | None]


class DeadLetter(Base):
    """Any service, so that a person sees every message that could not be processed."""
    __tablename__ = "dead_letters"
    id: Mapped[uuid.UUID] = pk()
    service: Mapped[str]
    event: Mapped[dict]
    error: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)
    resolved_at: Mapped[datetime | None]
    resolved_by: Mapped[str | None]


class AuditLog(Base):
    """Append only: a database trigger refuses update and delete."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(default=now)
    actor: Mapped[str]
    action: Mapped[str]
    entity: Mapped[str] = mapped_column(index=True)
    detail: Mapped[dict] = mapped_column(default=dict)


class Customer(Base):
    """Synced from SAP; rollout is set in the app."""
    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    domains: Mapped[list] = mapped_column(default=list)
    senders: Mapped[list] = mapped_column(default=list)
    currencies: Mapped[list] = mapped_column(default=list)
    date_order: Mapped[str | None]
    # shadow: never booked. approval: a person approves each PO. auto: booked without approval.
    rollout: Mapped[str] = mapped_column(default="shadow")
    signed_off_by: Mapped[str | None]


class ShipTo(Base):
    __tablename__ = "ship_tos"
    __table_args__ = (UniqueConstraint("customer_id", "address"),)
    id: Mapped[uuid.UUID] = pk()
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    code: Mapped[str]
    address: Mapped[str]
    added_by: Mapped[str] = mapped_column(default="sap")


class Material(Base):
    __tablename__ = "materials"
    sku: Mapped[str] = mapped_column(primary_key=True)
    description: Mapped[str] = mapped_column(default="")
    units: Mapped[list] = mapped_column(default=list)


class MaterialMap(Base):
    __tablename__ = "material_map"
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    customer_part: Mapped[str] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(ForeignKey("materials.sku"))
    added_by: Mapped[str] = mapped_column(default="sap")


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[dict]


class LlmCall(Base):
    __tablename__ = "llm_calls"
    id: Mapped[uuid.UUID] = pk()
    purpose: Mapped[str]
    model: Mapped[str]
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)


class MockSapOrder(Base):
    """Only used when PO_SAP=mock."""
    __tablename__ = "mock_sap_orders"
    number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[str]
    reference: Mapped[str]
    data: Mapped[dict]
    status: Mapped[str] = mapped_column(default="open")
