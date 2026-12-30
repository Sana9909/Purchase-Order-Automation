"""Inquiry service: status replies, only to the customer who owns the order."""
from sqlalchemy import select

from ..adapters.sap import SapUnavailable
from ..shared.errors import Pause
from ..shared.events import Event, Reason, emit
from ..shared.models import Email, PurchaseOrder
from ..shared.steps import run_step
from .app import App
from .classification import strip_quotes
from .rules import customer_for, po_key
from .workflow import queue_reply

OPEN = {"en": "being processed", "de": "in Bearbeitung"}
SAP_DE = {"open": "offen", "not yet processed": "noch nicht bearbeitet", "partly processed": "teilweise bearbeitet", "completed": "abgeschlossen"}
TEXT = {"en": ("Status of your order", "Hello,\n\nstatus of your order:\n\n{lines}\n\nThis message was sent automatically."),
        "de": ("Status Ihrer Bestellung", "Guten Tag,\n\nStatus Ihrer Bestellung:\n\n{lines}\n\nDiese Nachricht wurde automatisch gesendet.")}


def answer(app: App, e: Event):
    if e.data.category != "status_enquiry":
        return

    def compute():
        with app.db() as s:
            m = s.get(Email, e.email_id)
            c = customer_for(s, m.sender)
            if m.dmarc != "pass" or c is None:
                return "unverified_sender", "The sender could not be matched to a customer. Do not share order details"
            wanted = list(dict.fromkeys(n.strip() for n in app.llm.po_numbers(m.subject, strip_quotes(m.body_text)) if n.strip()))
            if not wanted:
                return "no_po_number", "The email does not name a PO number"
            lang = m.language if m.language in TEXT else "en"
            out = []
            for n in wanted[:10]:
                # Looked up within this customer only. An order of someone else looks the same as no order.
                po = s.scalars(select(PurchaseOrder).where(PurchaseOrder.customer_id == c.id, PurchaseOrder.po_key == po_key(n))
                               .order_by(PurchaseOrder.created_at.desc())).first()
                try:  # SAP is asked every time: orders can change there directly
                    if po and po.sap_order:
                        status = app.sap.status(po.sap_order)
                    else:
                        found = app.sap.find(c.id, n)
                        status = found.status if found else None
                except SapUnavailable as x:
                    raise Pause("SAP is unavailable", 60) from x
                if status == "not found" or status is None and (po is None or po.state in ("rejected", "cancelled", "failed")):
                    return "order_not_found", "No order with this PO number was found for this customer"
                text = (SAP_DE.get(status, status) if lang == "de" else status) if status else OPEN[lang]
                out.append(f"- {n}: {text}")
            return lang, out

    def apply(s, result):
        if isinstance(result[1], str):
            emit(s, "email.review_required", e.email_id, reasons=[Reason(code=result[0], message=result[1])])
            return
        subject, body = TEXT[result[0]]
        queue_reply(s, s.get(Email, e.email_id), f"status:{e.email_id}:{e.data.version or 1}", subject, body.format(lines="\n".join(result[1])))
    run_step(app.db, f"email:{e.email_id}", "answer", e.data.version or "1", compute, apply)


HANDLERS = {"email.classified": answer}
