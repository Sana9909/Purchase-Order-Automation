"""Every scenario of the use case brief, with the sample emails that local mode shows."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from helpers import message, order_text

from poauto import scenarios
from poauto.services import mail, reporting, workflow
from poauto.shared.models import AuditLog, DeadLetter, Email, FieldValue, Reply


def test_every_scenario_of_the_brief(kit):
    with kit.db.begin() as s:
        scenarios.master(s)
    first, second = scenarios.emails()
    ids = {n: kit.receive(scenarios.raw(n, *rest, server="mx.us.test")) for n, *rest in first + second}

    def pos(n):
        return [p for p in kit.pos() if p.email_id == ids[n]]

    def why(n):
        return {r["code"] for t in kit.all(workflow.ReviewTask, workflow.ReviewTask.email_id == ids[n], workflow.ReviewTask.closed_at.is_(None)) for r in t.reasons}

    def replies(n):
        return [r for r in kit.replies() if r.email_id == ids[n]]
    for n in ("01", "02", "03"):  # attachment, email text, German with Excel: booked without a person
        assert [(p.state, p.auto_booked) for p in pos(n)] == [("booked", True)], (n, why(n))
    assert kit.email(ids["03"]).language == "de"
    assert pos("04")[0].state == "needs_review" and why("04") == {"missing"}
    assert pos("05")[0].state == "answered" and "500 of 500" in replies("05")[0].body
    assert "PO-S101: open" in replies("06")[0].body and "PO-S104: being processed" in replies("06")[0].body
    assert why("07") == {"order_not_found"} and replies("07") == []
    assert kit.email(ids["08"]).category == "other" and pos("08") == []
    assert pos("09")[0].state == "needs_review" and "sap_rejected" in why("09")
    assert why("11") and pos("11")[0].state == "needs_review"
    assert [p.state for p in pos("12")] == ["booked", "booked"]
    # What a person then does in the app
    kit.act(workflow.correct, pos("04")[0].id, "ann", [{"line": 0, "name": "currency", "value": "EUR"}])
    kit.act(workflow.correct, pos("09")[0].id, "ann", [{"line": 1, "name": "sku", "value": "BOLT-10"}])
    assert pos("04")[0].state == pos("09")[0].state == "booked"
    kit.act(workflow.reply_by_hand, ids["07"], "ann", "We cannot find this order. Please send it again.")
    assert why("07") == set() and [r.status for r in replies("07")] == ["sent"]
    kit.act(workflow.reclassify, ids["08"], "ann", "other")
    assert why("08") == {"other"}


def test_reply_by_hand(kit):
    kit.set(replies_enabled=False)  # this switch is for automatic replies
    eid = kit.receive(message("status of PO-9?", subject="Status"))
    for _ in range(2):  # a double click
        kit.act(workflow.reply_by_hand, eid, "ann", "We are looking into it.")
    (r,) = kit.replies()
    sent = mail.parse(next(kit.app.mailbox.sent.glob("*.eml")).read_bytes())
    assert r.status == "sent" and r.subject == "Re: Status" and sent["Auto-Submitted"] is None and sent["In-Reply-To"]
    assert kit.codes() == set() and len(kit.all(AuditLog, AuditLog.action == "reply")) == 1
    with pytest.raises(workflow.Refused):
        kit.act(workflow.reply_by_hand, eid, "ann", "  ")
    kit.set(mode="shadow")
    with pytest.raises(workflow.Refused, match="Shadow"):
        kit.act(workflow.reply_by_hand, eid, "ann", "Second answer")


def test_process_again_never_doubles_a_live_order(kit):
    eid = kit.receive(message(order_text()))
    with pytest.raises(workflow.Refused, match="already has POs"):
        kit.act(workflow.reclassify, eid, "ann", "new_po")
    kit.act(workflow.finish, kit.po().id, "ann", "rejected", "wrong copy")
    kit.act(workflow.reclassify, eid, "ann", "new_po")
    assert [p.state for p in kit.pos()] == ["rejected", "awaiting_approval"] and kit.all(Email)[0].category == "new_po"


def test_every_header_field_of_the_brief(kit):
    with kit.db.begin() as s:
        scenarios.master(s)
    name, *rest = next(x for x in scenarios.emails()[0] if x[0] == "13")
    kit.receive(scenarios.raw(name, *rest, server="mx.us.test"))
    po = kit.po()
    got = {f.name: f for f in kit.all(FieldValue, FieldValue.po_id == po.id, FieldValue.line_no == 0)}
    assert po.state == "booked" and got["bill_to"].value == "Globex Accounts, 7 River Road, Leeds"
    assert got["payment_terms"].value == "30 days net" and got["po_date"].position["page"] == 1
    kit.receive(message(order_text().replace("Currency", "PO date: soon\nCurrency")))
    assert "bad_date" in kit.codes()


def test_translation_is_stored_and_never_holds_up_an_order(kit):
    german = order_text() + "\nBitte bestätigen."
    eid = kit.receive(message(german))
    assert "sample phrases" in kit.email(eid).translation

    def broken(text):
        raise ValueError
    kit.app.llm.translate = broken
    try:
        eid = kit.receive(message(german.replace("PO-1001", "PO-1002"), subject="2"))
    finally:
        del kit.app.llm.translate
    assert kit.email(eid).translation is None and [p.state for p in kit.pos()] == ["awaiting_approval"] * 2 and kit.all(DeadLetter) == []


def test_new_email(kit):
    key = uuid.uuid4()
    for _ in range(2):  # a double click
        kit.act(workflow.new_email, key, "ann", "buyer@acme.test", "Your\r\nBcc: x@y.test order", "Hello")
    (r,) = kit.replies()
    sent = mail.parse(next(kit.app.mailbox.sent.glob("*.eml")).read_bytes())
    assert r.status == "sent" and r.email_id is None and sent["To"] == "buyer@acme.test" and sent["Bcc"] is None and sent["Auto-Submitted"] is None
    for to in ("a@b.test, c@d.test", "nobody", "a@b.test\nBcc: c@d.test"):
        with pytest.raises(workflow.Refused, match="one email address"):
            kit.act(workflow.new_email, uuid.uuid4(), "ann", to, "S", "T")
    kit.set(mode="shadow")
    with pytest.raises(workflow.Refused, match="Shadow"):
        kit.act(workflow.new_email, uuid.uuid4(), "ann", "a@b.test", "S", "T")


def test_report_figures(kit):
    with kit.db.begin() as s:
        scenarios.master(s)
    first, second = scenarios.emails()
    for n, *rest in first + second:
        kit.receive(scenarios.raw(n, *rest, server="mx.us.test"))
    kit.receive(message("Purchase order attached", files=[("scan.pdf", b"%PDF-1.4 damaged")]))
    fix = next(p for p in kit.pos() if p.state == "needs_review" and "sap_rejected" in kit.codes(p))
    kit.act(workflow.correct, fix.id, "ann", [{"line": 1, "name": "sku", "value": "BOLT-10"}])
    with kit.db() as s:
        r = reporting.summary(s)
    # 04 lacks a field, 07 is not found, 08 is another type, 11 is a repeat; the damaged file failed
    assert r["emails"] == {"total": 13, "processed": 13, "in_review": 4, "failed": 1, "successful": 8}
    q = r["quality"]
    assert (q["booked"], q["untouched"], q["corrected"]) == (7, 6, 1) and q["fields"] - q["fields_right"] == 1
    assert r["sap"] == {"simulate": {"ok": 8, "refused": 1, "no_answer": 0}, "create": {"ok": 7, "refused": 0, "no_answer": 0}} and r["median_reply_seconds"] >= 0


def test_retention_deletes_what_people_wrote(kit):
    eid = kit.receive(message("status of PO-9?", subject="Status"))
    kit.act(workflow.reply_by_hand, eid, "ann", "Private answer")
    kit.act(workflow.new_email, uuid.uuid4(), "ann", "a@b.test", "Private", "Private")
    old = datetime.now(timezone.utc) - timedelta(days=90)
    with kit.db.begin() as s:
        s.get(Email, eid).created_at = old
        s.query(Reply).update({"created_at": old})
    kit.app.cfg.retention_days = 30
    try:
        reporting.purge(kit.app)
    finally:
        kit.app.cfg.retention_days = None
    assert [(r.subject, r.body) for r in kit.replies()] == [("[deleted]", "")] * 2
