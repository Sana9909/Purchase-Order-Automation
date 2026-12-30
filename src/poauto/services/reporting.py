"""Reporting service: counts, turnaround, the automatic booking gate, alerts and retention."""
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import case, func, or_, select, update

from ..shared.db import get_setting
from ..shared.events import Event
from ..shared.models import (Attachment, AuditLog, Customer, DeadLetter, Email, FieldValue, LlmCall, Outbox, PurchaseOrder, ReviewTask,
                             SapCall, ShadowResult, now)
from ..shared.telemetry import alert
from .app import App
from .workflow import Refused

SCORED = ("po_number", "ship_to", "currency", "total", "sku", "quantity", "unit", "price", "delivery_date")


def count(app: App, e: Event):
    """Business counters for the monitoring dashboards; the reports below read the tables."""
    import logging
    logging.getLogger("poauto.reporting").info("business_event", extra={"event_type": e.type, "state": e.data.state, "po_id": str(e.data.po_id)})


def summary(s, days: int = 30) -> dict:
    since = now() - timedelta(days=days)
    states = dict(s.execute(select(PurchaseOrder.state, func.count()).where(PurchaseOrder.created_at >= since).group_by(PurchaseOrder.state)).all())
    categories = dict(s.execute(select(func.coalesce(Email.category, "waiting"), func.count()).where(Email.created_at >= since).group_by(Email.category)).all())
    turn = s.execute(select(func.percentile_cont(0.5).within_group(func.extract("epoch", PurchaseOrder.finished_at - Email.received_at)),
                            func.percentile_cont(0.95).within_group(func.extract("epoch", PurchaseOrder.finished_at - Email.received_at)))
                     .join(Email, Email.id == PurchaseOrder.email_id).where(PurchaseOrder.state == "booked", PurchaseOrder.created_at >= since)).one()
    review = s.execute(select(func.count(), func.percentile_cont(0.5).within_group(func.extract("epoch", ReviewTask.closed_at - ReviewTask.opened_at)))
                       .where(ReviewTask.closed_at.is_not(None), ReviewTask.opened_at >= since)).one()
    daily = s.execute(select(func.date_trunc("day", PurchaseOrder.created_at).label("d"), func.count(),
                             func.count().filter(PurchaseOrder.state == "booked")).where(PurchaseOrder.created_at >= since).group_by("d").order_by("d")).all()
    reasons = s.execute(select(func.jsonb_array_elements(ReviewTask.reasons).op("->>")("code").label("c"), func.count())
                        .where(ReviewTask.opened_at >= since).group_by("c").order_by(func.count().desc()).limit(10)).all()
    shadow = s.execute(select(func.count(), func.count().filter(ShadowResult.differences == [])).where(ShadowResult.compared_at >= since)).one()
    return {"states": states, "categories": categories, "median_turnaround_seconds": _f(turn[0]), "p95_turnaround_seconds": _f(turn[1]),
            "reviews_closed": review[0], "median_review_seconds": _f(review[1]),
            "daily": [{"day": d.date().isoformat(), "received": r, "booked": b} for d, r, b in daily],
            "review_reasons": [{"code": c, "count": n} for c, n in reasons],
            "open_tasks": s.scalar(select(func.count()).select_from(ReviewTask).where(ReviewTask.closed_at.is_(None))),
            "shadow": {"compared": shadow[0], "matching": shadow[1]},
            "ai_cost_today": _f(s.scalar(select(func.sum(LlmCall.cost)).where(LlmCall.created_at >= now().replace(hour=0, minute=0, second=0, microsecond=0)))) or 0}


def _f(v):
    return None if v is None else float(v)


def customer_record(s, customer_id: str) -> dict:
    """The evidence for the automatic booking gate: accuracy on this customer's own booked POs."""
    booked = select(PurchaseOrder.id).where(PurchaseOrder.customer_id == customer_id, PurchaseOrder.state == "booked", PurchaseOrder.kind == "po")
    n = s.scalar(select(func.count()).select_from(booked.subquery()))
    wrong = s.scalar(select(func.count()).select_from(booked.where(PurchaseOrder.wrong_order).subquery()))
    first = (select(FieldValue.po_id, FieldValue.line_no, FieldValue.name, FieldValue.value.label("ai")).where(
        FieldValue.source == "ai", FieldValue.po_id.in_(booked), FieldValue.name.in_(SCORED)).subquery())
    final = (select(FieldValue.po_id, FieldValue.line_no, FieldValue.name, FieldValue.value.label("final")).where(
        FieldValue.current, FieldValue.po_id.in_(booked), FieldValue.name.in_(SCORED)).subquery())
    join = (first.c.po_id == final.c.po_id) & (first.c.line_no == final.c.line_no) & (first.c.name == final.c.name)
    # A field counts when either side has a value. A dropped line or a field a person had to add is an error.
    total, right = s.execute(select(func.count(), func.coalesce(func.sum(case((first.c.ai == final.c.final, 1), else_=0)), 0))
                             .select_from(first).join(final, join, full=True).where(or_(first.c.ai.is_not(None), final.c.final.is_not(None)))).one()
    return {"booked": n, "wrong": wrong, "fields": total, "accuracy": float(Decimal(right) / total) if total else None}


