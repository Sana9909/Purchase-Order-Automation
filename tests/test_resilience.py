"""One bad input or one broken job must not stop the rest."""
import threading

import pytest
from fastapi.testclient import TestClient
from helpers import message, order_text
from poauto.api.app import create_app
from poauto.services import mail, worker
from poauto.shared.models import Email, ReviewTask

HOSTILE = [
    b"", b"\x00\xff\xfe garbage", b"From: \r\nSubject: =?utf-8?b?////?=\r\n\r\nx", b"From: a@acme.test\r\nSubject: a\x00b\r\n\r\nbody\x00 here",
    b"From: =?utf-8?q?=ED=A0=80?= <a@acme.test>\r\nMessage-ID: <\r\nTo: [\r\n\r\n\xed\xa0\x80",
    b"Content-Type: multipart/mixed; boundary=x\r\n\r\n--x\r\nContent-Type: text/plain; charset=nonsense\r\n\r\nabc\r\n",
    b"Content-Type: multipart/mixed\r\n\r\nno boundary", b"From: a@acme.test\r\nContent-Type: text/html\r\n\r\n" + b"<div>" * 5000,
    b"Content-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\n%%%%"]


@pytest.mark.parametrize("raw", HOSTILE)
def test_malformed_email_is_stored_and_does_not_block(kit, raw):
    (kit.app.mailbox.inbox / "1.eml").write_bytes(raw)
    (kit.app.mailbox.inbox / "2.eml").write_bytes(message(order_text()))
    mail.poll(kit.app)
    kit.drain()
    assert kit.po().state == "awaiting_approval" and len(kit.all(Email)) == 2


def test_email_that_breaks_the_parser_goes_to_a_person(kit, monkeypatch):
    real = mail.body_text
    monkeypatch.setattr(mail, "body_text", lambda m: 1 / 0 if m["Subject"] == "bad" else real(m))
    eid = kit.receive(message("x", subject="bad"))
    kit.receive(message(order_text()))
    assert [t.reasons[0]["code"] for t in kit.all(ReviewTask, ReviewTask.email_id == eid)] == ["unreadable_email"]
    assert len(kit.pos()) == 1
    web = TestClient(create_app(kit.app))
    t = web.post("/api/dev/login", json={"name": "a", "roles": ["viewer"]}).json()["token"]
    monkeypatch.setattr(mail, "body_html", lambda m: 1 / 0)
    assert web.get(f"/api/emails/{eid}", headers={"Authorization": f"Bearer {t}"}).status_code == 200


def test_failing_job_raises_an_alert_and_tries_again(kit, monkeypatch):
    alerts, stop = [], threading.Event()

    def job(app):
        if len(alerts) == 1:
            stop.set()
        raise OSError
    monkeypatch.setattr(worker, "alert", lambda code, **d: alerts.append(code), raising=False)
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0, raising=False)
    t = threading.Thread(target=worker.every, args=(kit.app, 0, job, stop), daemon=True)
    t.start()
    t.join(3)
    stop.set()
    assert alerts == ["job_failed", "job_failed"]
