"""PO processing: extract fields with citations, then validate."""
import json
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ..adapters.llm import PROMPT_VERSION, Cited, Extraction
from ..adapters.reader import Block
from ..shared import states
from ..shared.events import Event, Reason, emit
from ..shared.models import Attachment, Email, FieldValue, PurchaseOrder, now
from ..shared.steps import run_step
from .app import App
from .rules import Validation

HEADER = ("po_number", "po_date", "buyer_name", "ship_to", "bill_to", "currency", "payment_terms", "delivery_date", "tax", "freight", "total")
LINE = ("sku", "description", "quantity", "unit", "price", "amount", "delivery_date")


def words(t: str) -> str:
    return " ".join(t.split()).casefold()


def ground(c: Cited, blocks: dict[int, Block]) -> tuple[str | None, dict | None]:
    """Keep a value only if the blocks it cites really contain it. Positions come from the reader, never the LLM."""
    if not c.value or not c.value.strip():
        return None, None
    cited = [blocks[n] for n in c.blocks if n in blocks]
    if not cited or words(c.value) not in words(" ".join(b.text for b in cited)):
        return None, {"rejected": True}
    return c.value.strip(), {**cited[0].position(), "blocks": [b.position() for b in cited], "read": min(b.confidence for b in cited)}


def extract(app: App, e: Event):
    version = e.data.version or "1"

    def compute():
        with app.db() as s:
            docs = s.scalars(select(Attachment).where(Attachment.email_id == e.email_id, Attachment.role != "failed",
                                                      Attachment.blocks_path.is_not(None)).order_by(Attachment.name, Attachment.id)).all()
        found = []
        body = [d for d in docs if d.kind == "body"]
        for group in ([d for d in docs if d.kind != "body"], body):  # the body counts only when no file holds an order
            for d in group:
                blocks = {b["n"]: Block(**b) for b in json.loads(app.storage.get(d.blocks_path))}
                result = app.llm.extract(list(blocks.values())) if blocks else Extraction(orders=[])
                found.append((d.id, blocks, result.orders))
            if any(o for *_, o in found):
                break
        return found

    def apply(s, found):
        kind = "enquiry" if e.data.category == "availability_enquiry" else "po"
        total = 0
        for did, blocks, orders in found:
            s.get(Attachment, did).role = "po" if orders else "other"
            for i, o in enumerate(orders, 1):
                total += 1
                pid = uuid.uuid5(did, f"{version}:{i}")
                s.execute(insert(PurchaseOrder).values(
                    id=pid, email_id=e.email_id, attachment_id=did, source_key=f"{version}:{did}:{i}", kind=kind, state=states.EXTRACTING,
                    run=1, waivers=[], prompt_version=PROMPT_VERSION, model_version=app.llm.model_version, created_at=now()))
                cells = [(0, n, getattr(o, n)) for n in HEADER] + [(ln, n, getattr(x, n)) for ln, x in enumerate(o.lines, 1) for n in LINE]
                for ln, name, cited in cells:
                    value, pos = ground(cited, blocks)
                    s.add(FieldValue(po_id=pid, line_no=ln, name=name, value=value, position=pos, source="ai", set_by=app.llm.model_version,
                                     confidence=Decimal(0)))
                emit(s, "po.validate_requested", e.email_id, po_id=str(pid), run=1)
        failed = select(Attachment.id).where(Attachment.email_id == e.email_id, Attachment.role == "failed").limit(1)
        if not total and s.scalar(failed) is None:  # an unreadable file already has its own task
            emit(s, "email.review_required", e.email_id, reasons=[Reason(code="no_order_found", message="No order was found in this email")])
    run_step(app.db, f"email:{e.email_id}", "extract", version, compute, apply)


def validate(app: App, e: Event):
    def apply(s, _):
        po = s.get(PurchaseOrder, e.data.po_id, with_for_update=True)
        if po.run != e.data.run or po.state not in (states.EXTRACTING, states.VALIDATING):
            return
        reasons = Validation(s, po, s.get(Email, po.email_id)).run()
        if reasons:
            emit(s, "po.review_required", po.email_id, po_id=str(po.id), run=po.run, reasons=reasons)
        else:
            emit(s, "po.validated", po.email_id, po_id=str(po.id), run=po.run)
    run_step(app.db, f"po:{e.data.po_id}", "validate", str(e.data.run), lambda: None, apply)


HANDLERS = {"document.extracted": extract, "po.validate_requested": validate}