def gate(s, customer_id: str) -> tuple[bool, list[str], dict]:
    g, rec = get_setting(s, "gate"), customer_record(s, customer_id)
    missing = []
    if None in (g["min_pos"], g["min_accuracy"], g["spot_check_percent"]):
        missing.append("The business has not set the gate's numbers")
    else:
        if rec["booked"] < g["min_pos"]:
            missing.append(f"{rec['booked']} of {g['min_pos']} POs processed")
        if rec["accuracy"] is None or rec["accuracy"] < g["min_accuracy"]:
            missing.append(f"Accuracy is below {g['min_accuracy']:.1%}")
    if rec["wrong"]:
        missing.append(f"{rec['wrong']} wrong orders booked")
    return not missing, missing, rec


def set_rollout(s, customer_id: str, rollout: str, user: str, sign_off: bool = False):
    c = s.get(Customer, customer_id, with_for_update=True)
    if not c or rollout not in ("shadow", "approval", "auto"):
        raise Refused("Unknown customer or stage")
    if rollout == "auto":
        ok, missing, _ = gate(s, customer_id)
        if c.rollout != "approval":
            missing.append("The customer must be on approval first")
        if not sign_off:
            missing.append("Business sign-off is required")
        if missing:
            raise Refused("Automatic booking is not possible: " + "; ".join(missing))
    before, c.rollout = c.rollout, rollout
    c.signed_off_by = user if rollout == "auto" else None
    s.add(AuditLog(actor=user, action="rollout", entity=f"customer:{c.id}", detail={"from": before, "to": rollout}))


def health(s) -> dict:
    waiting = s.scalar(select(func.min(Email.received_at)).where(Email.category.is_(None), Email.purged_at.is_(None)))
    stuck = s.scalar(select(func.min(PurchaseOrder.created_at)).where(PurchaseOrder.state.in_(("extracting", "validating", "simulating", "creating", "checking_sap"))))
    oldest = min((x for x in (waiting, stuck) if x), default=None)
    calls, bad = s.execute(select(func.count(), func.count().filter(SapCall.outcome.in_(("unknown", "not_sent")))).where(SapCall.created_at > now() - timedelta(hours=1))).one()
    return {"dead_letters": s.scalar(select(func.count()).select_from(DeadLetter).where(DeadLetter.resolved_at.is_(None))),
            "outbox_waiting": s.scalar(select(func.count()).select_from(Outbox).where(Outbox.published_at.is_(None), Outbox.available_at < now())),
            "oldest_waiting_minutes": round((now() - oldest).total_seconds() / 60, 1) if oldest else 0,
            "sap_calls_last_hour": calls, "sap_error_percent": round(100 * bad / calls, 1) if calls else 0}


def check_alerts(app: App):
    with app.db() as s:
        h, limits, cost = health(s), get_setting(s, "alerts"), summary(s, 1)["ai_cost_today"]
    if h["oldest_waiting_minutes"] > limits["oldest_waiting_minutes"]:
        alert("oldest_waiting", minutes=h["oldest_waiting_minutes"])
    if h["sap_calls_last_hour"] >= 5 and h["sap_error_percent"] > limits["sap_error_percent"]:
        alert("sap_error_rate", percent=h["sap_error_percent"])
    if cost > limits["daily_ai_cost"]:
        alert("daily_ai_cost")
    if h["dead_letters"]:
        alert("dead_letters_open", count=h["dead_letters"])


def purge(app: App) -> int:
    """Delete email content after the agreed period. Order data and the audit trail stay. Off until a period is set."""
    if not app.cfg.retention_days:
        return 0
    busy = select(PurchaseOrder.email_id).where(PurchaseOrder.finished_at.is_(None))
    open_ = select(ReviewTask.email_id).where(ReviewTask.closed_at.is_(None))
    with app.db() as s:
        old = s.execute(select(Email.id, Email.storage_prefix).where(Email.created_at < now() - timedelta(days=app.cfg.retention_days), Email.purged_at.is_(None),
                                                                     Email.id.not_in(busy), Email.id.not_in(open_)).limit(500)).all()
    for eid, prefix in old:
        app.storage.delete_prefix(prefix)
        with app.db.begin() as s:
            s.execute(update(Email).where(Email.id == eid).values(body_text="", subject="[deleted]", translation=None, sender_name="", purged_at=now()))
            s.execute(update(Attachment).where(Attachment.email_id == eid).values(name="[deleted]"))
            s.add(AuditLog(actor="retention", action="purge", entity=f"email:{eid}", detail={}))
    return len(old)


HANDLERS = {"po.simulated": count, "po.booked": count, "po.status_changed": count}
