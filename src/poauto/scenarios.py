"""Sample emails for local use: one for each scenario of the use case brief. See docs/scenarios.md."""
import io
import logging
import threading
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

from sqlalchemy import select

from .shared.db import set_setting
from .shared.models import Customer, Material, PurchaseOrder, ShipTo, now

log = logging.getLogger(__name__)
SHIP = "Globex, 5 River Road, Leeds"


def master(s):
    """A customer on automatic booking, so that a clean order runs through without a person, and a material that SAP refuses."""
    if s.get(Customer, "100003"):
        return
    s.add_all([Customer(id="100003", name="Globex Ltd", domains=["globex.example"], currencies=["EUR"], rollout="auto", signed_off_by="local sample"),
               *(Material(sku=k, description=d, units=["EA"]) for k, d in (("BOLT-10", "Hex bolt M10"), ("NUT-20", "Hex nut M20"), ("BLOCKED-1", "Blocked for sale"))
                 if not s.get(Material, k))])
    s.flush()
    set_setting(s, "auto_create_enabled", True, "local sample")  # only this customer is on automatic booking
    s.add(ShipTo(customer_id="100003", code="200003", address=SHIP))


def pdf(text: str) -> bytes:
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out)
    for i, line in enumerate(text.split("\n")):
        c.drawString(60, 790 - 20 * i, line)
    c.save()
    return out.getvalue()


def excel(rows: list[list]) -> bytes:
    from openpyxl import Workbook
    w, out = Workbook(), io.BytesIO()
    for r in rows:
        w.active.append(r)
    w.save(out)
    return out.getvalue()


def order(po: str, lines=("BOLT-10 100 EA 2.50 250.00",), total="250.00", currency="Currency: EUR\n") -> str:
    due = (now() + timedelta(days=45)).date()
    return f"PURCHASE ORDER\nPO number: {po}\nShip to: {SHIP}\n{currency}Delivery date: {due}\n\nItem  Qty  Unit  Price  Amount\n" + "\n".join(lines) + f"\nTotal: {total}"


def emails() -> tuple[list, list]:
    """(name, subject, body, files). The second list needs PO-S101 to be booked first."""
    see = "Please see our purchase order attached."
    due = now() + timedelta(days=45)
    german = [["Bestellnummer", "PO-S103"], ["Lieferadresse", SHIP], ["Währung", "EUR"], ["Liefertermin", due.date()],
              ["Artikel", "Menge", "Einheit", "Preis", "Betrag"], ["NUT-20", 1000, "EA", 0.4, 400], ["Gesamt", 400]]
    two = order("PO-S112A") + "\n\n" + order("PO-S112B", ["NUT-20 500 EA 0.40 200.00"], "200.00")
    first = [
        ("01", "Scenario 1: Purchase order PO-S101 with attachment", see, [("PO-S101.pdf", pdf(order("PO-S101")))]),
        ("02", "Scenario 2: Purchase order PO-S102 in the email text", order("PO-S102"), []),
        ("03", "Scenario 3: Bestellung PO-S103", "Guten Tag,\n\nbitte beachten Sie unsere Bestellung im Anhang.\n\nMit freundlichen Grüßen", [("bestellung.xlsx", excel(german))]),
        ("04", "Scenario 4: Purchase order PO-S104 without currency", see, [("PO-S104.pdf", pdf(order("PO-S104", currency="")))]),
        ("05", "Scenario 5: Is this item available?", "Hello,\n\nis this item available?\nNUT-20 500 EA", []),
        ("08", "Scenario 8: Invitation to our open day", "Hello,\n\nwe would like to invite you to our open day next month.", []),
        ("09", "Scenario 9: Purchase order PO-S109", see, [("PO-S109.pdf", pdf(order("PO-S109", ["BLOCKED-1 100 EA 2.50 250.00"])))]),
        ("12", "Extra: Two orders in one file", "Please see our purchase orders attached.", [("orders.pdf", pdf(two))]),
        ("13", "Extra: Purchase order PO-S113 with every header field", see, [("PO-S113.pdf", pdf(order("PO-S113").replace(
            "Currency", f"Bill to: Globex Accounts, 7 River Road, Leeds\nPayment terms: 30 days net\nPO date: {now().date()}\nCurrency")))]),
    ]
    second = [
        ("06", "Scenario 6: Status of PO-S101 and PO-S104", "Hello,\n\nwhat is the status of PO-S101 and PO-S104?", []),
        ("07", "Scenario 7: Status of PO-S999", "Hello,\n\nwhat is the status of PO-S999?", []),
        ("11", "Extra: Purchase order PO-S101 sent twice", "Sending our purchase order again.", [("PO-S101-copy.pdf", pdf(order("PO-S101")))]),
    ]
    return first, second


def free_text() -> tuple:
    """An order in plain sentences: only a real AI model can read it."""
    due = (now() + timedelta(days=45)).date()
    return ("14", "Extra: Order PO-S114 in plain sentences", f"""Hi team,

could you please send us 100 EA of BOLT-10? We agreed on 2.50 EUR each, so 250.00 EUR in total.
Our reference for this purchase order is PO-S114. We need the goods by {due}.
They should go to {SHIP}.

Thanks,
Priya, purchasing at Globex""", [])


def scan(text: str, kind: str) -> bytes:
    """A made-up scan: grey, slightly turned and not quite sharp."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    im = Image.new("L", (1240, 1000), 244)
    ImageDraw.Draw(im).multiline_text((90, 70), text, font=ImageFont.load_default(size=28), fill=40, spacing=16)
    out = io.BytesIO()
    im.rotate(1.5, fillcolor=230).filter(ImageFilter.GaussianBlur(0.8)).save(out, kind)
    return out.getvalue()


def scans() -> list:
    """Orders in images: they need an AI that reads images, and a person approves them."""
    see = "Please see our purchase order attached."
    return [("15", "Extra: Purchase order PO-S115 as a photo", see, [("PO-S115.jpg", scan(order("PO-S115"), "JPEG"))]),
            ("16", "Extra: Purchase order PO-S116 as a scanned PDF", see, [("PO-S116.pdf", scan(order("PO-S116"), "PDF"))])]


def raw(name, subject, body, files, server="local.test") -> bytes:
    m = EmailMessage()
    m["Authentication-Results"] = f"{server}; dmarc=pass"
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "Purchasing <purchasing@globex.example>", "orders@local.test", subject, f"<scenario-{name}@globex.example>"
    m.set_content(body)
    for file, data in files:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=file)
    return m.as_bytes()


def put(inbox: Path, items: list):
    for name, *rest in items:
        path = inbox / f"scenario-{name}.eml"
        if not path.exists():
            part = path.with_suffix(".part")
            part.write_bytes(raw(name, *rest))
            part.replace(path)  # the mail service never sees half a file


def load(app, stop: threading.Event):
    with app.db.begin() as s:
        master(s)
    first, second = emails()
    put(app.mailbox.inbox, first + ([free_text()] if app.cfg.llm != "rules" else []) + (scans() if app.cfg.reader != "local" else []))

    def later():
        while not stop.is_set():
            with app.db() as s:
                if s.scalar(select(PurchaseOrder.id).where(PurchaseOrder.po_number == "PO-S101", PurchaseOrder.state == "booked")):
                    return put(app.mailbox.inbox, second)
            stop.wait(2)
    threading.Thread(target=later, daemon=True).start()
