"""Workflow service: the only one that changes a PO's state. People act through the functions below."""
import random
import re
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import case, func, or_, select

from ..shared import states as st
from ..shared.db import get_setting
from ..shared.events import Event, Reason, emit
from ..shared.models import (Attachment, AuditLog, Customer, Email, FieldValue, LineItem, Material, MaterialMap, PurchaseOrder, Reply, ReviewTask,
                             ShipTo, now)
from .app import App
from .rules import WAIVABLE, squash

CLAIM = timedelta(minutes=15)
ADDRESS = re.compile(r"[^@\s,;:<>\"()]+@[^@\s,;:<>\"()]+\.[^@\s,;:<>\"()]+")
EDITABLE_HEADER = {"po_number", "po_date", "buyer_name", "ship_to", "bill_to", "payment_terms", "currency", "delivery_date", "tax", "freight", "total", "customer_id"}
EDITABLE_LINE = {"sku", "description", "quantity", "unit", "price", "amount", "delivery_date"}

SCORED = ("po_number", "ship_to", "currency", "total", "sku", "quantity", "unit", "price", "delivery_date")


class Refused(Exception):
    """The action is not allowed now. The message is shown to the user."""


# ---- events ----

def locked(s, e: Event) -> PurchaseOrder | None:
    po = s.get(PurchaseOrder, e.data.po_id, with_for_update=True)
    return po if po and po.run == e.data.run else None  # an event from before a correction is ignored


def start(s, po):
    if po.state == st.EXTRACTING:
        st.transition(s, po, st.VALIDATING, "workflow")


def on_validated(app: App, e: Event):
    with app.db.begin() as s:
        po = locked(s, e)
        if not po or po.state not in (st.EXTRACTING, st.VALIDATING):
            return
        start(s, po)
        st.transition(s, po, st.SIMULATING, "workflow")
        emit(s, "po.simulate_requested", po.email_id, po_id=str(po.id), run=po.run)


def on_review(app: App, e: Event):
    with app.db.begin() as s:
        po = locked(s, e)
        if not po or po.state not in (st.EXTRACTING, st.VALIDATING, st.SIMULATING, st.CREATING, st.CHECKING):
            return
        start(s, po)
        to_review(s, po, [r.model_dump() for r in e.data.reasons], "workflow")


def to_review(s, po, reasons: list[dict], actor: str):
    st.transition(s, po, st.REVIEW, actor, {"reasons": [r["code"] for r in reasons]})
    po.auto_booked, po.approved_by = False, None
    s.add(ReviewTask(po_id=po.id, email_id=po.email_id, reasons=reasons))


def ai_read(s, po) -> bool:
    """The AI wrote the text down from an image, so nothing independent confirms it."""
    return bool(po.attachment_id and s.get(Attachment, po.attachment_id).ai_read)


def on_simulated(app: App, e: Event):
    with app.db.begin() as s:
        po = locked(s, e)
        if not po or po.state != st.SIMULATING:
            return
        if po.kind == "enquiry":
            st.transition(s, po, st.ANSWERED, "workflow")
            answer_enquiry(s, po)
            return
        c = s.get(Customer, po.customer_id)
        auto = (get_setting(s, "mode") == "live" and c.rollout == "auto" and get_setting(s, "auto_create_enabled") and not po.waivers and not ai_read(s, po))
        if auto:
            po.auto_booked = True
            request_create(s, po, "automatic")
        else:
            st.transition(s, po, st.AWAITING, "workflow")
            check = [Reason(code="read_from_image", message="The AI read this order from an image. Compare every value with the image before you approve").model_dump()]
            s.add(ReviewTask(po_id=po.id, email_id=po.email_id, type="approval", reasons=check if ai_read(s, po) else []))


def request_create(s, po, actor):
    po.create_attempt += 1
    st.transition(s, po, st.CREATING, actor, {"attempt": po.create_attempt})
    emit(s, "po.create_requested", po.email_id, po_id=str(po.id), run=po.run, attempt=po.create_attempt)


def score(s, po_id) -> tuple[int, int]:
    """How many fields the PO has, and how many the AI read exactly as they were booked."""
    def values(name, *which):
        return select(FieldValue.line_no, FieldValue.name, FieldValue.value.label(name)).where(
            FieldValue.po_id == po_id, FieldValue.name.in_(SCORED), *which).subquery()
    first, final = values("ai", FieldValue.source == "ai"), values("final", FieldValue.current)
    join = (first.c.line_no == final.c.line_no) & (first.c.name == final.c.name)
    # A field counts when either side has a value. A dropped line or a field a person had to add is an error.
    total, right = s.execute(select(func.count(), func.coalesce(func.sum(case((first.c.ai == final.c.final, 1), else_=0)), 0))
                             .select_from(first).join(final, join, full=True).where(or_(first.c.ai.is_not(None), final.c.final.is_not(None)))).one()
    return total, right


