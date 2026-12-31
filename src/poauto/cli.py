"""poauto <command>. See README.md."""
import argparse
import csv
import json
import sys
from pathlib import Path

from .shared.config import Settings


def migrate(engine):
    from alembic import command
    from alembic.config import Config
    root = next(p for p in (Path.cwd(), Path(__file__).resolve().parents[2]) if (p / "alembic.ini").exists())
    cfg = Config(str(root / "alembic.ini"))
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "head")


def grant_app_role(cfg: Settings, engine):
    """Let the services use the data. They cannot change the schema, or change or delete the audit trail."""
    from sqlalchemy import make_url, text

    from .shared.db import make_db
    role = cfg.database_app_role
    name = engine.dialect.identifier_preparer.quote(role)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        if cfg.database_entra_auth and not c.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}):
            url = make_url(cfg.database_url).set(database="postgres").render_as_string(hide_password=False)
            admin = make_db(cfg.model_copy(update={"database_url": url})).kw["bind"]  # the function exists in this database only
            with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as a:
                a.execute(text("SELECT * FROM pgaadauth_create_principal(:r, false, false)"), {"r": role})
        for q in ("GRANT USAGE ON SCHEMA public TO {}", "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}",
                  "REVOKE UPDATE, DELETE ON audit_log FROM {}", "REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM {}",
                  "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}"):
            c.execute(text(q.format(name)))


