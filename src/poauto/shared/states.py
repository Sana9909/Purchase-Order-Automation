"""PO states and the only function that changes them. The workflow service is its only caller."""
from sqlalchemy.orm import Session

from .events import emit
from .models import AuditLog, PurchaseOrder, now

EXTRACTING, VALIDATING, SIMULATING, AWAITING, CREATING, CHECKING, BOOKED, REVIEW, FAILED, REJECTED, CANCELLED, ANSWERED = (
    "extracting", "validating", "simulating", "awaiting_approval", "creating", "checking_sap", "booked",
    "needs_review", "failed", "rejected", "cancelled", "answered")

ALLOWED = {
    EXTRACTING: {VALIDATING, FAILED},
    VALIDATING: {SIMULATING, REVIEW},
    SIMULATING: {AWAITING, CREATING, REVIEW, ANSWERED},
    AWAITING: {CREATING, REVIEW, REJECTED, CANCELLED},
    CREATING: {BOOKED, CHECKING, REVIEW},
    CHECKING: {BOOKED, REVIEW},
    REVIEW: {VALIDATING, REJECTED, CANCELLED, BOOKED},  # BOOKED: SAP confirmed late
    FAILED: {REJECTED},
    BOOKED: set(), REJECTED: set(), CANCELLED: set(), ANSWERED: set(),
}
FINAL = {BOOKED, REJECTED, CANCELLED, ANSWERED}


class IllegalTransition(Exception):
    pass


def transition(s: Session, po: PurchaseOrder, to: str, actor: str, detail: dict | None = None):
    """Call with the PO row locked."""
    if to not in ALLOWED[po.state]:
        raise IllegalTransition(f"{po.state} -> {to}")
    before, po.state = po.state, to
    if to in FINAL:
        po.finished_at = now()
    s.add(AuditLog(actor=actor, action="state", entity=f"po:{po.id}", detail={"from": before, "to": to, **(detail or {})}))
    emit(s, "po.status_changed", po.email_id, po_id=str(po.id), run=po.run, state=to)
