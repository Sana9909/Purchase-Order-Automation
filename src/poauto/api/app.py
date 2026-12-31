"""API gateway: the only way in for the web app."""
import hmac
import json
import logging
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, text

from ..services import mail, reporting, workflow
from ..services.app import App
from ..shared import states
from ..shared.db import DEFAULTS, get_setting, set_setting
from ..shared.events import Event
from ..shared.models import (Attachment, AuditLog, Customer, DeadLetter, Email, FieldValue, LineItem, MailboxCursor, Outbox, PurchaseOrder,
                             Reply, ReviewTask, SapCall, ShadowResult, StepRun, now)
from .auth import DevAuth, EntraAuth, User, current_user, needs

log = logging.getLogger("poauto.api")
View, Review, Approve, Admin = (Depends(needs(g)) for g in ("view", "review", "approve", "admin"))
PAGE = 50


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Body):
    name: str = Field(min_length=1, max_length=80)
    roles: list[Literal["viewer", "reviewer", "approver", "admin"]]


class Change(Body):
    line: int = Field(ge=0, le=10_000)
    name: str = Field(max_length=40)
    value: str | None = Field(max_length=2000)


class Correct(Body):
    changes: list[Change] = Field(default=[], max_length=2000)
    drop_lines: list[int] = Field(default=[], max_length=2000)
    remember: bool = False


class Note(Body):
    note: str = Field(default="", max_length=2000)


class Waive(Note):
    reasons: list[dict] = Field(min_length=1, max_length=50)


class ShipToBody(Body):
    code: str = Field(min_length=1, max_length=20)


class ReplyBody(Body):
    text: str = Field(max_length=20_000)


class NewEmail(Body):
    id: uuid.UUID
    to: str = Field(max_length=254)
    subject: str = Field(max_length=500)
    text: str = Field(max_length=20_000)


class ApproveBody(Body):
    run: int


class Finish(Note):
    outcome: Literal["rejected", "cancelled"]


class SpotCheck(Body):
    correct: bool


class Reclassify(Body):
    category: str


class Rollout(Body):
    rollout: Literal["shadow", "approval", "auto"]
    sign_off: bool = False


class Percent(Body):
    min_pos: int | None = Field(ge=1)
    min_accuracy: float | None = Field(gt=0, le=1)
    spot_check_percent: float | None = Field(gt=0, le=100)


class Setting(Body):
    value: object


def plain(v):
    if isinstance(v, Decimal):
        return f"{v.normalize():f}"
    if isinstance(v, datetime | date):
        return v.isoformat()
    return str(v) if isinstance(v, uuid.UUID) else v


def row(o, *skip) -> dict:
    return {c.key: plain(getattr(o, c.key)) for c in o.__table__.columns if c.key not in skip}


def check_setting(key: str, v):
    """Refuse a value that would break or silently weaken a check."""
    ok = {"mode": lambda: v in ("shadow", "live"), "auto_create_enabled": lambda: isinstance(v, bool), "replies_enabled": lambda: isinstance(v, bool),
          "gate": lambda: bool(Percent.model_validate(v)), "price_tolerance_percent": lambda: type(v) in (int, float) and 0 <= v <= 10,
          "range_factor": lambda: type(v) in (int, float) and 1 < v <= 100,
          "confidence_thresholds": lambda: isinstance(v, dict) and "default" in v and all(type(x) in (int, float) and 0 <= x <= 1 for x in v.values()),
          "alerts": lambda: isinstance(v, dict) and set(v) == set(DEFAULTS["alerts"]) and all(type(x) in (int, float) and x > 0 for x in v.values())}
    if key.startswith("mandatory_") and key in DEFAULTS:
        fields = workflow.EDITABLE_LINE if key.endswith("_line") else workflow.EDITABLE_HEADER
        floor = {"mandatory_po": {"po_number"}, "mandatory_po_line": {"sku", "quantity", "price"}, "mandatory_enquiry_line": {"sku", "quantity"}}.get(key, set())
        good = isinstance(v, list) and floor <= set(v) <= fields
    elif key in ok:
        try:
            good = ok[key]()
        except ValueError:
            good = False
    else:
        raise HTTPException(404, "Unknown setting")
    if not good:
        raise HTTPException(422, "This value is not allowed")


