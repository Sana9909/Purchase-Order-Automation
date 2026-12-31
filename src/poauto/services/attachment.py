"""Attachment service: scan, then read each file once and keep the result."""
import hashlib
import io
import json
import uuid
import zipfile
from dataclasses import asdict

from ..adapters.reader import Unreadable, file_kind, text_blocks
from ..shared.events import Event, Reason, emit
from ..shared.models import Attachment, Email
from ..shared.steps import run_step
from . import mail
from .app import App
from .classification import strip_quotes

WANTED = {"new_po", "availability_enquiry"}


def expand(app: App, name: str, data: bytes, depth: int = 0, budget: list | None = None):
    """Yields (name, bytes, error). Archives are opened to a fixed depth, count and total size."""
    budget = budget if budget is not None else [app.cfg.max_archive_files, app.cfg.max_file_bytes * 4]
    if len(data) > app.cfg.max_file_bytes:
        yield name, data, "too_large"
        return
    if not name.lower().endswith(".zip"):
        yield name, data, None
        return
    if not app.scanner.scan(data):
        yield name, data, "infected"
        return
    if depth >= app.cfg.max_archive_depth:
        yield name, data, "archive_too_deep"
        return
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for i in z.infolist():
                if i.is_dir():
                    continue
                budget[0] -= 1
                if budget[0] < 0:
                    yield name, data, "too_many_files"
                    return
                if i.flag_bits & 1:
                    yield i.filename, b"", "password_protected"
                    continue
                # Read with a hard stop: the size written in the archive cannot be trusted.
                with z.open(i) as f:
                    inner = f.read(min(app.cfg.max_file_bytes, budget[1]) + 1)
                budget[1] -= len(inner)
                if len(inner) > app.cfg.max_file_bytes or budget[1] < 0:
                    yield i.filename, b"", "too_large"
                    return
                yield from expand(app, i.filename, inner, depth + 1, budget)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError):
        yield name, data, "corrupt_archive"


def process(app: App, e: Event):
    if e.data.category not in WANTED:
        return

    def compute():
        with app.db() as s:
            m = s.get(Email, e.email_id)
        rows, done = [], set()
        msg = mail.parse(app.storage.get(f"{m.storage_prefix}/raw.eml"))
        files = [x for name, data in mail.files_of(msg) for x in expand(app, name, data)]
        for i, (name, data, error) in enumerate(files, 1):
            digest = hashlib.sha256(data).hexdigest()
            aid = uuid.uuid5(m.id, f"{i}:{digest}")
            row = dict(id=aid, email_id=m.id, name=name[-200:], kind=file_kind(name) or "unsupported", size=len(data), sha256=digest,
                       path=f"{m.storage_prefix}/files/{aid}", error=error, role="unknown", scan="pending")
            if not error:
                row["scan"] = "clean" if app.scanner.scan(data) else "infected"
                error = row["error"] = "infected" if row["scan"] == "infected" else None
            elif error == "infected":
                row["scan"] = "infected"
            if row["scan"] != "infected" and data:
                app.storage.put(row["path"], data)
            if not error and row["kind"] == "unsupported":
                row["role"] = "other"
            elif not error and digest in done:
                row["role"] = "repeat"
            elif not error:
                done.add(digest)
                try:
                    blocks, view = app.reader.read(name, data)
                    save(app, m, row, blocks, view)
                    row["ai_read"] = any(b.ai for b in blocks)
                except Unreadable as x:
                    row["error"] = str(x)
            if row["error"]:
                row["role"] = "failed"
            rows.append(row)
        body = strip_quotes(m.body_text)
        aid = uuid.uuid5(m.id, "body")
        row = dict(id=aid, email_id=m.id, name="Mail body", kind="body", size=len(body.encode()), role="unknown", scan="clean", error=None,
                   sha256=hashlib.sha256(body.encode()).hexdigest(), path=f"{m.storage_prefix}/files/{aid}")
        app.storage.put(row["path"], body.encode())
        save(app, m, row, text_blocks(body), None)
        return [*rows, row]

    def apply(s, rows):
        for r in rows:
            s.merge(Attachment(**r))
        s.flush()
        for r in rows:
            if r["role"] == "failed":
                emit(s, "document.failed", e.email_id, attachment_id=r["id"],
                     reasons=[Reason(code="unreadable_file", message=f"File cannot be processed: {r['error'].replace('_', ' ')}", field="file")])
        emit(s, "document.extracted", e.email_id, category=e.data.category, version=e.data.version or "1")
    run_step(app.db, f"email:{e.email_id}", "read", e.data.version or "1", compute, apply)


def save(app, m, row, blocks, view):
    row["blocks_path"] = f"{m.storage_prefix}/extracted/{row['id']}.json"
    app.storage.put(row["blocks_path"], json.dumps([asdict(b) for b in blocks], ensure_ascii=False).encode())
    if view:
        row["view_path"] = f"{m.storage_prefix}/extracted/{row['id']}.pdf"
        app.storage.put(row["view_path"], view)


HANDLERS = {"email.classified": process}
