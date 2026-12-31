"""Run everything on one computer: embedded PostgreSQL, stand-ins, sample master data and sample emails."""
import csv
import io
import subprocess
import threading
import time
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

from sqlalchemy import make_url, text

from .cli import import_master, migrate
from .scenarios import load as load_scenarios
from .services.app import build
from .shared import telemetry
from .shared.config import Settings
from .shared.db import set_setting
from .shared.events import SERVICES
from .shared.models import AppSetting, Customer, now


def sample_mail(folder: Path):
    from reportlab.pdfgen import canvas
    due = (now() + timedelta(days=45)).date()

    def text(po, lines, total, ship="Acme Tools, 1 Main Street, Hamburg"):
        return f"PURCHASE ORDER\nPO number: {po}\nBuyer: Acme Tools\nShip to: {ship}\nCurrency: EUR\nDelivery date: {due}\n\nItem  Qty  Unit  Price  Amount\n" + "\n".join(lines) + f"\nTotal: {total}"

    def pdf(t):
        out = io.BytesIO()
        c = canvas.Canvas(out)
        c.setFont("Helvetica", 12)
        for i, line in enumerate(t.split("\n")):
            c.drawString(60, 770 - 24 * i, line)
        c.save()
        return out.getvalue()

    def mail(n, subject, body, files=(), dmarc="pass", sender="purchasing@acme.example"):
        path = folder / f"sample-{n}.eml"
        if path.exists():
            return
        m = EmailMessage()
        m["Authentication-Results"] = f"local.test; dmarc={dmarc}"
        m["From"], m["To"], m["Subject"], m["Message-ID"] = f"Purchasing <{sender}>", "orders@local.test", subject, f"<sample-{n}@acme.example>"
        m.set_content(body)
        for name, data in files:
            m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
        path.write_bytes(m.as_bytes())
    ok = ["BOLT-10 400 EA 2.50 1000.00", "NUT-20 1000 EA 0.40 400.00"]
    mail(1, "Purchase order PO-7001", "Please see our purchase order attached.", [("PO-7001.pdf", pdf(text("PO-7001", ok, "1400.00")))])
    mail(2, "Purchase order PO-7002", "Please see our purchase order attached.", [("PO-7002.pdf", pdf(text("PO-7002", ["BOLT-10 1000 EA 2.50 250.00", "ACM-55 20 EA 9.00 180.00"], "430.00")))])
    mail(3, "Purchase order PO-7003, urgent", "New delivery address, please ship today.", [("PO-7003.pdf", pdf(text("PO-7003", ok, "1400.00", "9 Dock Road, Rotterdam")))], "fail")
    mail(4, "Availability", "Is this item available?\nNUT-20 500 EA")
    mail(5, "Bestellung", "Bitte beachten Sie unsere Bestellung im Anhang.", [("bestellung.csv", f"Bestellnummer;DE-88\nLieferadresse;Acme Tools, 1 Main Street, Hamburg\nWährung;EUR\nLiefertermin;{due:%d.%m.%Y}\n"
         "Artikel;Menge;Einheit;Preis;Betrag\nBOLT-10;1.000;EA;2,50;2.500,00\nGesamt;2.500,00\n".encode())])
    mail(6, "Please cancel PO-6990", "We have to cancel our order PO-6990.")
    mail(7, "Purchase order scan", "Purchase order attached.", [("scan.pdf", b"%PDF-1.4 damaged")])


