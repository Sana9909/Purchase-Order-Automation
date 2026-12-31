"""SAP adapter: simulate, search before create, create, and find out what happened after a timeout."""
import logging
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from ..adapters.sap import OrderLine, SalesOrder, SapRejected, SapUnavailable, SapUnclear
from ..shared import states
from ..shared.db import get_setting
from ..shared.errors import Pause
from ..shared.events import Event, Reason, emit
from ..shared.models import Attachment, Customer, LineItem, PurchaseOrder, SapCall, ShadowResult, now
from ..shared.steps import run_step
from ..shared.telemetry import alert, correlation_id
from .app import App

log = logging.getLogger("poauto.sap")


def order_of(s, po: PurchaseOrder) -> SalesOrder:
    lines = s.scalars(select(LineItem).where(LineItem.po_id == po.id).order_by(LineItem.line_no)).all()
    return SalesOrder(po.customer_id, po.po_number or "", po.currency, po.ship_to_code,
                      [OrderLine(x.line_no, x.sku, x.quantity, x.unit, x.price, x.delivery_date) for x in lines])


def is_shadow(s, customer_id: str) -> bool:
    return get_setting(s, "mode") == "shadow" or s.get(Customer, customer_id).rollout == "shadow"


def guarded(fn, *a):
    """SAP is down: hold the queue. Email is still accepted and waits its turn."""
    try:
        return fn(*a)
    except SapUnavailable as x:
        alert("sap_unavailable")
        raise Pause("SAP is unavailable", 60) from x


def simulate(app: App, e: Event):
    with app.db() as s:
        po = s.get(PurchaseOrder, e.data.po_id)
        if po.run != e.data.run or po.state != states.SIMULATING:
            return
        order, shadow = order_of(s, po), is_shadow(s, po.customer_id)
        tolerance = Decimal(str(get_setting(s, "price_tolerance_percent"))) / 100

    def compute():
        found = guarded(app.sap.find, order.customer_id, order.reference) if po.kind == "po" and not shadow else None
        if found:
            return found, None
        try:
            return None, guarded(app.sap.simulate, order)
        except SapUnclear as x:  # nothing is saved by a simulation, so repeating it is safe
            raise Pause("simulation timed out", 30) from x
        except SapRejected as x:
            return None, x

    def apply(s, result):
        row = s.get(PurchaseOrder, e.data.po_id, with_for_update=True)
        if row.run != e.data.run or row.state != states.SIMULATING:
            return
        found, sim = result
        reasons = []
        call = SapCall(request_key=f"{row.id}:{row.run}:simulate", po_id=row.id, operation="simulate", request=order.as_dict(), ended_at=now())
        s.add(call)
        if found:
            call.operation, call.outcome, call.response = "find", "found", {"sap_order": found.sap_order}
            reasons = [Reason(code="already_in_sap", message=f"SAP order {found.sap_order} already has this customer PO number", field="po_number")]
        elif isinstance(sim, SapRejected):
            call.outcome, call.response = "rejected", {"message": str(sim)}
            reasons = [Reason(code="sap_rejected", message=f"SAP: {sim}")]
        else:
            call.outcome = "ok"
            call.response = row.simulation = {"net_amount": None if sim.net_amount is None else str(sim.net_amount),
                                              "credit_ok": sim.credit_ok, "lines": sim.lines}
            if row.kind == "po":
                if sim.net_amount is None or abs(sim.net_amount - row.net_amount) > row.net_amount * tolerance:
                    reasons.append(Reason(code="price_mismatch", field="price", message=f"SAP net value {sim.net_amount} differs from the PO's {row.net_amount.normalize():f}"))
                for r in sim.lines:
                    want = next((x.quantity for x in order.lines if x.line_no == r["line_no"]), None)
                    if want is not None and Decimal(r["available"]) < want:
                        reasons.append(Reason(code="short_stock", field="quantity", line=r["line_no"], message=f"SAP confirms only {r['available']} of {want.normalize():f}"))
                if not sim.credit_ok:
                    reasons.append(Reason(code="credit_check", message="The order exceeds the customer's credit limit"))
                waived = {(w["code"], w.get("field"), w.get("line"), w["message"]) for w in row.waivers}
                reasons = [r for r in reasons if (r.code, r.field, r.line, r.message) not in waived]
        if reasons:
            emit(s, "po.review_required", row.email_id, po_id=str(row.id), run=row.run, reasons=reasons)
        else:
            emit(s, "po.simulated", row.email_id, po_id=str(row.id), run=row.run)
    run_step(app.db, f"po:{po.id}", "simulate", str(po.run), compute, apply)


