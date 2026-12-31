"""Mail service: store first, then announce. Also sends replies, with loop protection."""
import email.policy
import hashlib
import logging
import re
import uuid
from datetime import timedelta
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr

import httpx
import nh3
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from ..adapters.mailbox import Item, SendUnclear
from ..shared.db import get_setting
from ..shared.events import Event, Reason, emit
from ..shared.models import AuditLog, Email, MailboxCursor, Reply, now
from ..shared.telemetry import alert, correlation_id
from .app import App

log = logging.getLogger("poauto.mail")
NS = uuid.UUID("6f0c3a52-3d0a-4b8e-9d5e-0a5d1b1f7c11")


def parse(raw: bytes):
    return BytesParser(policy=email.policy.default).parsebytes(raw)


def body_text(m) -> str:
    part = m.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        t = part.get_content()
    except (LookupError, UnicodeError):
        t = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        t = re.sub(r"(?i)<\s*(br|/p|/div|/tr|/li|/h\d)\s*/?>", "\n", t)
        t = nh3.clean(t, tags=set())
        import html
        t = html.unescape(t)
    return t.replace("\x00", "")


def body_html(m) -> str | None:
    """Sanitised for display: no scripts, styles, forms, or images (remote images would report that mail was read)."""
    part = m.get_body(preferencelist=("html",))
    if part is None:
        return None
    try:
        t = part.get_content()
    except (LookupError, UnicodeError):
        return None
    return nh3.clean(t, tags=nh3.ALLOWED_TAGS - {"img", "map", "area"}, attributes={"a": {"href"}, "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}},
                     url_schemes={"http", "https", "mailto"})


def files_of(m) -> list[tuple[str, bytes]]:
    out = []
    for i, p in enumerate(m.iter_attachments(), 1):
        if p.get_content_type() == "message/rfc822":
            inner = p.get_payload(0)
            out.append((p.get_filename() or f"forwarded-{i}.eml", inner.as_bytes()))
            continue
        out.append((p.get_filename() or f"attachment-{i}", p.get_payload(decode=True) or b""))
    return out


def dmarc_result(m, trusted_id: str) -> str:
    """Only the topmost Authentication-Results header counts: our own mail system adds it last, above any
    header the sender supplied. A trusted server ID can be required as well."""
    froms = m.get_all("From") or []
    if len(froms) != 1 or len(getaddresses([str(froms[0])])) != 1:
        return "fail"
    results = m.get_all("Authentication-Results") or []
    if not results:
        return "none"
    top = " ".join(str(results[0]).split())
    if trusted_id and top.split(";")[0].split()[0:1] != [trusted_id]:
        return "none"
    r = re.search(r"\bdmarc=(\w+)", re.sub(r"\([^)]*\)", "", top))
    return r[1].lower() if r else "none"


def is_automatic(m) -> bool:
    auto = str(m.get("Auto-Submitted", "no")).split(";")[0].strip().lower()
    return (auto != "no" or str(m.get("Precedence", "")).strip().lower() in ("bulk", "junk", "list", "auto_reply")
            or m.get("X-Autoreply") is not None or m.get("X-Autorespond") is not None or m.get("List-Id") is not None
            or str(m.get("Return-Path", "x")).strip() == "<>" or m.get_content_type() == "multipart/report")


def clean(v: str) -> str:
    """PostgreSQL stores neither NUL nor broken surrogates, and senders can send both."""
    return v.replace("\x00", "").encode("utf-8", "replace").decode()


def facts(raw: bytes, trusted_id: str) -> dict:
    m = parse(raw)
    name, sender = parseaddr(str(m.get("From", "")))
    text, files = body_text(m), files_of(m)
    h = hashlib.sha256()
    for part in (sender.lower().encode("utf-8", "replace"), str(m.get("Subject", "")).encode("utf-8", "replace"), text.encode("utf-8", "replace"),
                 *(d for _, d in files)):
        h.update(hashlib.sha256(part).digest())
    refs = f"{m.get('References', '')} {m.get('In-Reply-To', '')}".split()
    return dict(message_id=clean(str(m.get("Message-ID", ""))).strip() or None, content_hash=h.hexdigest(), thread_key=clean(refs[0]) if refs else None,
                sender=clean(sender).lower(), sender_name=clean(name)[:200], subject=clean(str(m.get("Subject", "")))[:1000], body_text=clean(text)[:200_000],
                dmarc=dmarc_result(m, trusted_id), auto_generated=is_automatic(m))


def store(app: App, item: Item) -> uuid.UUID | None:
    """Idempotent: the mailbox item ID decides the record's ID. Returns None for an item already stored."""
    eid = uuid.uuid5(NS, item.item_id)
    with app.db() as s:
        if s.get(Email, eid):
            return None
    prefix = f"{item.received_at:%Y/%m}/{eid}"
    app.storage.put(f"{prefix}/raw.eml", item.raw)
    broken = False
    try:
        f = facts(item.raw, app.cfg.trusted_authserv_id)
    except Exception:  # one email that breaks the parser must not stop the mailbox: keep it and tell a person
        log.exception("email cannot be parsed", extra={"email_id": str(eid)})
        broken = True
        f = dict(message_id=None, content_hash=hashlib.sha256(item.raw).hexdigest(), thread_key=None, sender="", sender_name="",
                 subject="Email that cannot be read", body_text="", dmarc="none", auto_generated=False)
    message_id = f["message_id"]
    token = correlation_id.set(str(eid))
    try:
        with app.db.begin() as s:
            flags, repeat = [], None
            if message_id:
                # Serialise emails that share a Message-ID, so that two arriving together still see each other.
                s.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(message_id, 0))))
                same = s.scalars(select(Email).where(Email.message_id == message_id).order_by(Email.created_at)).all()
                # A faked copy that arrives first must not make the genuine email look like a repeat.
                twin = next((x for x in same if x.content_hash == f["content_hash"] and x.dmarc == f["dmarc"]), None)
                if twin:
                    repeat = twin.id
                elif same:
                    flags.append("message_id_conflict")
            done = s.execute(insert(Email).values(
                **{**f, "thread_key": f["thread_key"] or message_id or str(eid)}, id=eid, item_id=item.item_id, repeat_of=repeat, flags=flags,
                category="repeat" if repeat else "other" if broken else None, storage_prefix=prefix,
                correlation_id=str(eid), received_at=item.received_at, created_at=now()).on_conflict_do_nothing()).rowcount
            if not done:
                return None
            s.add(AuditLog(actor="mail", action="received", entity=f"email:{eid}", detail={"repeat_of": str(repeat) if repeat else None}))
            if broken:
                emit(s, "email.review_required", eid, reasons=[Reason(code="unreadable_email", message="This email cannot be read. Open it in the mailbox")])
            elif repeat is None:
                emit(s, "email.received", eid)
        return eid
    finally:
        correlation_id.reset(token)


