"""Fixed checks. No LLM output reaches SAP without passing these."""
import functools
import itertools
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..shared.db import get_setting
from ..shared.events import Reason
from ..shared.models import (Customer, Email, FieldValue, LineItem, Material, MaterialMap, PurchaseOrder, ShipTo, now)

PUBLIC_DOMAINS = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
                  "gmx.de", "gmx.net", "web.de", "aol.com", "proton.me", "protonmail.com", "qq.com", "163.com", "mail.ru"}
# An approver may accept these after looking. Nothing else can be waved through.
WAIVABLE = {"sender_not_genuine", "new_ship_to", "unusual_quantity", "unusual_price", "past_date", "price_mismatch",
            "possible_change", "message_id_conflict", "buyer_mismatch", "short_stock", "credit_check"}
MONTHS = {m: i for i, names in enumerate(
    ["jan januar january", "feb februar february", "mar mär märz march", "apr april", "may mai", "jun juni june",
     "jul juli july", "aug august", "sep sept september", "oct okt oktober october", "nov november",
     "dec dez dezember december"], 1) for m in names.split()}
UNITS = {"EACH": "EA", "PCS": "PC", "PIECE": "PC", "PIECES": "PC", "STK": "PC", "STÜCK": "PC", "ST": "PC", "BOX": "BX",
         "BOXES": "BX", "KGS": "KG", "KILO": "KG", "LTR": "L", "METER": "M", "METRE": "M", "MTR": "M"}
SYMBOLS = {"€": "EUR", "$": None, "£": "GBP", "¥": None, "₹": "INR"}  # None: several currencies share it


def numbers(raw: str) -> set[Decimal]:
    """Every value the text could mean. '1.000' is a thousand in Germany and one in the US: both are returned."""
    t = re.sub(r"[\s'’\u00a0]|[A-Z]{3}|[€$£¥₹]", "", raw.strip())
    if not re.fullmatch(r"\d[\d.,]*", t) or t[-1] in ".,":
        return set()

    def value(thousand: str, point: str) -> Decimal | None:
        whole, _, frac = t.partition(point) if point else (t, "", "")
        if thousand and thousand in whole and not re.fullmatch(r"\d{1,3}(?:%s\d{2,3})*%s\d{3}" % ((re.escape(thousand),) * 2), whole):
            return None
        digits = whole.replace(thousand, "") if thousand else whole
        if not digits.isdigit() or (frac and not frac.isdigit()):
            return None
        return Decimal(f"{digits}.{frac or 0}")
    seps = [c for c in t if c in ".,"]
    if not seps:
        out = {value("", "")}
    elif len(set(seps)) == 2:
        out = {value(seps[0], seps[-1])} if seps.count(seps[-1]) == 1 else set()
    elif len(seps) > 1:
        out = {value(seps[0], "")}
    else:
        out = {value("", seps[0])}
        if re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", t):
            out.add(value(seps[0], ""))
    return {v for v in out if v is not None}


def dates(raw: str, order: str | None = None) -> set[date]:
    t = raw.strip().lower()

    def make(y, m, d):
        try:
            y = int(y)
            return date(y + 2000 if y < 100 else y, int(m), int(d))
        except ValueError:
            return None
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t):
        out = {make(*m.groups())}
    elif m := re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})", t):
        out = {make(m[3], m[2], m[1])}
    elif m := re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})", t):
        dmy, mdy = make(m[3], m[2], m[1]), make(m[3], m[1], m[2])
        out = {dmy} if order == "DMY" else {mdy} if order == "MDY" else {dmy, mdy}
    elif m := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?[. -]+([a-zä]+)[.,]?[ -]+(\d{2,4})", t):
        out = {make(m[3], MONTHS.get(m[2], 0), m[1])}
    elif m := re.fullmatch(r"([a-zä]+)\.? +(\d{1,2})(?:st|nd|rd|th)?,? +(\d{4})", t):
        out = {make(m[3], MONTHS.get(m[1], 0), m[2])}
    else:
        out = set()
    return {d for d in out if d}


def po_key(raw: str) -> str:
    return "".join(raw.split()).upper()


def squash(t: str) -> str:
    return "".join(c for c in t.casefold() if c.isalnum())