def blocked(s, po: PurchaseOrder) -> str | None:
    """The last guard before SAP, read fresh from the database."""
    if is_shadow(s, po.customer_id):
        return "Booking is not switched on for this customer"
    if po.auto_booked and not get_setting(s, "auto_create_enabled"):
        return "Automatic booking was switched off"
    if po.auto_booked and po.attachment_id and s.get(Attachment, po.attachment_id).ai_read:
        return "Orders read from an image need approval"
    if not po.auto_booked and not po.approved_by:
        return "No approval is recorded"
    return None


def create(app: App, e: Event):
    """Rules: write the intent first; search first; send at most once per attempt; never resend after doubt."""
    key = f"{e.data.po_id}:{e.data.attempt}:create"
    base = dict(po_id=str(e.data.po_id), run=e.data.run)
    with app.db() as s:
        po = s.get(PurchaseOrder, e.data.po_id)
        if po.state != states.CREATING or po.run != e.data.run or po.create_attempt != e.data.attempt:
            return
        order = order_of(s, po)
        call = s.scalars(select(SapCall).where(SapCall.request_key == key)).first()
        if call and call.outcome != "not_sent":
            pass
        elif reason := blocked(s, po):
            with app.db.begin() as w:
                emit(w, "po.review_required", po.email_id, reasons=[Reason(code="booking_blocked", message=reason)], **base)
            return
        uncertain_before = s.scalars(select(SapCall.id).where(SapCall.po_id == po.id, SapCall.operation == "create",
                                                             SapCall.outcome.in_(("unknown", "pending")))).first()
    if call is None or call.outcome == "not_sent":
        found = guarded(app.sap.find, order.customer_id, order.reference)
        if found:
            with app.db.begin() as s:
                if uncertain_before and same_goods(order, found):  # our own earlier attempt did reach SAP
                    emit(s, "po.booked", po.email_id, sap_order=found.sap_order, **base)
                else:
                    emit(s, "po.review_required", po.email_id, **base, reasons=[Reason(
                        code="already_in_sap", field="po_number", message=f"SAP order {found.sap_order} already has this customer PO number")])
            return
    # Commit the intent before the call. The PO row lock makes two deliveries of one message take turns here.
    with app.db.begin() as s:
        s.get(PurchaseOrder, po.id, with_for_update=True)
        call = s.scalars(select(SapCall).where(SapCall.request_key == key)).first()
        if call and call.outcome != "not_sent":
            settle_again(s, po, call, base)
            return
        if call is None:
            call = SapCall(request_key=key, po_id=po.id, operation="create", request=order.as_dict())
            s.add(call)
        call.outcome = "pending"
        s.flush()
        call_id = call.id
    outcome, response, sap_order = "unknown", None, None
    try:
        sap_order = app.sap.create(order, correlation_id.get())
        outcome, response = "success", {"sap_order": sap_order}
    except SapUnavailable:
        with app.db.begin() as s:
            s.get(SapCall, call_id).outcome = "not_sent"
        alert("sap_unavailable")
        raise Pause("SAP is unavailable", 60) from None
    except SapRejected as x:
        outcome, response = "rejected", {"message": str(x)}
    except Exception as x:  # a timeout, or anything unexpected after sending: assume SAP may have booked it
        response = {"error": type(x).__name__}
        log.exception("create outcome unknown")
    with app.db.begin() as s:
        call = s.get(SapCall, call_id, with_for_update=True)
        call.outcome, call.response, call.ended_at = outcome, response, now()
        settle_again(s, po, call, base)