def on_booked(app: App, e: Event):
    with app.db.begin() as s:
        po = s.get(PurchaseOrder, e.data.po_id, with_for_update=True)
        if po.state == st.BOOKED:
            return
        if po.state not in (st.CREATING, st.CHECKING, st.REVIEW):
            # SAP holds an order the app no longer expects. Say so loudly rather than hide it.
            s.add(ReviewTask(po_id=po.id, email_id=po.email_id, reasons=[Reason(
                code="booked_unexpectedly", message=f"SAP order {e.data.sap_order} exists although this PO is {po.state}").model_dump()]))
            return
        po.sap_order = e.data.sap_order
        st.transition(s, po, st.BOOKED, "sap_adapter", {"sap_order": po.sap_order})
        po.fields_total, po.fields_right = score(s, po.id)
        close_tasks(s, po, "sap_adapter", "booked")
        share = get_setting(s, "gate")["spot_check_percent"]
        if po.auto_booked and share and random.SystemRandom().random() * 100 < float(share):
            s.add(ReviewTask(po_id=po.id, email_id=po.email_id, type="spot_check"))


def on_unknown(app: App, e: Event):
    with app.db.begin() as s:
        po = locked(s, e)
        if not po or po.state != st.CREATING or po.create_attempt != e.data.attempt:
            return
        st.transition(s, po, st.CHECKING, "sap_adapter")
        emit(s, "po.check_requested", po.email_id, po_id=str(po.id), run=po.run, attempt=e.data.attempt, check=1,
             deadline=now() + timedelta(seconds=app.cfg.sap_recheck_window_seconds))


def on_document_failed(app: App, e: Event):
    pid = uuid.uuid5(e.data.attachment_id, "failed")
    with app.db.begin() as s:
        if s.get(PurchaseOrder, pid):
            return
        po = PurchaseOrder(id=pid, email_id=e.email_id, attachment_id=e.data.attachment_id, source_key=f"failed:{e.data.attachment_id}",
                           state=st.EXTRACTING, run=1, waivers=[])
        s.add(po)
        s.flush()
        st.transition(s, po, st.FAILED, "attachment", {"reasons": [r.code for r in e.data.reasons]})
        s.add(ReviewTask(po_id=pid, email_id=e.email_id, reasons=[r.model_dump() for r in e.data.reasons]))
    from ..shared.telemetry import alert
    alert("document_failed", po_id=str(pid))


def email_task(s, email_id, reasons: list[dict]):
    codes = {r["code"] for r in reasons}
    for t in s.scalars(select(ReviewTask).where(ReviewTask.email_id == email_id, ReviewTask.type == "email", ReviewTask.closed_at.is_(None))):
        if codes == {r["code"] for r in t.reasons}:
            return
    s.add(ReviewTask(email_id=email_id, type="email", reasons=reasons))


def on_classified(app: App, e: Event):
    text = {"po_change": "The customer wants to change an order", "po_cancellation": "The customer wants to cancel an order",
            "other": "The type of this email is not clear. Check that it is not an order"}.get(e.data.category)
    if not text:
        return
    with app.db.begin() as s:
        email_task(s, e.email_id, [Reason(code=e.data.category, message=text).model_dump()])


def on_email_review(app: App, e: Event):
    with app.db.begin() as s:
        email_task(s, e.email_id, [r.model_dump() for r in e.data.reasons])


# ---- replies ----

TEXT = {
    "en": ("Availability for your enquiry", "Hello,\n\nthank you for your enquiry. Current availability:\n\n{lines}\n\nThis is information only, not an order "
           "confirmation. Stock and prices can change.\n\nThis message was sent automatically.", "- {sku}: {qty} of {want} {unit} available{date}", " by {d}"),
    "de": ("Verfügbarkeit zu Ihrer Anfrage", "Guten Tag,\n\nvielen Dank für Ihre Anfrage. Aktuelle Verfügbarkeit:\n\n{lines}\n\nDies ist nur eine Information, keine "
           "Auftragsbestätigung. Bestand und Preise können sich ändern.\n\nDiese Nachricht wurde automatisch gesendet.", "- {sku}: {qty} von {want} {unit} verfügbar{date}", " bis {d}"),
}