def customer_for(s: Session, sender: str) -> Customer | None:
    """Exact address first, then company domain. Two matches count as none."""
    sender = sender.lower()
    domain = sender.rpartition("@")[2]
    everyone = s.scalars(select(Customer)).all()
    hits = [c for c in everyone if sender in [x.lower() for x in c.senders]]
    if not hits and domain not in PUBLIC_DOMAINS:
        hits = [c for c in everyone if domain in [x.lower() for x in c.domains]]
    return hits[0] if len(hits) == 1 else None


def current_fields(s: Session, po_id) -> dict[tuple[int, str], FieldValue]:
    return {(f.line_no, f.name): f for f in s.scalars(
        select(FieldValue).where(FieldValue.po_id == po_id, FieldValue.current))}


@dataclass
class Money:
    qty: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal | None = None
    problem: tuple[str, str, str] | None = None
    proven: bool = False


def solve(qty: set, price: set, amount: set, has_amount: bool) -> Money:
    """Use the arithmetic on the page to decide which reading of each number is right."""
    if has_amount and amount and qty and price:
        fits = {(q, p, a) for q, p, a in itertools.product(qty, price, amount) if abs(q * p - a) <= Decimal("0.01") * max(1, q / 100)}
        if len(fits) == 1:
            return Money(*fits.pop(), proven=True)
        if fits:
            return Money(problem=("ambiguous_number", "quantity", "The numbers can be read in more than one way"))
        return Money(problem=("inconsistent_line", "amount", "Quantity × price does not equal the line amount"))
    for name, c in (("quantity", qty), ("price", price)):
        if len(c) > 1:
            return Money(problem=("ambiguous_number", name, "The number can be read in more than one way"))
    q, p = next(iter(qty), None), next(iter(price), None)
    return Money(q, p, q * p if q is not None and p is not None else None)


