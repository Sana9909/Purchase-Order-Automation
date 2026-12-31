"""Reporting service: counts, turnaround, the automatic booking gate, alerts and retention."""
import uuid
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import case, func, or_, select, update

from ..shared.db import get_setting
from ..shared.events import Event
from ..shared.models import (Attachment, AuditLog, Customer, DeadLetter, Email, LlmCall, Outbox, PurchaseOrder, Reply, ReviewTask,
                             SapCall, ShadowResult, now)
from ..shared.telemetry import alert
from .app import App
from .workflow import Refused, score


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
    wrote = s.scalar(select(func.percentile_cont(0.5).within_group(func.extract("epoch", Reply.created_at - Email.received_at)))
                     .join(Email, Email.id == Reply.email_id).where(Reply.status == "sent", Reply.created_at >= since))
    return {"states": states, "emails": email_results(s, since), "quality": quality(s, since), "sap": sap_results(s, since), "median_reply_seconds": _f(wrote), "categories": categories, "median_turnaround_seconds": _f(turn[0]), "p95_turnaround_seconds": _f(turn[1]),
            "reviews_closed": review[0], "median_review_seconds": _f(review[1]),
            "daily": [{"day": d.date().isoformat(), "received": r, "booked": b} for d, r, b in daily],
            "review_reasons": [{"code": c, "count": n} for c, n in reasons],
            "open_tasks": s.scalar(select(func.count()).select_from(ReviewTask).where(ReviewTask.closed_at.is_(None))),
            "shadow": {"compared": shadow[0], "matching": shadow[1]},
            "ai_cost_today": _f(s.scalar(select(func.sum(LlmCall.cost)).where(LlmCall.created_at >= now().replace(hour=0, minute=0, second=0, microsecond=0)))) or 0}


def email_results(s, since) -> dict:
    """Every email counts once: failed, else with a person, else still being worked on, else successful."""
    dead = [uuid.UUID(x) for x in s.scalars(select(DeadLetter.event["email_id"].astext).where(DeadLetter.resolved_at.is_(None)))]
    failed = or_(Email.id.in_(select(PurchaseOrder.email_id).where(PurchaseOrder.state == "failed")), Email.id.in_(dead))
    person = Email.id.in_(select(ReviewTask.email_id).where(ReviewTask.closed_at.is_(None), ReviewTask.type != "spot_check"))
    working = or_(Email.category.is_(None), Email.id.in_(select(PurchaseOrder.email_id).where(PurchaseOrder.finished_at.is_(None))))
    result = case((failed, "failed"), (person, "in_review"), (working, "working"), else_="successful").label("r")
    n = dict(s.execute(select(result, func.count()).where(Email.created_at >= since).group_by(result)).all())
    total = sum(n.values())
    return {"total": total, "processed": total - n.get("working", 0), **{k: n.get(k, 0) for k in ("in_review", "failed", "successful")}}


def quality(s, since) -> dict:
    """Booked orders only: how many went through untouched, and how well the AI read them."""
    touched = or_(PurchaseOrder.id.in_(select(ReviewTask.po_id).where(ReviewTask.type != "spot_check", ReviewTask.po_id.is_not(None))),
                  PurchaseOrder.auto_booked.is_(False))
    booked, untouched, corrected, total, right = s.execute(select(
        func.count(), func.count().filter(~touched), func.count().filter(PurchaseOrder.fields_right < PurchaseOrder.fields_total),
        func.sum(PurchaseOrder.fields_total), func.sum(PurchaseOrder.fields_right)).where(
        PurchaseOrder.state == "booked", PurchaseOrder.kind == "po", PurchaseOrder.created_at >= since)).one()
    return {"booked": booked, "untouched": untouched, "corrected": corrected, "fields": int(total or 0), "fields_right": int(right or 0)}


def sap_results(s, since) -> dict:
    """An order that got no answer may still have been booked: the later check in SAP decides."""
    rows = s.execute(select(SapCall.operation, SapCall.outcome, func.count()).where(
        SapCall.created_at >= since, SapCall.operation.in_(("simulate", "create")), SapCall.outcome != "pending").group_by(SapCall.operation, SapCall.outcome)).all()
    out = {k: {"ok": 0, "refused": 0, "no_answer": 0} for k in ("simulate", "create")}
    for operation, outcome, n in rows:
        out[operation][{"ok": "ok", "success": "ok", "rejected": "refused"}.get(outcome, "no_answer")] += n
    return out


def _f(v):
    return None if v is None else float(v)


def customer_records(s, *ids: str) -> dict[str, dict]:
    """The evidence for the automatic booking gate: accuracy on each customer's own booked POs. No ids: every customer."""
    booked = [PurchaseOrder.state == "booked", PurchaseOrder.kind == "po", *([PurchaseOrder.customer_id.in_(ids)] if ids else [])]
    total, right, uncounted = defaultdict(int), defaultdict(int), []
    out = {c: {"booked": 0, "wrong": 0, "fields": 0, "accuracy": None} for c in ids or s.scalars(select(Customer.id))}
    for cid, n, wrong, a, b, counted in s.execute(select(
            PurchaseOrder.customer_id, func.count(), func.count().filter(PurchaseOrder.wrong_order), func.sum(PurchaseOrder.fields_total),
            func.sum(PurchaseOrder.fields_right), func.count(PurchaseOrder.fields_total)).where(*booked).group_by(PurchaseOrder.customer_id)):
        out[cid] |= {"booked": n, "wrong": wrong}
        total[cid], right[cid] = int(a or 0), int(b or 0)
        if counted < n:
            uncounted.append(cid)
    if uncounted:  # booked by the previous version while a release was under way
        for pid, cid in s.execute(select(PurchaseOrder.id, PurchaseOrder.customer_id).where(
                *booked, PurchaseOrder.customer_id.in_(uncounted), PurchaseOrder.fields_total.is_(None))).all():
            a, b = score(s, pid)
            total[cid] += a
            right[cid] += b
    for cid, n in total.items():
        out[cid] |= {"fields": n, "accuracy": right[cid] / n if n else None}
    return out


def gate(s, customer_id: str, rec: dict | None = None) -> tuple[bool, list[str], dict]:
    g, rec = get_setting(s, "gate"), rec or customer_records(s, customer_id)[customer_id]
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
    with app.db.begin() as s:  # emails that a person started belong to no received email
        s.execute(update(Reply).where(Reply.email_id.is_(None), Reply.body != "", Reply.status.not_in(("queued", "sending")),
                                      Reply.created_at < now() - timedelta(days=app.cfg.retention_days)).values(body="", subject="[deleted]"))
    for eid, prefix in old:
        app.storage.delete_prefix(prefix)
        with app.db.begin() as s:
            s.execute(update(Email).where(Email.id == eid).values(body_text="", subject="[deleted]", translation=None, sender_name="", purged_at=now()))
            s.execute(update(Reply).where(Reply.email_id == eid).values(body="", subject="[deleted]"))
            s.execute(update(Attachment).where(Attachment.email_id == eid).values(name="[deleted]"))
            s.add(AuditLog(actor="retention", action="purge", entity=f"email:{eid}", detail={}))
    return len(old)


HANDLERS = {"po.simulated": count, "po.booked": count, "po.status_changed": count}