def queue_reply(s, m: Email, key: str, subject: str, body: str) -> bool:
    if s.scalars(select(Reply).where(Reply.request_key == key)).first():
        return False
    r = Reply(request_key=key, email_id=m.id, recipient=m.sender, thread_key=m.thread_key, subject=subject, body=body, status="queued")
    s.add(r)
    s.flush()
    emit(s, "reply.requested", m.id, reply_id=str(r.id))
    return True


def reply_by_hand(s, email_id, user: str, text: str):
    """A person answers from the app. The same text is never queued twice, so a double click sends one reply."""
    m = s.get(Email, email_id, with_for_update=True)
    if not m or m.purged_at or not m.sender:
        raise Refused("This email cannot be answered")
    if not text.strip():
        raise Refused("Write a message first")
    if get_setting(s, "mode") == "shadow":
        raise Refused("Shadow run: no replies are sent. Answer from your own mailbox")
    subject = m.subject if m.subject.lower().startswith("re:") else f"Re: {m.subject}"
    if not queue_reply(s, m, f"{Reply.BY_HAND}{m.id}:{uuid.uuid5(m.id, text.strip())}", subject, text.strip()):
        return
    for t in s.scalars(select(ReviewTask).where(ReviewTask.email_id == m.id, ReviewTask.type == "email", ReviewTask.closed_at.is_(None))):
        t.closed_at, t.closed_by, t.outcome = now(), user, "replied"
    s.add(AuditLog(actor=user, action="reply", entity=f"email:{m.id}", detail={}))


def new_email(s, key: uuid.UUID, user: str, to: str, subject: str, text: str):
    """A person writes to somebody from the app. The page makes the key, so a double click sends one email."""
    to = to.strip()
    if len(to) > 254 or not ADDRESS.fullmatch(to):
        raise Refused("Enter one email address")
    if not subject.strip() or not text.strip():
        raise Refused("Write a subject and a message")
    if get_setting(s, "mode") == "shadow":
        raise Refused("Shadow run: no emails are sent. Write from your own mailbox")
    s.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(key), 0))))
    if s.get(Reply, key):
        return
    s.add(Reply(id=key, request_key=f"{Reply.BY_HAND}new:{key}", recipient=to, thread_key=f"new:{key}", subject=" ".join(subject.split()), body=text.strip(), status="queued"))
    s.add(AuditLog(actor=user, action="new_email", entity=f"reply:{key}", detail={}))
    s.flush()
    emit(s, "reply.requested", key, reply_id=str(key))


def answer_enquiry(s, po):
    m = s.get(Email, po.email_id)
    subject, body, row, by = TEXT.get(m.language or "en", TEXT["en"])
    items = {x.line_no: x for x in s.scalars(select(LineItem).where(LineItem.po_id == po.id))}
    out = []
    for r in po.simulation["lines"]:
        i, d = items[r["line_no"]], r.get("date")
        out.append(row.format(sku=i.sku, qty=f"{Decimal(r['available']).normalize():f}", want=f"{i.quantity.normalize():f}", unit=i.unit or "",
                              date=by.format(d=d) if d and len(d) == 10 else ""))
    queue_reply(s, m, f"enquiry:{po.id}", subject, body.format(lines="\n".join(out)))


# ---- people ----

def take(s, po_id, user: str, *allowed: str) -> PurchaseOrder:
    """Lock the PO and make sure nobody else has it open."""
    po = s.get(PurchaseOrder, po_id, with_for_update=True)
    if po is None:
        raise Refused("This PO does not exist")
    if po.claimed_by and po.claimed_by != user and po.claimed_at > now() - CLAIM:
        raise Refused(f"{po.claimed_by} is working on this PO")
    if po.state not in allowed:
        raise Refused(f"This PO is now '{po.state.replace('_', ' ')}'. Reload the page")
    po.claimed_by, po.claimed_at = user, now()
    return po


def claim(s, po_id, user: str) -> str:
    """Returns who holds the PO."""
    po = s.get(PurchaseOrder, po_id, with_for_update=True)
    if po is None:
        raise Refused("This PO does not exist")
    if not po.claimed_by or po.claimed_by == user or po.claimed_at <= now() - CLAIM:
        po.claimed_by, po.claimed_at = user, now()
        for t in s.scalars(select(ReviewTask).where(ReviewTask.po_id == po.id, ReviewTask.closed_at.is_(None))):
            t.assignee = user
    return po.claimed_by