def settle_again(s, po, call: SapCall, base: dict):
    """Announce a recorded outcome. Also used when a message is delivered again after a crash."""
    if call.outcome == "success":
        emit(s, "po.booked", po.email_id, sap_order=call.response["sap_order"], **base)
    elif call.outcome == "rejected":
        emit(s, "po.review_required", po.email_id, reasons=[Reason(code="sap_rejected", message=f"SAP: {call.response['message']}")], **base)
    else:  # unknown, or pending because the process died mid-call
        call.outcome = "unknown"
        emit(s, "po.create_unknown", po.email_id, attempt=po.create_attempt, **base)


def same_goods(order: SalesOrder, found) -> bool:
    def goods(lines):
        return sorted((x[0], Decimal(str(x[1]))) for x in lines)
    return goods((x.sku, x.quantity) for x in order.lines) == goods((x["sku"], x["quantity"]) for x in found.lines)


def check(app: App, e: Event):
    """After a timeout, look again every few seconds: SAP may still be saving."""
    with app.db() as s:
        po = s.get(PurchaseOrder, e.data.po_id)
        if po.state != states.CHECKING or po.run != e.data.run:
            return
        order = order_of(s, po)
    n = e.data.check or 1
    found = guarded(app.sap.find, order.customer_id, order.reference)
    base = dict(po_id=str(po.id), run=po.run)

    def apply(s, _):
        if found:
            if same_goods(order, found):
                emit(s, "po.booked", po.email_id, sap_order=found.sap_order, **base)
            else:
                emit(s, "po.review_required", po.email_id, **base, reasons=[Reason(
                    code="already_in_sap", field="po_number", message=f"SAP order {found.sap_order} has this PO number but different goods")])
        elif now() < e.data.deadline:
            emit(s, "po.check_requested", po.email_id, delay=app.cfg.sap_recheck_seconds, attempt=e.data.attempt,
                 deadline=e.data.deadline, check=n + 1, **base)
        else:
            emit(s, "po.review_required", po.email_id, **base, reasons=[Reason(
                code="create_unconfirmed", message="SAP did not confirm the order and it cannot be found. Check SAP before booking again")])
    run_step(app.db, f"po:{po.id}", f"check-{e.data.attempt}", str(n), lambda: None, apply)


def compare_shadow(app: App) -> int:
    """Shadow run: compare what staff keyed into SAP with what the app read."""
    with app.db() as s:
        rows = s.scalars(select(PurchaseOrder).outerjoin(ShadowResult, ShadowResult.po_id == PurchaseOrder.id)
                         .where(PurchaseOrder.state == states.AWAITING, PurchaseOrder.kind == "po", ShadowResult.po_id.is_(None),
                                PurchaseOrder.created_at > now() - timedelta(days=60)).order_by(PurchaseOrder.created_at).limit(100)).all()
        todo = [(po, order_of(s, po)) for po in rows if is_shadow(s, po.customer_id)]
    n = 0
    for po, order in todo:
        try:
            found = app.sap.find(order.customer_id, order.reference)
        except SapUnavailable:
            return n
        if not found:
            continue
        diff = [] if same_goods(order, found) else ["lines"]
        if found.net_amount is not None and abs(found.net_amount - po.net_amount) > Decimal("0.02"):
            diff.append("net_amount")
        with app.db.begin() as s:
            s.merge(ShadowResult(po_id=po.id, sap_order=found.sap_order, differences=diff, compared_at=now()))
        n += 1
    return n


HANDLERS = {"po.simulate_requested": simulate, "po.create_requested": create, "po.check_requested": check}
