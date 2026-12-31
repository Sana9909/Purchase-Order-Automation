"""Load test: send many POs at once and find what is slow.

    python tools/load_test.py --pos 300                       how fast the app's own code is
    python tools/load_test.py --pos 300 --realistic           with waiting times like the real AI, reader and SAP
    python tools/load_test.py --pos 300 --history 50000       with old orders already in the database

It runs every service in its own process, as in Azure, on an empty temporary database with stand-ins. It never
touches your data or a real system. It fails if an order is lost, booked twice or booked wrongly, or if a limit
given with --max-minutes or --max-page-ms is broken.
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SINGLE = ("mail", "sap_adapter", "reporting")  # as in infra/apps.tf
DOUBLE = ("classification", "attachment", "po_processing", "inquiry", "workflow")
CUSTOMERS, MATERIALS = 20, 200
REALISTIC = {"ai_seconds": 8.0, "read_seconds": 4.0, "sap_seconds": 0.8}


def settings(url: str, folder: Path):
    from poauto.shared.config import Settings
    return Settings(env="local", llm="rules", database_url=url, storage_path=str(folder / "files"), mailbox_path=str(folder / "mail"), poll_seconds=5, _env_file=None)


# ---- one service in its own process ----

class Slow:
    """Passes every call on after a wait, so that a stand-in takes as long as the real system."""

    def __init__(self, inner, seconds: float, names: set[str], one_at_a_time: bool = False):
        self._inner, self._seconds, self._names, self._lock = inner, seconds, names, threading.Lock() if one_at_a_time else None

    def __getattr__(self, name):
        fn = getattr(self._inner, name)
        if name not in self._names or not self._seconds:
            return fn

        def call(*a, **kw):
            if self._lock:
                with self._lock:
                    time.sleep(self._seconds)
                    return fn(*a, **kw)
            time.sleep(self._seconds)
            return fn(*a, **kw)
        return call


def child(service: str, url: str, folder: Path, out: Path, port: int, o):
    """Runs a service, or the API, until the parent closes the input. Then writes what it measured."""
    from sqlalchemy import event

    from poauto.services import worker
    from poauto.services.app import build
    from poauto.shared import telemetry
    from poauto.shared.models import now
    app = build(settings(url, folder))
    app.llm = Slow(app.llm, o.ai_seconds, {"classify", "extract"})
    app.reader = Slow(app.reader, o.read_seconds, {"read"})
    app.sap = Slow(app.sap, o.sap_seconds, {"find", "simulate", "create"}, one_at_a_time=True)
    telemetry.setup(service)
    sql, done, lock = defaultdict(lambda: [0, 0.0]), [], threading.Lock()

    @event.listens_for(app.db.kw["bind"], "before_cursor_execute")
    def before(conn, cur, statement, params, ctx, many):
        ctx._t = time.perf_counter()

    @event.listens_for(app.db.kw["bind"], "after_cursor_execute")
    def after(conn, cur, statement, params, ctx, many):
        took = time.perf_counter() - ctx._t
        with lock:
            x = sql[" ".join(statement.split())[:400]]
            x[0] += 1
            x[1] += took
    stop = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), stop.set()), daemon=True).start()
    if service == "api":
        import uvicorn

        from poauto.api.app import create_app
        server = uvicorn.Server(uvicorn.Config(create_app(app), host="127.0.0.1", port=port, log_config=None))
        threading.Thread(target=lambda: (stop.wait(), setattr(server, "should_exit", True)), daemon=True).start()
        server.run()
    else:
        plain = worker.handler

        def timed(app_, svc):
            run = plain(app_, svc)

            def go(e):
                waited, t = (now() - e.occurred_at).total_seconds(), time.perf_counter()
                try:
                    run(e)
                finally:
                    with lock:
                        done.append((e.type, waited, time.perf_counter() - t))
            return go
        worker.handler = timed
        worker.run(app, [service], stop)
    out.write_text(json.dumps({"service": service, "done": done, "sql": {k: v for k, v in sql.items()}}), "utf-8")


# ---- the orders ----

def orders(n: int) -> list[dict]:
    """Every fifth order has one mistake, so that review is tested too. Prices and totals are otherwise exact."""
    out = []
    for i in range(n):
        lines = [(f"MAT-{(i * 7 + k) % MATERIALS:04d}", 10 * (1 + (i + k) % 9), (1 + (i + k) % 40) * 25) for k in range(1 + i % 8)]
        out.append({"po": f"LT-{i:06d}", "customer": i % CUSTOMERS, "lines": lines, "wrong": i % 5 == 4, "form": ("pdf", "csv", "body")[i % 3]})
    return out


def write_mail(folder: Path, rows: list[dict]):
    import io

    from reportlab.pdfgen import canvas

    from poauto.shared.models import now
    due = (now() + timedelta(days=45)).date()
    folder.mkdir(parents=True, exist_ok=True)
    for o in rows:
        net = sum(q * c for _, q, c in o["lines"])
        total = f"{(net + (100_000 if o['wrong'] else 0)) / 100:.2f}"
        items = [(sku, q, f"{c / 100:.2f}", f"{q * c / 100:.2f}") for sku, q, c in o["lines"]]
        head = [("PO number", o["po"]), ("Ship to", f"Load Customer {o['customer']}, 1 Main Street, Hamburg"), ("Currency", "EUR"), ("Delivery date", due)]
        text = "\n".join(["PURCHASE ORDER", *(f"{k}: {v}" for k, v in head), "", *(f"{s} {q} EA {p} {a}" for s, q, p, a in items), f"Total: {total}"])
        m = EmailMessage()
        m["Authentication-Results"] = "load.test; dmarc=pass"
        m["From"], m["To"] = f"Purchasing <buyer@customer{o['customer']}.example>", "orders@load.test"
        m["Subject"], m["Message-ID"] = f"Purchase order {o['po']}", f"<{o['po']}@load.example>"
        m.set_content(text if o["form"] == "body" else "Please see our purchase order attached.")
        data = None
        if o["form"] == "pdf":
            buf = io.BytesIO()
            c = canvas.Canvas(buf)
            for i, line in enumerate(text.split("\n")):
                c.drawString(60, 790 - 20 * i, line)
            c.save()
            data = buf.getvalue()
        elif o["form"] == "csv":
            data = "\n".join([*(f"{k};{v}" for k, v in head), "Item;Qty;Unit;Price;Amount", *(";".join(map(str, (s, q, "EA", p, a))) for s, q, p, a in items), f"Total;{total}"]).encode()
        if data:
            m.add_attachment(data, maintype="application", subtype="octet-stream", filename=f"{o['po']}.{o['form']}")
        part = folder / f"{o['po']}.part"
        part.write_bytes(m.as_bytes())
        part.rename(folder / f"{o['po']}.eml")  # the mail service never sees half a file


def master(db):
    from poauto.shared.db import set_setting
    from poauto.shared.models import Customer, Material, ShipTo
    with db.begin() as s:
        s.add_all([Customer(id=f"L{i}", name=f"Load Customer {i}", domains=[f"customer{i}.example"], currencies=["EUR"], rollout="approval") for i in range(CUSTOMERS)])
        s.add_all([Material(sku=f"MAT-{i:04d}", description="Load item", units=["EA"]) for i in range(MATERIALS)])
        s.flush()
        s.add_all([ShipTo(customer_id=f"L{i}", code=f"S{i}", address=f"Load Customer {i}, 1 Main Street, Hamburg") for i in range(CUSTOMERS)])
        set_setting(s, "mode", "live", "load")


def history(db, n: int):
    """Booked orders of the past year, with everything the app keeps about each."""
    from sqlalchemy import text
    at = "now() - (g % 365) * interval '1 day' - interval '1 hour'"
    eid, pid = "md5('e' || g)::uuid", "md5('p' || g)::uuid"
    every = f"FROM generate_series(1, {n}) g"
    with db.begin() as s:
        for q in (
            f"""INSERT INTO emails (id, item_id, content_hash, thread_key, sender, sender_name, subject, body_text, dmarc, auto_generated, flags, category, storage_prefix, correlation_id, received_at, created_at)
                SELECT {eid}, 'old-' || g, md5('h' || g), 'old-' || g, 'buyer@customer' || g % {CUSTOMERS} || '.example', '', 'Purchase order OLD-' || g, repeat('Please see our order. ', 20), 'pass', false, '[]', 'new_po', 'old/' || g, 'old-' || g, {at}, {at} {every}""",
            f"""INSERT INTO purchase_orders (id, email_id, source_key, kind, state, run, customer_id, po_number, po_key, currency, net_amount, total, confidence, simulation, waivers, create_attempt, auto_booked, approved_by, sap_order, wrong_order, fields_total, fields_right, created_at, finished_at)
                SELECT {pid}, {eid}, '1', 'po', 'booked', 1, 'L' || g % {CUSTOMERS}, 'OLD-' || g, 'OLD' || g, 'EUR', 100, 100, 1, '{{"lines": [], "net_amount": "100", "credit_ok": true}}', '[]', 1, false, 'old', '9' || g, false, 20, 20, {at}, {at} + interval '20 minutes' {every}""",
            f"""INSERT INTO po_line_items (id, po_id, line_no, sku, quantity, unit, price, amount)
                SELECT gen_random_uuid(), {pid}, k, 'MAT-' || lpad(((g * 7 + k) % {MATERIALS})::text, 4, '0'), 10 * (1 + (g / {MATERIALS} + k) % 9), 'EA', (1 + (g / {MATERIALS} + k) % 40) * 0.25, 1 {every}, generate_series(1, 4) k""",
            f"""INSERT INTO field_values (id, po_id, line_no, name, value, confidence, source, set_by, current, created_at)
                SELECT gen_random_uuid(), {pid}, k, f, 'x', 1, 'ai', 'old', true, {at} {every}, generate_series(0, 4) k, unnest(CASE WHEN k = 0 THEN ARRAY['po_number','ship_to','currency','total'] ELSE ARRAY['sku','quantity','unit','price'] END) f""",
            f"""INSERT INTO review_tasks (id, po_id, email_id, type, reasons, opened_at, closed_at, closed_by, outcome)
                SELECT gen_random_uuid(), {pid}, {eid}, 'approval', '[]', {at}, {at} + interval '10 minutes', 'old', 'approved' {every}""",
            f"""INSERT INTO sap_calls (id, request_key, po_id, operation, request, outcome, created_at, ended_at)
                SELECT gen_random_uuid(), 'old-' || g || o, {pid}, o, '{{}}', 'ok', {at}, {at} {every}, unnest(ARRAY['simulate','create']) o""",
            f"""INSERT INTO step_runs (id, entity, step, input_version, attempt, status, started_at, ended_at)
                SELECT gen_random_uuid(), CASE WHEN x IN ('validate','simulate') THEN 'po:' || {pid} ELSE 'email:' || {eid} END, x, '1', 1, 'done', {at}, {at} {every}, unnest(ARRAY['classify','read','extract','validate','simulate']) x""",
            f"""INSERT INTO audit_log (at, actor, action, entity, detail)
                SELECT {at}, 'old', 'state', 'po:' || {pid}, '{{"from": "a", "to": "b"}}' {every}, generate_series(1, 6)""",
            f"""INSERT INTO outbox (id, event, available_at, published_at) SELECT gen_random_uuid(), '{{"type": "old"}}', {at}, {at} {every}, generate_series(1, 10)""",
        ):
            s.execute(text("SET LOCAL statement_timeout = 0"))
            s.execute(text(q))
    with db.kw["bind"].connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.execute(text("SET statement_timeout = 0"))
        c.execute(text("VACUUM ANALYZE"))


# ---- the run ----

class Pages(threading.Thread):
    """A person's browser during the load: opens the main pages again and again, and keeps the times."""
    PATHS = ("/dashboard", "/tasks", "/pos?page=1&q=", "/pos?page=1&q=LT-00001", "/emails?page=1&q=", "/reports?days=365", "/admin")

    def __init__(self, base: str, headers: dict):
        super().__init__(daemon=True)
        self.base, self.headers, self.times, self.errors, self.stop = base, headers, defaultdict(list), [], threading.Event()

    def run(self):
        import httpx
        with httpx.Client(headers=self.headers, timeout=60) as c:
            while not self.stop.is_set():
                for p in self.PATHS:
                    t = time.perf_counter()
                    try:
                        r = c.get(f"{self.base}/api{p}")
                        if r.status_code != 200:
                            self.errors.append(f"{p}: {r.status_code}")
                    except httpx.HTTPError as e:
                        self.errors.append(f"{p}: {type(e).__name__}")
                    self.times[p].append(time.perf_counter() - t)
                self.stop.wait(0.5)