def release(s, po_id, user: str):
    po = s.get(PurchaseOrder, po_id, with_for_update=True)
    if po and po.claimed_by == user:
        po.claimed_by = po.claimed_at = None


def close_tasks(s, po, user, outcome):
    for t in s.scalars(select(ReviewTask).where(ReviewTask.po_id == po.id, ReviewTask.type != "spot_check", ReviewTask.closed_at.is_(None))):
        t.closed_at, t.closed_by, t.outcome = now(), user, outcome


def set_field(s, po, line: int, name: str, value: str | None, user: str, remember: bool = False):
    if name not in (EDITABLE_LINE if line else EDITABLE_HEADER) or line < 0:
        raise Refused(f"Unknown field {name}")
    old = s.scalars(select(FieldValue).where(FieldValue.po_id == po.id, FieldValue.line_no == line, FieldValue.name == name, FieldValue.current)).first()
    value = (value or "").strip() or None
    if old:
        old.current = False
        s.flush()  # the index allows one current value
    s.add(FieldValue(po_id=po.id, line_no=line, name=name, value=value, position=old.position if old and old.value == value else None,
                     source="human", set_by=user, confidence=Decimal(1)))
    s.add(AuditLog(actor=user, action="field", entity=f"po:{po.id}", detail={"line": line, "field": name, "from": old.value if old else None, "to": value}))
    if remember and name == "sku" and old and old.value and value and old.value != value and po.customer_id and s.get(Material, value):
        s.merge(MaterialMap(customer_id=po.customer_id, customer_part=old.value, sku=value, added_by=user))


def correct(s, po_id, user: str, changes: list[dict], drop_lines: list[int] = (), remember: bool = False):
    """Save corrections and check again. Extraction is never repeated, so nothing a person typed is lost."""
    po = take(s, po_id, user, st.REVIEW, st.AWAITING)
    for c in changes:
        set_field(s, po, c["line"], c["name"], c["value"], user, remember)
    for ln in drop_lines:
        if ln <= 0:
            raise Refused("Unknown line")
        for f in s.scalars(select(FieldValue).where(FieldValue.po_id == po.id, FieldValue.line_no == ln, FieldValue.current)):
            f.current = False
        s.add(AuditLog(actor=user, action="drop_line", entity=f"po:{po.id}", detail={"line": ln}))
    if po.state == st.AWAITING:
        st.transition(s, po, st.REVIEW, user, {"reasons": ["edited"]})
    recheck(s, po, user)


def recheck(s, po, user):
    close_tasks(s, po, user, "resubmitted")
    po.run += 1
    po.approved_by, po.auto_booked = None, False
    st.transition(s, po, st.VALIDATING, user)
    emit(s, "po.validate_requested", po.email_id, po_id=str(po.id), run=po.run)


def waive(s, po_id, user: str, reasons: list[dict], note: str):
    """An approver accepts named warnings. A changed value brings the warning back."""
    po = take(s, po_id, user, st.REVIEW)
    if not note.strip():
        raise Refused("Say why the warning is acceptable")
    task = s.scalars(select(ReviewTask).where(ReviewTask.po_id == po.id, ReviewTask.closed_at.is_(None)).order_by(ReviewTask.opened_at.desc())).first()
    shown = task.reasons if task else []
    for r in reasons:
        if r["code"] not in WAIVABLE or r not in shown:
            raise Refused(f"'{r['code']}' cannot be accepted. It must be corrected")
    po.waivers = [*po.waivers, *({**r, "by": user, "note": note[:500]} for r in reasons)]
    s.add(AuditLog(actor=user, action="waive", entity=f"po:{po.id}", detail={"codes": [r["code"] for r in reasons], "note": note[:500]}))
    recheck(s, po, user)


def add_ship_to(s, po_id, user: str, code: str):
    po = take(s, po_id, user, st.REVIEW)
    v = s.scalars(select(FieldValue.value).where(FieldValue.po_id == po.id, FieldValue.name == "ship_to", FieldValue.current)).first()
    if not v or not po.customer_id or not code.strip():
        raise Refused("A customer, a ship-to and its SAP code are needed")
    if not any(squash(x.address) == squash(v) for x in s.scalars(select(ShipTo).where(ShipTo.customer_id == po.customer_id))):
        s.add(ShipTo(customer_id=po.customer_id, code=code.strip(), address=v, added_by=user))
    s.add(AuditLog(actor=user, action="add_ship_to", entity=f"customer:{po.customer_id}", detail={"code": code, "address": v}))
    recheck(s, po, user)


