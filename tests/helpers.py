import io
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from sqlalchemy import select

from poauto.adapters.mailbox import Item
from poauto.services import mail, worker, workflow
from poauto.shared.db import set_setting
from poauto.shared.models import BusMessage, Customer, Email, Material, MockSapOrder, Outbox, PurchaseOrder, Reply, ReviewTask, ShipTo

FUTURE = (datetime.now(timezone.utc) + timedelta(days=60)).date().isoformat()
BODY = """Hello, please find our purchase order below.

PO number: {po}
Buyer: Acme Tools
Ship to: Acme Tools, 1 Main Street, Hamburg
Currency: EUR
Delivery date: {date}
{lines}
Total: {total}
"""


def order_text(po="PO-1001", lines="BOLT-10 100 EA 2.50 250.00", total="250.00", date=FUTURE):
    return BODY.format(po=po, lines=lines, total=total, date=date)


def message(body, subject="Purchase order", sender="buyer@acme.test", message_id=None, files=(), dmarc="pass", headers=(), html=None):
    m = EmailMessage()
    if dmarc:
        m["Authentication-Results"] = f"mx.us.test; spf=pass; dkim=pass; dmarc={dmarc} header.from=acme.test"
    m["From"], m["To"], m["Subject"] = f"Buyer <{sender}>", "orders@us.test", subject
    m["Message-ID"] = message_id or f"<{abs(hash((body, subject, sender, tuple(n for n, _ in files))))}@acme.test>"
    for k, v in headers:
        m[k] = v
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype="html")
    for name, data in files:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return m.as_bytes()


def pdf(text: str) -> bytes:
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out)
    for i, line in enumerate(text.splitlines()):
        c.drawString(50, 800 - 16 * i, line)
    c.save()
    return out.getvalue()


class Kit:
    def __init__(self, app):
        self.app, self.db, self.sap, self.n = app, app.db, app.sap, 0
        with self.db.begin() as s:
            s.add_all([Customer(id="C1", name="Acme Tools GmbH", domains=["acme.test"], currencies=["EUR", "JPY"], rollout="approval"),
                       Customer(id="C2", name="Other Ltd", domains=["other.test"], currencies=["EUR"], rollout="approval"),
                       Material(sku="BOLT-10", description="Bolt", units=["EA"]), Material(sku="NUT-20", description="Nut", units=["EA", "BX"])])
            s.flush()
            s.add_all([ShipTo(customer_id="C1", code="S1", address="Acme Tools, 1 Main Street, Hamburg"),
                       ShipTo(customer_id="C2", code="S2", address="Acme Tools, 1 Main Street, Hamburg")])
        self.set(mode="live", replies_enabled=True)

    def set(self, **kw):
        with self.db.begin() as s:
            for k, v in kw.items():
                set_setting(s, k, v, "test")

    def receive(self, raw, item_id=None, settle=True):
        self.n += 1
        eid = mail.store(self.app, Item(item_id or f"item-{self.n}", raw, datetime.now(timezone.utc)))
        if settle:
            self.drain()
        return eid

    def drain(self):
        worker.drain(self.app)

    def ready(self):
        """Make delayed messages due now."""
        with self.db.begin() as s:
            s.query(BusMessage).filter(BusMessage.status == "ready").update({"available_at": datetime.now(timezone.utc)})
            s.query(Outbox).filter(Outbox.published_at.is_(None)).update({"available_at": datetime.now(timezone.utc)})

    def act(self, fn, *a, **kw):
        with self.db.begin() as s:
            out = fn(s, *a, **kw)
        self.drain()
        return out

    def approve(self, po, user="ann"):
        self.act(workflow.approve, po.id, user, po.run)
        return self.po(po.id)

    def all(self, model, *where):
        with self.db() as s:
            return s.scalars(select(model).where(*where)).all()

    def pos(self):
        with self.db() as s:
            return s.scalars(select(PurchaseOrder).order_by(PurchaseOrder.created_at, PurchaseOrder.source_key)).all()

    def po(self, id=None):
        if id is None:
            (only,) = self.pos()
            return only
        with self.db() as s:
            return s.get(PurchaseOrder, id)

    def email(self, id):
        with self.db() as s:
            return s.get(Email, id)

    def codes(self, po=None):
        with self.db() as s:
            q = select(ReviewTask).where(ReviewTask.closed_at.is_(None))
            if po is not None:
                q = q.where(ReviewTask.po_id == po.id)
            return {r["code"] for t in s.scalars(q) for r in t.reasons}

    def sap_orders(self):
        return self.all(MockSapOrder)

    def replies(self):
        return self.all(Reply)
