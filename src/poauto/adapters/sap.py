"""SAP behind four operations: simulate, create, find by customer PO number, get status."""
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

import httpx
from sqlalchemy import func, select

from ..shared.models import MockSapOrder


class SapUnavailable(Exception):
    """The request certainly never reached SAP."""


class SapUnclear(Exception):
    """SAP may have done the work. A create must never be sent again on this."""


class SapRejected(Exception):
    """SAP answered no."""


@dataclass
class OrderLine:
    line_no: int
    sku: str
    quantity: Decimal
    unit: str
    price: Decimal | None = None
    delivery_date: date | None = None


@dataclass
class SalesOrder:
    customer_id: str
    reference: str
    currency: str | None
    ship_to_code: str | None
    lines: list[OrderLine] = field(default_factory=list)

    def as_dict(self) -> dict:
        import json
        return json.loads(json.dumps(asdict(self), default=str))


@dataclass
class Simulated:
    net_amount: Decimal | None
    currency: str | None
    credit_ok: bool
    lines: list[dict]  # line_no, available (quantity), date, net


@dataclass
class Found:
    sap_order: str
    net_amount: Decimal | None
    status: str
    lines: list[dict]


class SapPort(Protocol):
    def simulate(self, o: SalesOrder) -> Simulated: ...
    def create(self, o: SalesOrder, correlation: str) -> str: ...
    def find(self, customer_id: str, reference: str) -> Found | None: ...
    def status(self, sap_order: str) -> str: ...


def norm_ref(ref: str) -> str:
    return "".join(ref.split()).upper()


class MockSap:
    """Behaves like SAP for tests and local use, including its failures. Set .fault to inject one."""

    def __init__(self, db):
        self.db = db
        self.fault: str | None = None
        self.prices: dict[str, Decimal] = {}
        self.stock: dict[str, Decimal] = {}
        self.creates = 0

    def _up(self):
        if self.fault == "down":
            raise SapUnavailable("mock is down")

    def simulate(self, o):
        self._up()
        if self.fault == "reject_simulate":
            raise SapRejected("Material is blocked for sale")
        if bad := next((x.sku for x in o.lines if x.sku.startswith("BLOCKED")), None):
            raise SapRejected(f"Material {bad} is blocked for sale")
        out, net = [], Decimal(0)
        for ln in o.lines:
            price = self.prices.get(ln.sku, ln.price if ln.price is not None else Decimal(1))
            stock = self.stock.get(ln.sku, Decimal(1_000_000))
            net += price * ln.quantity
            out.append({"line_no": ln.line_no, "available": str(min(stock, ln.quantity)),
                        "date": str(ln.delivery_date or date.today()), "net": str(price * ln.quantity)})
        return Simulated(net, o.currency, self.fault != "credit", out)

    def _save(self, o) -> str:
        with self.db.begin() as s:
            row = MockSapOrder(customer_id=o.customer_id, reference=o.reference, data=o.as_dict())
            s.add(row)
            s.flush()
            return f"45{row.number:08d}"

    def create(self, o, correlation):
        self._up()
        self.creates += 1
        if self.fault == "reject":
            raise SapRejected("Customer is blocked")
        if self.fault == "timeout_unsaved":
            raise SapUnclear("timeout")
        number = self._save(o)
        if self.fault == "timeout_saved":
            raise SapUnclear("timeout")
        return number

    def find(self, customer_id, reference):
        self._up()
        with self.db() as s:
            r = s.scalars(select(MockSapOrder).where(
                MockSapOrder.customer_id == customer_id,
                func.upper(func.regexp_replace(MockSapOrder.reference, r"\s", "", "g")) == norm_ref(reference))).first()
        if r is None:
            return None
        lines = r.data["lines"]
        net = sum((Decimal(x["quantity"]) * Decimal(x["price"] or 0) for x in lines), Decimal(0))
        return Found(f"45{r.number:08d}", net, r.status, lines)

    def status(self, sap_order):
        self._up()
        with self.db() as s:
            r = s.get(MockSapOrder, int(sap_order[2:]))
            return r.status if r else "not found"


