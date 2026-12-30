"""Classification service: type and language."""
import re

from ..shared.events import Event, emit
from ..shared.models import Email
from ..shared.steps import run_step
from . import mail
from .app import App

# A fixed rule beside the LLM: a revised PO must never slip through as a new order.
CHANGE = re.compile(r"\b(cancel\w*|storn\w+|amend\w*|revis(?:ed|ion)\w*|supersed\w*|replac\w+ (?:our )?(?:po|order)|änder\w+|annul\w*|modif\w+)", re.I)


def classify(app: App, e: Event):
    def compute():
        with app.db() as s:
            m = s.get(Email, e.email_id)
        if m.auto_generated:
            return "auto", None, []
        names = [n for n, _ in mail.files_of(mail.parse(app.storage.get(f"{m.storage_prefix}/raw.eml")))]
        c = app.llm.classify(m.subject, m.body_text, names)
        change = c.mentions_change_or_cancellation or bool(CHANGE.search(f"{m.subject}\n{strip_quotes(m.body_text)}"))
        return c.category, c.language, ["possible_change"] if change else []

    def apply(s, result):
        m = s.get(Email, e.email_id, with_for_update=True)
        m.category, m.language = result[0], result[1]
        m.flags = sorted({*m.flags, *result[2]})
        if m.category != "auto":
            emit(s, "email.classified", m.id, category=m.category)
    run_step(app.db, f"email:{e.email_id}", "classify", "1", compute, apply)


def strip_quotes(t: str) -> str:
    """Drop quoted earlier mail and the signature."""
    out = []
    for line in t.splitlines():
        if re.match(r"\s*>", line):
            continue
        if re.match(r"\s*(-{2,}\s*(original message|ursprüngliche nachricht|forwarded message)|on .{5,120} wrote:|am .{5,120} schrieb)", line, re.I):
            break
        if line.rstrip("\r") in ("-- ", "--"):
            break
        out.append(line)
    return "\n".join(out)


HANDLERS = {"email.received": classify}