def poll(app: App) -> int:
    with app.db() as s:
        c = s.get(MailboxCursor, "inbox")
        cursor = c.value if c else None
    count = 0
    for items, nxt in app.mailbox.fetch(cursor):
        for it in items:
            count += store(app, it) is not None
        if nxt:  # saved only after the page is stored, so a crash reads the page again
            with app.db.begin() as s:
                s.merge(MailboxCursor(name="inbox", value=nxt, updated_at=now()))
    return count


def poll_when_due(app: App):
    """Read the mailbox at once after a Graph notification, and at the set interval in any case."""
    with app.db() as s:
        wake, last = s.get(MailboxCursor, "wake"), s.get(MailboxCursor, "last_poll")
    if last and now() - last.updated_at < timedelta(seconds=app.cfg.poll_seconds) and not (wake and wake.updated_at > last.updated_at):
        return
    started = now()
    poll(app)
    with app.db.begin() as s:
        s.merge(MailboxCursor(name="last_poll", value="", updated_at=started))


def renew(app: App):
    try:
        app.mailbox.ensure_subscription()
    except Exception as e:
        alert("mailbox_subscription", error_type=type(e).__name__)


def send_reply(app: App, e: Event):
    held = None
    with app.db.begin() as s:
        r = s.scalars(select(Reply).where(Reply.id == uuid.UUID(e.data.reply_id)).with_for_update()).one()
        src = s.get(Email, r.email_id) if r.email_id else None  # empty: a person started this email
        if r.status == "sending":  # a crash during an earlier send: it may have gone out
            r.status, held = "unclear", "A reply may or may not have been sent. Check the sent items"
        elif r.status != "queued":
            return
        else:
            shadow, by_hand = get_setting(s, "mode") == "shadow", r.request_key.startswith(Reply.BY_HAND)
            sent = select(func.count()).select_from(Reply).where(Reply.status.in_(("sent", "sending", "unclear")))
            in_thread = s.scalar(sent.where(Reply.thread_key == r.thread_key))
            today = s.scalar(sent.where(Reply.recipient == r.recipient, Reply.created_at > now() - timedelta(days=1)))
            if by_hand and not shadow:  # the switch and the limits are for automatic replies
                r.status = "sending"
            elif src is None or src.auto_generated:
                r.status = "held"
            elif shadow or not get_setting(s, "replies_enabled"):
                r.status, held = "held", None if shadow else "Automatic replies are switched off. Answer by hand"
            elif in_thread >= app.cfg.max_replies_per_thread or today >= app.cfg.max_replies_per_sender_day:
                r.status, held = "capped", "The limit on automatic replies is reached. Answer by hand"
            else:
                r.status = "sending"
        if held and src:
            emit(s, "email.review_required", src.id, reasons=[Reason(code=f"reply_{r.status}", message=held)])
        if r.status != "sending":
            return
        m = EmailMessage()
        m["To"], m["Subject"] = r.recipient, re.sub(r"[\r\n]+", " ", r.subject)
        if app.cfg.graph_mailbox:
            m["From"] = app.cfg.graph_mailbox
        if not by_hand:
            m["Auto-Submitted"], m["X-Auto-Response-Suppress"] = "auto-replied", "All"
        if src and src.message_id and re.fullmatch(r"<[^<>\s]+>", src.message_id):
            m["In-Reply-To"] = m["References"] = src.message_id
        m.set_content(r.body)
    status, problem = "sent", None
    try:
        app.mailbox.send(str(r.id), m.as_bytes())
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.HTTPStatusError):  # certainly not sent: safe to retry
        with app.db.begin() as s:
            s.get(Reply, r.id).status = "queued"
        raise
    except SendUnclear:
        status, problem = "unclear", "A reply may or may not have been sent. Check the sent items"
    with app.db.begin() as s:
        s.get(Reply, r.id).status = status
        if problem and r.email_id is None:
            alert("email_unclear", reply_id=str(r.id))
        elif problem:
            emit(s, "email.review_required", r.email_id, reasons=[Reason(code="reply_unclear", message=problem)])


HANDLERS = {"reply.requested": send_reply}