def sample_master(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    files = {"customers.csv": [["id", "name", "domains", "senders", "currencies", "date_order"], ["100001", "Acme Tools GmbH", "acme.example", "", "EUR", "DMY"], ["100002", "Northwind Ltd", "northwind.example", "", "GBP|EUR", "DMY"]],
             "ship_tos.csv": [["customer_id", "code", "address"], ["100001", "200001", "Acme Tools, 1 Main Street, Hamburg"]],
             "materials.csv": [["sku", "description", "units"], ["BOLT-10", "Hex bolt M10", "EA"], ["NUT-20", "Hex nut M20", "EA|BX"], ["WASHER-5", "Washer M5", "EA"]],
             "material_map.csv": [["customer_id", "customer_part", "sku"]]}
    for name, rows in files.items():
        with open(folder / name, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)


def in_database(uri: str, name: str) -> str:
    """The same server, another database. On Linux and Mac the address ends in a folder, so it cannot be cut at the last slash."""
    return make_url(uri).set(drivername="postgresql+psycopg", database=name).render_as_string(hide_password=False)


def local_database(folder: Path, cleanup: str | None = "stop", seconds: float = 120):
    """After a hard stop PostgreSQL recovers first, for about 40 seconds. pgserver gives up after 10."""
    import pgserver
    from pgserver.postgres_server import PostgresServer
    folder, until = folder.resolve(), time.monotonic() + seconds
    while True:
        try:
            return pgserver.get_server(folder, cleanup_mode=cleanup)
        except (subprocess.TimeoutExpired, AssertionError):
            PostgresServer._instances.pop(folder, None)  # it keeps the failed start and would hand it out again
            if time.monotonic() > until:
                raise
            print("The local database is recovering after a sudden stop. Please wait.", flush=True)
            time.sleep(3)


def ai_settings() -> dict:
    """Only the AI settings of .env. Nothing else in it may point this local run, with its sample orders, at a real system."""
    cfg = Settings(env="local")
    if cfg.llm == "foundry":
        return {"llm": "rules"}
    return {"llm": cfg.llm, "reader": "genailab" if cfg.llm == "genailab" else "local", **{k: getattr(cfg, k) for k in ("genailab_api_key", "genailab_base_url", "genailab_model")}}


def run_dev(port: int, scenarios: bool = True):
    import uvicorn

    from .api.app import create_app
    from .services.worker import run
    ai = ai_settings()
    server = local_database(Path(".localdb"))
    server.psql("SELECT 'CREATE DATABASE poauto' WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname='poauto')\\gexec")
    url = in_database(server.get_uri(), "poauto")
    app = build(Settings(env="local", database_url=url, poll_seconds=10, _env_file=None, **ai))
    alone = app.db.kw["bind"].connect()  # kept open: the lock lasts as long as this copy runs
    if not alone.scalar(text("SELECT pg_try_advisory_lock(20261231)")):
        raise SystemExit("Another copy of poauto dev is already running on this data. Use that one, or stop it first with Ctrl+C.")
    alone.commit()
    telemetry.setup("dev")
    migrate(app.db.kw["bind"])
    sample_master(Path(".data/master"))
    import_master(app.db, Path(".data/master"))
    with app.db.begin() as s:
        if not s.get(AppSetting, "mode"):  # first run only
            set_setting(s, "mode", "live", "dev")
            set_setting(s, "replies_enabled", True, "dev")
            s.get(Customer, "100001").rollout = "approval"
    sample_mail(app.mailbox.inbox)
    stop = threading.Event()
    if scenarios:
        load_scenarios(app, stop)
    t = threading.Thread(target=run, args=(app, list(SERVICES), stop), daemon=True)
    t.start()
    if app.cfg.llm == "genailab":
        print(f"AI: TCS GenAI Lab, model {app.cfg.genailab_model}. The text of emails and files is sent to it.", flush=True)
        if problem := app.llm.problem():
            print(f"AI PROBLEM: {problem} New emails wait until this is fixed.", flush=True)
    else:
        print("AI: local stand-in. Add PO_GENAILAB_API_KEY to the .env file to use TCS GenAI Lab.", flush=True)
    print(f"Open http://127.0.0.1:{port}", flush=True)
    try:
        uvicorn.run(create_app(app), host="127.0.0.1", port=port, log_config=None)
    finally:
        stop.set()
        t.join(20)
        server.cleanup()