def p95(xs):
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * 0.95))]


def wait_until(what: str, count, total: int, limit: float, procs) -> float:
    start = shown = time.monotonic()
    while (n := count()) < total:
        if dead := [k for k, p in procs.items() if p.poll() is not None]:
            raise SystemExit(f"stopped by itself: {', '.join(dead)}")
        if time.monotonic() - start > limit:
            raise SystemExit(f"{what}: only {n} of {total} after {limit:.0f} s")
        if time.monotonic() - shown > 10:
            shown = time.monotonic()
            print(f"  {what}: {n} of {total}", flush=True)
        time.sleep(0.25)
    return time.monotonic() - start


def verify(db, rows: list[dict]) -> list[str]:
    """Speed is worth nothing if an order is lost, doubled or changed on the way."""
    from decimal import Decimal

    from sqlalchemy import func, select

    from poauto.shared.models import DeadLetter, MockSapOrder, PurchaseOrder, ReviewTask
    bad, good = [], {o["po"]: o for o in rows if not o["wrong"]}
    with db() as s:
        seen = [r.po_number for r in s.scalars(select(PurchaseOrder).where(PurchaseOrder.po_number.like("LT-%")))]
        if sorted(seen) != sorted(o["po"] for o in rows):
            bad.append(f"{len(seen)} orders in the app, {len(rows)} sent")
        booked = s.scalars(select(MockSapOrder)).all()
        if sorted(b.reference for b in booked) != sorted(good):
            bad.append(f"{len(booked)} orders in SAP, {len(good)} expected")
            for po, why in s.execute(select(PurchaseOrder.po_number, ReviewTask.reasons).join(ReviewTask, ReviewTask.po_id == PurchaseOrder.id).where(
                    PurchaseOrder.po_number.in_(set(good) - {b.reference for b in booked}), ReviewTask.closed_at.is_(None)).limit(5)):
                bad.append(f"{po} was held: {', '.join(r['code'] for r in why)}")
        for b in booked:
            o = good.get(b.reference)
            want = [(sku, Decimal(q), Decimal(c) / 100) for sku, q, c in o["lines"]] if o else None
            if want is None or b.customer_id != f"L{o['customer']}" or [(x["sku"], Decimal(x["quantity"]), Decimal(x["price"])) for x in b.data["lines"]] != want:
                bad.append(f"{b.reference} is wrong in SAP")
        if n := s.scalar(select(func.count()).select_from(DeadLetter)):
            bad.append(f"{n} messages could not be processed")
    return bad