def odata_day(v: str | None) -> str:
    """'/Date(1798588800000)/' to '2026-12-30'."""
    ms = "".join(c for c in (v or "").split("+")[0] if c.isdigit() or c == "-")
    return (date(1970, 1, 1) + timedelta(milliseconds=int(ms))).isoformat() if ms else ""


ZERO_DECIMAL = {"JPY", "KRW", "VND", "CLP", "ISK"}


class S4Hana:
    """OData V2 sales order services. Confirm field use against the client's sandbox before go-live."""
    ORDER = "/sap/opu/odata/sap/API_SALES_ORDER_SRV"
    SIM = "/sap/opu/odata/sap/API_SALES_ORDER_SIMULATION_SRV"
    STATUS = {"A": "not yet processed", "B": "partly processed", "C": "completed", "": "open"}

    def __init__(self, cfg, transport=None):
        self.cfg = cfg
        self.http = httpx.Client(base_url=cfg.sap_base_url, auth=(cfg.sap_user, cfg.sap_password),
                                 timeout=httpx.Timeout(cfg.sap_timeout_seconds, connect=10),
                                 headers={"Accept": "application/json"}, transport=transport)
        self.lock, self.last = threading.Lock(), 0.0

    def _call(self, method: str, url: str, **kw) -> dict:
        with self.lock:  # one call at a time, no faster than the SAP team agreed
            wait = self.last + self.cfg.sap_min_interval_seconds - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                r = self.http.request(method, url, **kw)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
                raise SapUnavailable(type(e).__name__) from e
            except httpx.TransportError as e:
                raise SapUnclear(type(e).__name__) from e
            finally:
                self.last = time.monotonic()
        # A gateway can answer 503 after passing a create on, so for a POST that is unclear, not "not sent".
        if r.status_code in (401, 403, 429) or (r.status_code == 503 and method == "GET"):
            raise SapUnavailable(f"HTTP {r.status_code}")
        if r.status_code >= 500 or r.is_redirect:
            raise SapUnclear(f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise SapRejected(self._message(r))
        self._token = r.headers.get("x-csrf-token", "")
        try:
            return r.json().get("d", {}) if r.content else {}
        except ValueError as e:
            raise SapUnclear("answer is not JSON") from e

    @staticmethod
    def _message(r) -> str:
        try:
            return str(r.json()["error"]["message"]["value"])[:500]
        except Exception:
            return f"HTTP {r.status_code}"

    def _post(self, service: str, entity: str, body: dict, correlation: str = "") -> dict:
        try:  # nothing is sent until the token is held, so a failure here is never unclear
            self._call("GET", f"{service}/", headers={"X-CSRF-Token": "Fetch"})
        except SapUnclear as e:
            raise SapUnavailable("no CSRF token") from e
        return self._call("POST", f"{service}/{entity}", json=body,
                          headers={"X-CSRF-Token": self._token, "X-CorrelationID": correlation})

    def _body(self, o: SalesOrder) -> dict:
        def day(d):
            import calendar
            return f"/Date({calendar.timegm(d.timetuple()) * 1000})/"
        items = []
        for ln in o.lines:
            item = {"SalesOrderItem": str(ln.line_no * 10), "Material": ln.sku, "RequestedQuantity": str(ln.quantity),
                    "RequestedQuantityUnit": ln.unit}
            items.append(item)
        body = {"SalesOrderType": self.cfg.sap_order_type, "SalesOrganization": self.cfg.sap_sales_org,
                "DistributionChannel": self.cfg.sap_channel, "OrganizationDivision": self.cfg.sap_division,
                "SoldToParty": o.customer_id, "PurchaseOrderByCustomer": o.reference, "to_Item": items}
        if o.currency:
            body["TransactionCurrency"] = o.currency
        dates = [ln.delivery_date for ln in o.lines if ln.delivery_date]
        if dates:
            body["RequestedDeliveryDate"] = day(min(dates))
        if len(set(dates)) > 1:  # each line keeps its own date
            for item, ln in zip(items, o.lines, strict=True):
                item["to_ScheduleLine"] = [{"RequestedDeliveryDate": day(ln.delivery_date or min(dates)),
                                            "ScheduleLineOrderQuantity": str(ln.quantity)}]
        if o.ship_to_code:
            body["to_Partner"] = [{"PartnerFunction": "SH", "Customer": o.ship_to_code}]
        return body

    def _money(self, v, currency) -> Decimal | None:
        if v in (None, ""):
            return None
        d = Decimal(str(v))
        return d / 100 if self.cfg.sap_zero_decimal_fix and currency in ZERO_DECIMAL else d

    def simulate(self, o):
        body = self._body(o)
        body["to_Pricing"], body["to_Credit"] = {}, {}
        for i in body["to_Item"]:
            i.setdefault("to_ScheduleLine", [])
            i["to_PricingElement"] = []
        d = self._post(self.SIM, "A_SalesOrderSimulation", body)
        lines, net = [], Decimal(0)
        for i in d.get("to_Item", {}).get("results", []):
            sched = i.get("to_ScheduleLine", {}).get("results", [])
            amount = self._money(i.get("NetAmount"), o.currency)
            net += amount or 0
            lines.append({"line_no": int(i["SalesOrderItem"]) // 10, "net": str(amount),
                          "available": str(sum((Decimal(x.get("ConfdOrderQtyByMatlAvailCheck") or 0) for x in sched), Decimal(0))),
                          "date": odata_day((sched or [{}])[-1].get("ConfirmedDeliveryDate"))})
        total = self._money((d.get("to_Pricing") or {}).get("TotalNetAmount"), o.currency)
        credit = (d.get("to_Credit") or {}).get("TotalCreditCheckStatus", "")
        return Simulated(total if total is not None else net, o.currency, credit not in ("B", "C"), lines)

    def create(self, o, correlation):
        number = self._post(self.ORDER, "A_SalesOrder", self._body(o), correlation).get("SalesOrder")
        if not number:
            raise SapUnclear("no order number in the answer")
        return number

    def find(self, customer_id, reference):
        def q(v):
            return v.replace("'", "''")
        refs = {reference, reference.strip(), norm_ref(reference), reference.upper(), reference.lower()}
        either = " or ".join(f"PurchaseOrderByCustomer eq '{q(r)}'" for r in sorted(refs))
        try:
            d = self._call("GET", f"{self.ORDER}/A_SalesOrder", params={
                "$filter": f"SoldToParty eq '{q(customer_id)}' and ({either})", "$expand": "to_Item", "$top": "1", "$format": "json"})
        except SapUnclear as e:  # reading twice is harmless
            raise SapUnavailable(str(e)) from e
        if not d.get("results"):
            return None
        r = d["results"][0]
        return Found(r["SalesOrder"], self._money(r.get("TotalNetAmount"), r.get("TransactionCurrency")),
                     self.STATUS.get(r.get("OverallSDProcessStatus", ""), "open"),
                     [{"sku": i["Material"], "quantity": i["RequestedQuantity"]} for i in r.get("to_Item", {}).get("results", [])])

    def status(self, sap_order):
        if not sap_order.isalnum():
            raise ValueError("bad order number")
        try:
            d = self._call("GET", f"{self.ORDER}/A_SalesOrder('{sap_order}')", params={"$format": "json"})
        except SapUnclear as e:
            raise SapUnavailable(str(e)) from e
        except SapRejected:
            return "not found"
        return self.STATUS.get(d.get("OverallSDProcessStatus", ""), "open")