class Validation:
    def __init__(self, s: Session, po: PurchaseOrder, email: Email):
        self.s, self.po, self.email = s, po, email
        self.f = current_fields(s, po.id)
        self.reasons: list[Reason] = []
        self.verified: set[tuple[int, str]] = set()
        self.setting = functools.cache(lambda key: get_setting(s, key))

    def bad(self, code, message, field=None, line=None):
        self.reasons.append(Reason(code=code, message=message, field=field, line=line))

    def raw(self, line, name) -> str | None:
        v = self.f.get((line, name))
        return v.value.strip() if v and v.value and v.value.strip() else None

    def nums(self, line, name) -> set[Decimal]:
        fv, v = self.f.get((line, name)), self.raw(line, name)
        if v is None:
            return set()
        if fv.position and fv.position.get("cell"):  # Excel stores a number, so its meaning is certain
            try:
                d = Decimal(v)
                return {d} if d >= 0 else set()
            except InvalidOperation:
                pass
        out = numbers(v)
        if not out:
            self.bad("not_a_number", "Not a readable number", name, line)
        return out

    def run(self) -> list[Reason]:
        s, po = self.s, self.po
        kind = "enquiry" if po.kind == "enquiry" else "po"
        lines = sorted({ln for ln, _ in self.f if ln > 0})
        for name in self.setting(f"mandatory_{kind}"):
            if not self.raw(0, name):
                self.bad("missing", "Required field is missing", name)
        if not lines:
            self.bad("missing", "The order has no lines", "lines")
        for ln in lines:
            for name in self.setting(f"mandatory_{kind}_line"):
                if not self.raw(ln, name) and not (name == "delivery_date" and self.raw(0, name)):
                    self.bad("missing", "Required field is missing", name, ln)
        customer = self.check_sender()
        self.check_header(customer)
        # Read all materials in one go. While this list is held, check_line finds them in the session.
        known = s.scalars(select(Material).where(Material.sku.in_({v for ln in lines if (v := self.raw(ln, "sku"))}))).all()
        items = [self.check_line(ln, customer) for ln in lines]
        del known
        self.check_ranges(customer, [i for i in items if i.sku])
        self.check_total(items, kind)
        s.query(LineItem).filter(LineItem.po_id == po.id).delete()
        s.add_all(items)
        if kind == "po":
            self.check_new(customer)
        self.check_confidence(kind)
        waived = {(w["code"], w.get("field"), w.get("line"), w["message"]) for w in po.waivers if w["code"] in WAIVABLE}
        return [r for r in self.reasons if (r.code, r.field, r.line, r.message) not in waived]

    def check_sender(self) -> Customer | None:
        e, chosen = self.email, self.raw(0, "customer_id")
        if e.dmarc != "pass":
            self.bad("sender_not_genuine", f"Sender check result is '{e.dmarc}': the address may be faked", "sender")
        if "message_id_conflict" in e.flags:
            self.bad("message_id_conflict", "Another email with different content has the same Message-ID", "email")
        if "possible_change" in e.flags:
            self.bad("possible_change", "The email may change or cancel an earlier order", "email")
        c = self.s.get(Customer, chosen) if chosen else customer_for(self.s, e.sender)
        if c is None:
            self.bad("unknown_customer" if chosen else "unknown_sender", "The sender does not belong to a known customer", "customer_id")
        self.po.customer_id = c.id if c else None
        buyer = self.raw(0, "buyer_name")
        if c and buyer:
            words = {w for w in re.findall(r"\w{3,}", c.name.casefold())}
            if words and not words & set(re.findall(r"\w{3,}", buyer.casefold())):
                self.bad("buyer_mismatch", "The buyer named in the document is not the sender's company", "buyer_name")
        return c

    def check_header(self, c):
        po = self.po
        po.ship_to_code = po.currency = None
        if (v := self.raw(0, "ship_to")) and c:
            known = self.s.scalars(select(ShipTo).where(ShipTo.customer_id == c.id)).all()
            hit = next((k for k in known if v.strip() == k.code or squash(v) == squash(k.address)), None)
            if hit:
                po.ship_to_code = hit.code
                self.verified.add((0, "ship_to"))
            else:
                self.bad("new_ship_to", f"Ship-to is not on file for this customer. Confirm it using contact details already on file: {v[:200]}", "ship_to")
        if v := self.raw(0, "currency"):
            code = SYMBOLS.get(v, v.upper())
            if code is None:
                self.bad("ambiguous_currency", "The symbol stands for several currencies", "currency")
            elif not re.fullmatch(r"[A-Z]{3}", code) or (c and code not in c.currencies):
                self.bad("unknown_currency", "Currency is not on file for this customer", "currency")
            else:
                po.currency = code
                self.verified.add((0, "currency"))
        if (v := self.raw(0, "po_date")) and not dates(v, c.date_order if c else None):
            self.bad("bad_date", "Not a readable date", "po_date")

    def check_line(self, ln: int, c) -> LineItem:
        item = LineItem(po_id=self.po.id, line_no=ln)
        if v := self.raw(ln, "sku"):
            m = self.s.get(Material, v)
            if m is None and c and (mm := self.s.get(MaterialMap, (c.id, v))):
                m = self.s.get(Material, mm.sku)
            if m is None:
                self.bad("unknown_sku", "Item number is not in the material list", "sku", ln)
            else:
                item.sku = m.sku
                self.verified.add((ln, "sku"))
                if u := self.raw(ln, "unit"):
                    u = UNITS.get(u.upper().rstrip("."), u.upper().rstrip("."))
                    if u in {UNITS.get(x, x) for x in m.units}:
                        item.unit = next(x for x in m.units if UNITS.get(x, x) == u)
                        self.verified.add((ln, "unit"))
                    else:
                        self.bad("unknown_unit", "Unit is not used for this material", "unit", ln)
                elif self.po.kind == "enquiry" and m.units:
                    item.unit = m.units[0]
        money = solve(self.nums(ln, "quantity"), self.nums(ln, "price"), self.nums(ln, "amount"), bool(self.raw(ln, "amount")))
        if money.problem:
            code, field, msg = money.problem
            self.bad(code, msg, field, ln)
        item.quantity, item.price, item.amount = money.qty, money.price, money.amount
        if money.qty is not None and money.qty <= 0:
            self.bad("not_a_number", "Quantity must be above zero", "quantity", ln)
        if money.proven:
            self.verified |= {(ln, "quantity"), (ln, "price"), (ln, "amount")}
        at = ln if self.raw(ln, "delivery_date") else 0
        if v := self.raw(at, "delivery_date"):
            options = dates(v, c.date_order if c else None)
            if not options:
                self.bad("bad_date", "Not a readable date", "delivery_date", at or None)
            elif len(options) > 1:
                self.bad("ambiguous_date", "Day and month cannot be told apart. Write it as YYYY-MM-DD", "delivery_date", at or None)
            else:
                item.delivery_date = options.pop()
                if item.delivery_date < now().date():
                    self.bad("past_date", f"Delivery date {item.delivery_date} is in the past", "delivery_date", at or None)
        return item

    def check_ranges(self, c, items):
        """Compare each line with this customer's last 50 booked lines of the same material."""
        if not c or not items:
            return
        newest = func.row_number().over(partition_by=LineItem.sku, order_by=PurchaseOrder.created_at.desc()).label("n")
        rows = (select(LineItem.sku, LineItem.quantity, LineItem.price, newest).join(PurchaseOrder, PurchaseOrder.id == LineItem.po_id)
                .where(PurchaseOrder.customer_id == c.id, PurchaseOrder.state == "booked", LineItem.sku.in_({i.sku for i in items}),
                       PurchaseOrder.wrong_order.is_(False), PurchaseOrder.id != self.po.id).subquery())
        past = defaultdict(list)
        for sku, quantity, price in self.s.execute(select(rows.c.sku, rows.c.quantity, rows.c.price).where(rows.c.n <= 50)):
            past[sku].append((quantity, price))
        k = Decimal(str(self.setting("range_factor")))
        for item in items:
            old = past[item.sku]
            if len(old) < 3:
                continue
            for name, value, seen in (("quantity", item.quantity, [p[0] for p in old if p[0]]), ("price", item.price, [p[1] for p in old if p[1]])):
                if value is not None and seen and not min(seen) / k <= value <= max(seen) * k:
                    self.bad(f"unusual_{name}", f"{name.capitalize()} {value.normalize():f} is far from this customer's normal range", name, item.line_no)

    def check_total(self, items, kind):
        po = self.po
        po.net_amount = sum((i.amount for i in items), Decimal(0)) if items and all(i.amount is not None for i in items) else None
        po.total = None
        extra = [self.nums(0, n) or {Decimal(0)} for n in ("tax", "freight")]
        totals = self.nums(0, "total")
        if kind != "po" or po.net_amount is None or not totals:
            return
        fits = {t for t in totals for x, y in itertools.product(*extra) if abs(po.net_amount + x + y - t) <= Decimal("0.02")}
        if len(fits) == 1:
            po.total = fits.pop()
            self.verified |= {(0, "total"), (0, "tax"), (0, "freight")}
        else:
            self.bad("inconsistent_total", "Lines, tax and freight do not add up to the total", "total")

    def check_new(self, c):
        """Claim customer + PO number. The database index settles a race between two emails."""
        po, v = self.po, self.raw(0, "po_number")
        po.po_number = po.po_key = None
        self.s.flush()
        if not v:
            return
        if len(v) > 35:
            self.bad("bad_po_number", "SAP allows 35 characters", "po_number")
            return
        try:
            with self.s.begin_nested():
                po.po_number, po.po_key = v, po_key(v)
                self.s.flush()
        except IntegrityError:
            self.s.refresh(po, ["po_number", "po_key"])
            other = self.s.scalars(select(PurchaseOrder.id).where(
                PurchaseOrder.customer_id == po.customer_id, PurchaseOrder.po_key == po_key(v), PurchaseOrder.id != po.id)).first()
            self.bad("duplicate", f"This customer's PO number is already active (record {other})", "po_number")

    def check_confidence(self, kind):
        """Score = how well the page was read, lowered when nothing independent confirms the value."""
        limits = self.setting("confidence_thresholds")
        header = set(self.setting(f"mandatory_{kind}"))
        line = set(self.setting(f"mandatory_{kind}_line"))
        scores = []
        for (ln, name), fv in self.f.items():
            if fv.source == "human":
                fv.confidence = Decimal(1)
            elif fv.value and fv.position:
                read = Decimal(str(fv.position.get("read", 0)))
                fv.confidence = (read if (ln, name) in self.verified else read * Decimal("0.9")).quantize(Decimal("0.0001"))
            if name in (line if ln else header) and fv.value:
                scores.append(fv.confidence)
                if fv.confidence < Decimal(str(limits.get(name, limits["default"]))):
                    self.bad("low_confidence", "The value was not read clearly. Confirm or correct it", name, ln or None)
        self.po.confidence = min(scores, default=None)