def create_app(app: App, web: Path | None = None) -> FastAPI:
    cfg, db = app.cfg, app.db
    api = FastAPI(title="Purchase order automation", docs_url="/api/docs" if cfg.env == "local" else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if cfg.env == "local" else None)
    api.state.auth = DevAuth(cfg.dev_auth_secret) if cfg.auth == "dev" else EntraAuth(cfg.entra_tenant_id, cfg.entra_audience)

    @api.exception_handler(workflow.Refused)
    def refused(_, e):
        return JSONResponse({"detail": str(e)}, 409)

    @api.exception_handler(states.IllegalTransition)
    def illegal(_, e):
        return JSONResponse({"detail": "This PO changed. Reload the page"}, 409)

    @api.middleware("http")
    async def guard(request: Request, call_next):
        if int(request.headers.get("content-length") or 0) > 2_000_000:
            return JSONResponse({"detail": "Too large"}, 413)
        if "transfer-encoding" in request.headers:  # no stated length, so the limit above could not apply
            return JSONResponse({"detail": "Content-Length is required"}, 411)
        r = await call_next(request)
        r.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; "
                             "connect-src 'self' https://login.microsoftonline.com; frame-src 'self' https://login.microsoftonline.com; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        if cfg.env in ("staging", "production"):
            r.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith("/api/"):
            r.headers["Cache-Control"] = "no-store"
        return r

    # ---- open ----

    @api.get("/healthz")
    def healthz():
        return {"ok": True}

    @api.get("/readyz")
    def readyz():
        with db() as s:
            s.execute(text("select 1"))
        return {"ok": True}

    @api.get("/api/config")
    def config():
        return {"auth": cfg.auth, "tenant": cfg.entra_tenant_id, "client_id": cfg.entra_audience, "env": cfg.env}

    if cfg.auth == "dev":
        @api.post("/api/dev/login")
        def login(b: Login):
            return {"token": api.state.auth.issue(b.name, list(b.roles))}

    @api.post("/webhooks/graph")
    async def graph(request: Request):
        """Microsoft Graph notifications. They only wake the mail service, which then reads the mailbox itself."""
        if token := request.query_params.get("validationToken"):
            return PlainTextResponse(token[:2000])
        try:
            items = json.loads(await request.body())["value"]
            good = bool(items) and bool(cfg.graph_client_state) and all(
                hmac.compare_digest(str(i.get("clientState", "")).encode(), cfg.graph_client_state.encode()) for i in items)
        except (ValueError, KeyError, TypeError, AttributeError):
            good = False
        if not good:
            raise HTTPException(403)
        with db.begin() as s:
            s.merge(MailboxCursor(name="wake", value=now().isoformat(), updated_at=now()))
        return Response(status_code=202)

    # ---- read ----

    @api.get("/api/me")
    def me(u: User = Depends(current_user)):
        return {"name": u.name, "roles": u.roles, "grants": sorted(u.grants)}

    @api.get("/api/dashboard")
    def dashboard(u: User = View):
        with db() as s:
            return {"summary": reporting.summary(s, 30), "health": reporting.health(s), "mode": get_setting(s, "mode"),
                    "auto_create_enabled": get_setting(s, "auto_create_enabled"), "replies_enabled": get_setting(s, "replies_enabled")}

    @api.get("/api/reports")
    def reports(days: int = Query(30, ge=1, le=366), u: User = View):
        with db() as s:
            return reporting.summary(s, days)

    @api.get("/api/emails")
    def emails(category: str | None = None, q: str = Query("", max_length=200), page: int = Query(1, ge=1), u: User = View):
        with db() as s:
            w = [Email.purged_at.is_(None)]
            if category:
                w.append(Email.category.is_(None) if category == "waiting" else Email.category == category)
            if q:
                w.append(or_(Email.subject.icontains(q, autoescape=True), Email.sender.icontains(q, autoescape=True)))
            total = s.scalar(select(func.count()).select_from(Email).where(*w))
            rows = s.scalars(select(Email).where(*w).order_by(Email.received_at.desc()).offset((page - 1) * PAGE).limit(PAGE)).all()
            pos = {}
            for eid, st in s.execute(select(PurchaseOrder.email_id, PurchaseOrder.state).where(PurchaseOrder.email_id.in_([r.id for r in rows]))):
                pos.setdefault(eid, []).append(st)
            counts = dict(s.execute(select(func.coalesce(Email.category, "waiting"), func.count()).where(Email.purged_at.is_(None)).group_by(Email.category)).all())
            return {"total": total, "page_size": PAGE, "counts": counts, "items": [
                {**row(r, "body_text", "translation", "content_hash", "storage_prefix"), "po_states": pos.get(r.id, [])} for r in rows]}

    @api.get("/api/emails/{eid}")
    def one_email(eid: uuid.UUID, u: User = View):
        with db() as s:
            m = s.get(Email, eid)
            if not m:
                raise HTTPException(404)
            pos = s.scalars(select(PurchaseOrder).where(PurchaseOrder.email_id == eid).order_by(PurchaseOrder.created_at)).all()
            steps = s.scalars(select(StepRun).where(StepRun.entity.in_([f"email:{eid}", *(f"po:{p.id}" for p in pos)])).order_by(StepRun.started_at)).all()
            files = s.scalars(select(Attachment).where(Attachment.email_id == eid).order_by(Attachment.name)).all()
            tasks = s.scalars(select(ReviewTask).where(ReviewTask.email_id == eid, ReviewTask.po_id.is_(None)).order_by(ReviewTask.opened_at)).all()
            replies = s.scalars(select(Reply).where(Reply.email_id == eid).order_by(Reply.created_at)).all()
            out = {**row(m, "storage_prefix"), "attachments": [row(f, "path", "blocks_path", "view_path") for f in files], "steps": [row(x) for x in steps],
                   "pos": [row(p, "simulation") for p in pos], "tasks": [row(t) for t in tasks], "replies": [row(r) for r in replies], "html": None}
        if not m.purged_at:
            raw = app.storage.get(f"{m.storage_prefix}/raw.eml")
            try:
                out["html"] = mail.body_html(mail.parse(raw))
            except Exception:  # an email that breaks the parser is shown without its body
                log.exception("email cannot be shown")
        return out

    @api.get("/api/sent")
    def sent(page: int = Query(1, ge=1), u: User = View):
        with db() as s:
            rows = s.scalars(select(Reply).order_by(Reply.created_at.desc()).offset((page - 1) * PAGE).limit(PAGE)).all()
            return {"total": s.scalar(select(func.count()).select_from(Reply)), "page_size": PAGE,
                    "items": [{**row(r, "thread_key", "request_key"), "by_hand": r.request_key.startswith(Reply.BY_HAND)} for r in rows]}

    @api.get("/api/tasks")
    def tasks(u: User = View):
        with db() as s:
            q = (select(ReviewTask, Email, PurchaseOrder, Customer.name, ShadowResult.sap_order).join(Email, Email.id == ReviewTask.email_id)
                 .outerjoin(PurchaseOrder, PurchaseOrder.id == ReviewTask.po_id).outerjoin(Customer, Customer.id == PurchaseOrder.customer_id)
                 .outerjoin(ShadowResult, ShadowResult.po_id == ReviewTask.po_id)
                 .where(ReviewTask.closed_at.is_(None)).order_by(ReviewTask.opened_at).limit(500))
            return [{**row(t), "subject": m.subject, "sender": m.sender, "state": p.state if p else None, "po_number": p.po_number if p else None,
                     "customer": c, "total": plain(p.total) if p else None, "currency": p.currency if p else None, "shadow_order": so}
                    for t, m, p, c, so in s.execute(q)]

    @api.get("/api/pos")
    def pos(state: str | None = None, q: str = Query("", max_length=200), page: int = Query(1, ge=1), u: User = View):
        with db() as s:
            w = []
            if state:
                w.append(PurchaseOrder.state == state)
            if q:
                w.append(or_(PurchaseOrder.po_number.icontains(q, autoescape=True), PurchaseOrder.sap_order == q, Customer.name.icontains(q, autoescape=True)))
            base = select(PurchaseOrder, Customer.name).outerjoin(Customer, Customer.id == PurchaseOrder.customer_id).where(*w)
            total = s.scalar(select(func.count()).select_from(base.subquery()))
            rows = s.execute(base.order_by(PurchaseOrder.created_at.desc()).offset((page - 1) * PAGE).limit(PAGE)).all()
            return {"total": total, "page_size": PAGE, "items": [{**row(p, "simulation", "waivers"), "customer": c} for p, c in rows]}

    @api.get("/api/pos/{pid}")
    def one_po(pid: uuid.UUID, u: User = View):
        with db() as s:
            p = s.get(PurchaseOrder, pid)
            if not p:
                raise HTTPException(404)
            m, c = s.get(Email, p.email_id), s.get(Customer, p.customer_id) if p.customer_id else None
            every = s.scalars(select(FieldValue).where(FieldValue.po_id == pid).order_by(FieldValue.line_no, FieldValue.created_at)).all()
            task = s.scalars(select(ReviewTask).where(ReviewTask.po_id == pid, ReviewTask.closed_at.is_(None)).order_by(ReviewTask.opened_at.desc())).first()
            file = s.get(Attachment, p.attachment_id) if p.attachment_id else None
            calls = s.scalars(select(SapCall).where(SapCall.po_id == pid).order_by(SapCall.created_at)).all()
            audit = s.scalars(select(AuditLog).where(AuditLog.entity == f"po:{pid}").order_by(AuditLog.id)).all()
            limits = get_setting(s, "confidence_thresholds")
            return {**row(p), "customer": c.name if c else None, "rollout": c.rollout if c else None, "mode": get_setting(s, "mode"),
                    "email": {"id": str(m.id), "subject": m.subject, "sender": m.sender, "dmarc": m.dmarc, "body_text": m.body_text, "language": m.language},
                    "attachment": row(file, "path", "blocks_path", "view_path") if file else None, "task": row(task) if task else None,
                    "fields": [row(f) for f in every if f.current], "history": [row(f) for f in every if not f.current],
                    "lines": [row(x) for x in s.scalars(select(LineItem).where(LineItem.po_id == pid).order_by(LineItem.line_no))],
                    "sap_calls": [row(x, "request") for x in calls], "audit": [row(a) for a in audit], "thresholds": limits,
                    "waivable": sorted(workflow.WAIVABLE)}

    @api.get("/api/attachments/{aid}/content")
    def content(aid: uuid.UUID, u: User = View):
        with db() as s:
            a = s.get(Attachment, aid)
        if not a or a.name == "[deleted]":
            raise HTTPException(404)
        if a.scan != "clean":
            raise HTTPException(403, "This file did not pass the malware scan")
        data = app.storage.get(a.view_path or a.path)
        # The type comes from the bytes. Anything not known to be harmless is only ever downloaded.
        kind = next((t for sig, t in ((b"%PDF", "application/pdf"), (b"\x89PNG", "image/png"), (b"\xff\xd8\xff", "image/jpeg")) if data.startswith(sig)), None)
        headers = {"Content-Security-Policy": "sandbox; default-src 'none'"}
        if not kind:
            headers["Content-Disposition"] = "attachment; filename=file"
        return Response(data, media_type=kind or "application/octet-stream", headers=headers)

    @api.get("/api/attachments/{aid}/blocks")
    def blocks(aid: uuid.UUID, u: User = View):
        with db() as s:
            a = s.get(Attachment, aid)
        if not a or not a.blocks_path or a.name == "[deleted]":
            raise HTTPException(404)
        return json.loads(app.storage.get(a.blocks_path))

    # ---- act ----

    def act(fn, *a, **kw):
        with db.begin() as s:
            return {"ok": True, "result": fn(s, *a, **kw)}

    @api.post("/api/emails/{eid}/translate")
    def translate(eid: uuid.UUID, u: User = View):
        with db() as s:
            m = s.get(Email, eid)
        if not m or m.purged_at:
            raise HTTPException(404)
        if not m.translation:
            m.translation = app.llm.translate(m.body_text)
            with db.begin() as s:
                s.get(Email, eid).translation = m.translation
        return {"text": m.translation}

    @api.post("/api/emails/{eid}/reclassify")
    def reclassify(eid: uuid.UUID, b: Reclassify, u: User = Review):
        return act(workflow.reclassify, eid, u.name, b.category)

    @api.post("/api/emails/{eid}/reply")
    def reply(eid: uuid.UUID, b: ReplyBody, u: User = Review):
        return act(workflow.reply_by_hand, eid, u.name, b.text)

    @api.post("/api/sent")
    def new_email(b: NewEmail, u: User = Review):
        return act(workflow.new_email, b.id, u.name, b.to, b.subject, b.text)

    @api.post("/api/pos/{pid}/claim")
    def claim(pid: uuid.UUID, u: User = Review):
        return act(workflow.claim, pid, u.name)

    @api.post("/api/pos/{pid}/release")
    def release(pid: uuid.UUID, u: User = Review):
        return act(workflow.release, pid, u.name)

    @api.post("/api/pos/{pid}/correct")
    def correct(pid: uuid.UUID, b: Correct, u: User = Review):
        return act(workflow.correct, pid, u.name, [c.model_dump() for c in b.changes], b.drop_lines, b.remember)

    @api.post("/api/pos/{pid}/waive")
    def waive(pid: uuid.UUID, b: Waive, u: User = Approve):
        return act(workflow.waive, pid, u.name, b.reasons, b.note)

    @api.post("/api/pos/{pid}/ship-to")
    def ship_to(pid: uuid.UUID, b: ShipToBody, u: User = Approve):
        return act(workflow.add_ship_to, pid, u.name, b.code)

    @api.post("/api/pos/{pid}/approve")
    def approve(pid: uuid.UUID, b: ApproveBody, u: User = Approve):
        return act(workflow.approve, pid, u.name, b.run)

    @api.post("/api/pos/{pid}/send-back")
    def send_back(pid: uuid.UUID, b: Note, u: User = Approve):
        return act(workflow.send_back, pid, u.name, b.note)

    @api.post("/api/pos/{pid}/finish")
    def finish(pid: uuid.UUID, b: Finish, u: User = Review):
        return act(workflow.finish, pid, u.name, b.outcome, b.note)

    @api.post("/api/pos/{pid}/report-wrong")
    def wrong(pid: uuid.UUID, b: Note, u: User = Review):
        return act(workflow.report_wrong, pid, u.name, b.note)

    @api.post("/api/tasks/{tid}/close")
    def close(tid: uuid.UUID, b: Note, u: User = Review):
        return act(workflow.close_email_task, tid, u.name, b.note)

    @api.post("/api/tasks/{tid}/spot-check")
    def spot(tid: uuid.UUID, b: SpotCheck, u: User = Review):
        return act(workflow.spot_check, tid, u.name, b.correct)

    # ---- administer ----

    @api.get("/api/admin")
    def admin(u: User = Admin):
        with db() as s:
            out, records = [], reporting.customer_records(s)
            for c in s.scalars(select(Customer).order_by(Customer.name)):
                ok, missing, rec = reporting.gate(s, c.id, records[c.id])
                out.append({**row(c), "gate_open": ok, "gate_missing": missing, **rec})
            dead = s.scalars(select(DeadLetter).where(DeadLetter.resolved_at.is_(None)).order_by(DeadLetter.created_at).limit(200)).all()
            return {"settings": {k: get_setting(s, k) for k in DEFAULTS}, "customers": out,
                    "dead_letters": [{"id": str(d.id), "service": d.service, "type": d.event["type"], "email_id": d.event["email_id"], "error": d.error,
                                      "created_at": plain(d.created_at)} for d in dead]}

    @api.put("/api/admin/settings/{key}")
    def setting(key: str, b: Setting, u: User = Admin):
        check_setting(key, b.value)
        return act(set_setting, key, b.value, u.name)

    @api.put("/api/admin/customers/{cid}/rollout")
    def rollout(cid: str, b: Rollout, u: User = Admin):
        return act(reporting.set_rollout, cid, b.rollout, u.name, b.sign_off)

    @api.post("/api/admin/dead-letters/{did}/{action}")
    def dead_letter(did: uuid.UUID, action: Literal["retry", "dismiss"], u: User = Admin):
        with db.begin() as s:
            d = s.get(DeadLetter, did, with_for_update=True)
            if not d or d.resolved_at:
                raise HTTPException(404)
            d.resolved_at, d.resolved_by = now(), u.name
            if action == "retry":  # a new ID for this one service; finished steps are skipped as usual
                e = Event.model_validate({**d.event, "id": str(uuid.uuid4()), "occurred_at": now(), "only": d.service})
                s.add(Outbox(event=e.model_dump(mode="json")))
            s.add(AuditLog(actor=u.name, action=f"dead_letter_{action}", entity=f"email:{d.event['email_id']}", detail={"type": d.event["type"]}))
        return {"ok": True}

    @api.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
    def missing(rest: str):
        raise HTTPException(404)

    web = web or next((p for p in (Path("web/dist"), Path(__file__).resolve().parents[3] / "web" / "dist") if p.is_dir()), None)
    if web:
        root = web.resolve()

        @api.get("/{path:path}", include_in_schema=False)
        def page(path: str):
            f = (root / path).resolve()
            if path and f.is_relative_to(root) and f.is_file():
                return FileResponse(f, media_type="text/javascript" if f.suffix == ".mjs" else None)
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})
    return api