def approve(s, po_id, user: str, run: int):
    po = take(s, po_id, user, st.AWAITING)
    if po.run != run:
        raise Refused("This PO changed since you opened it. Reload the page")
    if get_setting(s, "mode") == "shadow" or s.get(Customer, po.customer_id).rollout == "shadow":
        raise Refused("Shadow run: this customer's orders are still keyed by hand")
    po.approved_by, po.auto_booked = user, False
    close_tasks(s, po, user, "approved")
    request_create(s, po, user)


def send_back(s, po_id, user: str, note: str):
    po = take(s, po_id, user, st.AWAITING)
    close_tasks(s, po, user, "sent_back")
    to_review(s, po, [Reason(code="sent_back", message=note[:500] or "Sent back by the approver").model_dump()], user)


def finish(s, po_id, user: str, outcome: str, note: str):
    if outcome not in (st.REJECTED, st.CANCELLED):
        raise Refused("Unknown outcome")
    if not note.strip():
        raise Refused("A reason is required")
    po = take(s, po_id, user, *((st.REVIEW, st.AWAITING, st.FAILED) if outcome == st.REJECTED else (st.REVIEW, st.AWAITING)))
    close_tasks(s, po, user, outcome)
    st.transition(s, po, outcome, user, {"note": note[:500]})


def spot_check(s, task_id, user: str, correct_: bool):
    t = s.get(ReviewTask, task_id, with_for_update=True)
    if not t or t.type != "spot_check" or t.closed_at:
        raise Refused("This check is already done")
    t.closed_at, t.closed_by, t.outcome = now(), user, "correct" if correct_ else "wrong"
    if not correct_:
        report_wrong(s, t.po_id, user, "Found by spot check")


def report_wrong(s, po_id, user: str, note: str):
    """A wrong order returns its customer to approval on every PO."""
    po = s.get(PurchaseOrder, po_id, with_for_update=True)
    if not po or po.state != st.BOOKED:
        raise Refused("Only a booked order can be reported as wrong")
    po.wrong_order = True
    c = s.get(Customer, po.customer_id, with_for_update=True)
    before = c.rollout
    if c.rollout == "auto":
        c.rollout, c.signed_off_by = "approval", None
    s.add(AuditLog(actor=user, action="wrong_order", entity=f"po:{po.id}", detail={"note": note[:500], "rollout_from": before, "rollout_to": c.rollout}))
    from ..shared.telemetry import alert
    alert("wrong_order", po_id=str(po.id))


def close_email_task(s, task_id, user: str, note: str):
    t = s.get(ReviewTask, task_id, with_for_update=True)
    if not t or t.type != "email" or t.closed_at:
        raise Refused("This task is already closed")
    t.closed_at, t.closed_by, t.outcome = now(), user, note[:500] or "done"
    s.add(AuditLog(actor=user, action="close_email_task", entity=f"email:{t.email_id}", detail={"note": note[:500]}))


def reclassify(s, email_id, user: str, category: str):
    m = s.get(Email, email_id, with_for_update=True)
    if not m or category not in ("new_po", "availability_enquiry", "status_enquiry", "po_change", "po_cancellation", "other"):
        raise Refused("Unknown email or type")
    live = s.scalars(select(PurchaseOrder.id).where(PurchaseOrder.email_id == m.id, PurchaseOrder.state.not_in((st.REJECTED, st.CANCELLED, st.FAILED)))).first()
    if live:
        raise Refused("This email already has POs. Reject or cancel them first")
    before, m.category = m.category, category
    for t in s.scalars(select(ReviewTask).where(ReviewTask.email_id == m.id, ReviewTask.type == "email", ReviewTask.closed_at.is_(None))):
        t.closed_at, t.closed_by, t.outcome = now(), user, f"now {category}"
    s.add(AuditLog(actor=user, action="reclassify", entity=f"email:{m.id}", detail={"from": before, "to": category}))
    emit(s, "email.classified", m.id, category=category, version=str(uuid.uuid4()))


HANDLERS = {"email.classified": on_classified, "email.review_required": on_email_review, "document.failed": on_document_failed,
            "po.validated": on_validated, "po.review_required": on_review, "po.simulated": on_simulated, "po.booked": on_booked,
            "po.create_unknown": on_unknown}