def import_master(db, folder: Path):
    """Load customers.csv, ship_tos.csv, materials.csv and material_map.csv exported from SAP. Rollout is never changed."""
    from sqlalchemy.dialects.postgresql import insert

    from .shared.models import AuditLog, Customer, Material, MaterialMap, ShipTo

    def rows(name, *lists):
        with open(folder / name, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                yield {k: ([x.strip() for x in v.split("|") if x.strip()] if k in lists else v.strip() or None) for k, v in r.items()}
    n = 0
    with db.begin() as s:
        for model, name, keys, lists in ((Customer, "customers.csv", ["id"], ("domains", "senders", "currencies")), (ShipTo, "ship_tos.csv", ["customer_id", "address"], ()),
                                         (Material, "materials.csv", ["sku"], ("units",)), (MaterialMap, "material_map.csv", ["customer_id", "customer_part"], ())):
            for r in rows(name, *lists):
                q = insert(model).values(**r)
                s.execute(q.on_conflict_do_update(index_elements=keys, set_={k: q.excluded[k] for k in r if k not in keys}))
                n += 1
        s.add(AuditLog(actor="import", action="master_data", entity="master", detail={"rows": n}))
    return n


def evaluate(app, folder: Path) -> dict:
    """Accuracy test. Each case is a folder with one input file and expected.json:
    {"customer": "...", "orders": [{"po_number": "...", ..., "lines": [{"sku": "..."}]}]}"""
    from collections import defaultdict

    from .adapters.reader import file_kind, text_blocks
    from .services.po_processing import HEADER, LINE, ground, words
    from .services.workflow import SCORED
    tally, samples = defaultdict(lambda: [0, 0]), defaultdict(list)
    for case in sorted(p for p in folder.iterdir() if (p / "expected.json").exists()):
        want = json.loads((case / "expected.json").read_text("utf-8"))
        src = next(p for p in case.iterdir() if p.name != "expected.json")
        body = src.name == "body.txt"
        blocks = text_blocks(src.read_text("utf-8")) if body else app.reader.read(src.name, src.read_bytes())[0]
        got = app.llm.extract(blocks).orders
        index = {b.n: b for b in blocks}
        for i in range(max(len(want["orders"]), len(got))):
            w, g = (x[i] if i < len(x) else None for x in (want["orders"], got))
            wl, gl = (w or {}).get("lines", []), g.lines if g else []
            cells = [(n, (w or {}).get(n), getattr(g, n) if g else None) for n in HEADER]
            for k in range(max(len(wl), len(gl))):
                cells += [(n, wl[k].get(n) if k < len(wl) else None, getattr(gl[k], n) if k < len(gl) else None) for n in LINE]
            for name, expected, cited in cells:
                if name not in SCORED:
                    continue
                value, pos = ground(cited, index) if cited else (None, None)
                if expected is None and value is None:
                    continue
                ok = words(expected or "") == words(value or "")
                for key in ("all", f"format:{'body' if body else file_kind(src.name)}", f"customer:{want.get('customer', '?')}", f"field:{name}"):
                    tally[key][0] += ok
                    tally[key][1] += 1
                if value is not None:
                    samples[name].append((pos["read"], ok))
    # The lowest reading score at which no wrong value passed. None: some wrong value scored a full 1.0.
    limits = {}
    for name, xs in samples.items():
        worst = max((c for c, ok in xs if not ok), default=None)
        limits[name] = 0.0 if worst is None else (round(worst + 0.001, 3) if worst < 0.999 else None)
    return {"accuracy": {k: {"right": a, "of": b, "rate": round(a / b, 4)} for k, (a, b) in sorted(tally.items())}, "lowest_safe_threshold": limits,
            "samples": {k: len(v) for k, v in samples.items()}}


def check_ai(cfg: Settings):
    """Uses made-up text only, and no database."""
    import httpx

    from .adapters.llm import GenAiLabLlm
    from .adapters.reader import text_blocks
    from .scenarios import free_text
    if cfg.llm != "genailab":
        sys.exit("No key found. Put it after PO_GENAILAB_API_KEY= in the .env file, in the folder where you run this.")
    ai = GenAiLabLlm(cfg, None)
    if problem := ai.problem():
        sys.exit(problem)
    _, subject, body, _ = free_text()
    try:
        kind = ai.classify(subject, body, [])
        orders = ai.extract(text_blocks(body)).orders
        english = ai.translate("Guten Tag, bitte liefern Sie 400 Schrauben.")
    except httpx.HTTPStatusError as x:
        sys.exit(f"The key works, but {cfg.genailab_model} answered with error {x.response.status_code}: {x.response.text[:300]}")
    except (httpx.HTTPError, ValueError) as x:
        sys.exit(f"The key works, but {cfg.genailab_model} gave no usable answer: {type(x).__name__}: {x}")
    print(f"Model: {cfg.genailab_model}\nType: {kind.category}, language: {kind.language}\nTranslation: {english}")
    for o in orders:
        for name, c in [*o, *((f"line {i} {n}", c) for i, line in enumerate(o.lines, 1) for n, c in line)]:
            if name != "lines" and c.value:
                print(f"  {name}: {c.value}")
    if len(orders) != 1 or orders[0].po_number.value != "PO-S114":
        sys.exit("The AI answered, but did not read the order correctly.")
    print("The AI works.")


def main(argv=None):
    p = argparse.ArgumentParser(prog="poauto")
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("worker", help="run one or more services")
    w.add_argument("services", nargs="+")
    a = sub.add_parser("api", help="run the API gateway and web app")
    a.add_argument("--port", type=int, default=8000)
    sub.add_parser("migrate", help="bring the database schema up to date")
    m = sub.add_parser("import-master", help="load master data exported from SAP")
    m.add_argument("folder", type=Path)
    e = sub.add_parser("evaluate", help="run the accuracy test set")
    e.add_argument("folder", type=Path)
    e.add_argument("--min-accuracy", type=float, default=0)
    d = sub.add_parser("dev", help="run everything on this computer with stand-ins and sample data")
    d.add_argument("--port", type=int, default=8000)
    sub.add_parser("check-ai", help="send one made-up order to the AI and show what it read")
    o = p.parse_args(argv)

    if o.cmd == "dev":
        from .dev import run_dev
        return run_dev(o.port)
    cfg = Settings()
    if o.cmd == "check-ai":
        return check_ai(cfg)
    from .shared import telemetry
    telemetry.setup(o.services[0] if o.cmd == "worker" and len(o.services) == 1 else o.cmd, cfg.applicationinsights_connection_string)
    if o.cmd == "api":
        import uvicorn

        from .api.app import create_app
        from .services.app import build
        uvicorn.run(create_app(build(cfg)), host="0.0.0.0", port=o.port, log_config=None, proxy_headers=True, server_header=False)
    elif o.cmd == "worker":
        from .services.app import build
        from .services.worker import MODULES, run
        if bad := set(o.services) - set(MODULES):
            p.error(f"unknown services: {bad}")
        app = build(cfg)
        serve_health(app)
        run(app, o.services)
    elif o.cmd == "migrate":
        from .shared.db import make_db
        engine = make_db(cfg).kw["bind"]
        migrate(engine)
        if cfg.database_app_role:
            grant_app_role(cfg, engine)
    elif o.cmd == "import-master":
        from .shared.db import make_db
        print(import_master(make_db(cfg), o.folder), "rows loaded")
    elif o.cmd == "evaluate":
        from .services.app import build
        result = evaluate(build(cfg), o.folder)
        print(json.dumps(result, indent=2))
        if result["accuracy"].get("all", {}).get("rate", 0) < o.min_accuracy:
            sys.exit("accuracy is below the target")


def serve_health(app):
    """App Service checks this port to know that a worker is alive."""
    import os
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from sqlalchemy import text

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                with app.db() as s:
                    s.execute(text("select 1"))
                code = 200
            except Exception:
                code = 503
            self.send_response(code)
            self.end_headers()

        def log_message(self, *_):
            pass
    threading.Thread(target=HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 8080))), H).serve_forever, daemon=True).start()


if __name__ == "__main__":
    main()