def report(parts: list[dict], seconds: float, pages: Pages, top: int):
    from poauto.shared.config import Settings
    print("\nService         Handled   Per second   Busy   Work, median   Work, 95%   Waited, 95%")
    by = defaultdict(list)
    for p in parts:
        by[p["service"]] += p["done"]
    copies = {s: sum(p["service"] == s for p in parts) for s in by}
    for svc, done in sorted(by.items(), key=lambda x: -sum(d[2] for d in x[1])):
        if not done:
            continue
        work = [d[2] for d in done]
        threads = copies[svc] * (1 if svc == "sap_adapter" else Settings.model_fields["concurrency"].default)
        print(f"{svc:<15}{len(done):>8}{len(done) / seconds:>13.1f}{sum(work) / threads / seconds:>7.0%}{statistics.median(work) * 1000:>12.0f} ms{p95(work) * 1000:>9.0f} ms{p95([d[1] for d in done]):>12.1f} s")
    print("\nPage                         Median       95%")
    for p, xs in pages.times.items():
        print(f"{p:<25}{statistics.median(xs) * 1000:>8.0f} ms{p95(xs) * 1000:>7.0f} ms")
    sql = defaultdict(lambda: [0, 0.0])
    for p in parts:
        for q, (n, t) in p["sql"].items():
            sql[(p["service"], q)][0] += n
            sql[(p["service"], q)][1] += t
    print(f"\nDatabase statements that took the most time in all\n{'Total':>9}{'Calls':>8}{'Each':>10}")
    for (svc, q), (n, t) in sorted(sql.items(), key=lambda x: -x[1][1])[:top]:
        print(f"{t:>7.1f} s{n:>8}{t / n * 1000:>7.1f} ms  {svc}: {q[:150]}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pos", type=int, default=300)
    p.add_argument("--history", type=int, default=0, help="old orders to put in the database first")
    p.add_argument("--realistic", action="store_true", help=f"use typical waiting times: {REALISTIC}")
    for k in REALISTIC:
        p.add_argument("--" + k.replace("_", "-"), type=float, default=None, help="wait for each call")
    p.add_argument("--max-minutes", type=float, help="fail if reading and checking, or booking, takes longer")
    p.add_argument("--max-page-ms", type=float, help="fail if 95%% of page loads are not within this time")
    p.add_argument("--limit-seconds", type=float, default=1800, help="give up after this time")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--port", type=int, default=8041)
    p.add_argument("--child", nargs=4, help=argparse.SUPPRESS)
    o = p.parse_args()
    for k, v in REALISTIC.items():
        if getattr(o, k) is None:
            setattr(o, k, v if o.realistic else 0.0)
    if o.child:
        service, url, folder, out = o.child
        return child(service, url, Path(folder), Path(out), o.port, o)

    import httpx
    import pgserver
    from sqlalchemy import func, select, text

    from poauto.cli import migrate
    from poauto.dev import in_database
    from poauto.shared.db import make_db
    from poauto.shared.models import PurchaseOrder
    os.chdir(ROOT)
    with tempfile.TemporaryDirectory(prefix="poauto-load-", ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        server, procs, log = pgserver.get_server(folder / "db"), {}, open(folder / "log.txt", "w", encoding="utf-8")
        db = None
        try:
            server.psql("CREATE DATABASE load")
            url = in_database(server.get_uri(), "load")
            db = make_db(settings(url, folder))
            migrate(db.kw["bind"])
            master(db)
            if o.history:
                print(f"Adding {o.history} old orders", flush=True)
                history(db, o.history)
            rows = orders(o.pos)
            names = [(s, 1) for s in (*SINGLE, "api")] + [(s, c) for s in DOUBLE for c in (1, 2)]
            waits = [x for k in REALISTIC for x in ("--" + k.replace("_", "-"), str(getattr(o, k)))]
            for s, c in names:
                procs[f"{s}-{c}"] = subprocess.Popen([sys.executable, __file__, "--child", s, url, str(folder), str(folder / f"{s}-{c}.json"), "--port", str(o.port), *waits],
                                                     stdin=subprocess.PIPE, stdout=log, stderr=log)
            base = f"http://127.0.0.1:{o.port}"
            for _ in range(240):
                try:
                    token = httpx.post(f"{base}/api/dev/login", json={"name": "Load", "roles": ["approver", "admin"]}).json()["token"]
                    break
                except httpx.HTTPError:
                    time.sleep(0.5)
            else:
                raise SystemExit("The API did not start")
            headers = {"authorization": f"Bearer {token}"}
            pages = Pages(base, headers)
            pages.start()

            def in_state(*states):
                def count():
                    with db() as s:
                        return s.scalar(select(func.count()).select_from(PurchaseOrder).where(PurchaseOrder.state.in_(states), PurchaseOrder.po_number.like("LT-%")))
                return count
            print(f"Sending {o.pos} orders at once", flush=True)
            begin = time.monotonic()
            write_mail(folder / "mail" / "inbox", rows)
            read = wait_until("read and checked", in_state("awaiting_approval", "needs_review"), o.pos, o.limit_seconds, procs)
            with db() as s:
                todo = s.execute(select(PurchaseOrder.id, PurchaseOrder.run).where(PurchaseOrder.state == "awaiting_approval")).all()
            t, slow = time.monotonic(), []
            with httpx.Client(headers=headers, timeout=60) as c:
                for pid, run in todo:
                    a = time.perf_counter()
                    c.post(f"{base}/api/pos/{pid}/approve", json={"run": run}).raise_for_status()
                    slow.append(time.perf_counter() - a)
            wait_until("booked", in_state("booked"), len(todo), o.limit_seconds, procs)
            book, seconds = time.monotonic() - t, time.monotonic() - begin
            pages.stop.set()
            pages.join(60)
            with db() as s:
                size = s.scalar(text("SELECT pg_size_pretty(pg_database_size('load'))"))
            for x in procs.values():
                x.stdin.close()
            for x in procs.values():
                x.wait(100)
            report([json.loads((folder / f"{k}.json").read_text("utf-8")) for k in procs], seconds, pages, o.top)
            print(f"\nRead and checked: {o.pos} orders in {read:.0f} s = {o.pos / read * 3600:,.0f} an hour")
            print(f"Booked after approval: {len(todo)} orders in {book:.0f} s = {len(todo) / book * 3600:,.0f} an hour")
            print(f"One approval: {statistics.median(slow) * 1000:.0f} ms, 95% within {p95(slow) * 1000:.0f} ms. Database size: {size}")
            bad = verify(db, rows) + [f"page error {e}" for e in sorted(set(pages.errors))]
            if o.max_minutes and max(read, book) > o.max_minutes * 60:
                bad.append(f"slower than {o.max_minutes:g} minutes")
            if o.max_page_ms:
                bad += [f"{k} took {p95(v) * 1000:.0f} ms" for k, v in pages.times.items() if p95(v) * 1000 > o.max_page_ms]
            print("\nEvery order arrived once, correct and complete." if not bad else "\nFAILED\n- " + "\n- ".join(bad))
            return 1 if bad else 0
        except BaseException:
            log.flush()
            print((folder / "log.txt").read_text("utf-8", "replace")[-3000:], file=sys.stderr)
            raise
        finally:
            for x in procs.values():
                if x.poll() is None:
                    x.kill()
                    x.wait(10)
            if db:
                db.kw["bind"].dispose()
            log.close()
            server.cleanup()


if __name__ == "__main__":
    sys.exit(main())
