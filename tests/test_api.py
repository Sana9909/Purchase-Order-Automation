import pytest
from fastapi.testclient import TestClient
from helpers import message, order_text, pdf
from poauto.api.app import create_app
from poauto.services import mail
from poauto.shared.config import Settings
from poauto.shared.models import DeadLetter, MailboxCursor


@pytest.fixture
def web(kit):
    return TestClient(create_app(kit.app))


def as_(web, *roles, name="ann"):
    t = web.post("/api/dev/login", json={"name": name, "roles": roles}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_every_api_route_needs_sign_in(web):
    open_ = {"/api/config", "/api/dev/login", "/api/{rest:path}", "/api/docs", "/api/openapi.json", "/api/docs/oauth2-redirect"}
    n = 0
    for r in web.app.routes:
        if r.path.startswith("/api/") and r.path not in open_:
            for method in r.methods - {"HEAD", "OPTIONS"}:
                path = r.path.replace("{eid}", "0" * 32).replace("{pid}", "0" * 32).replace("{aid}", "0" * 32).replace("{tid}", "0" * 32).replace("{did}", "0" * 32)
                path = path.replace("{key}", "mode").replace("{cid}", "C1").replace("{action}", "retry")
                assert web.request(method, path, json={}).status_code == 401, r.path
                n += 1
    assert n > 20


@pytest.mark.parametrize("roles,want", [(["viewer"], 403), (["reviewer"], 403), (["admin"], 403), (["approver"], 200)])
def test_only_an_approver_creates_orders(web, kit, roles, want):
    kit.receive(message(order_text()))
    po = kit.po()
    assert web.post(f"/api/pos/{po.id}/approve", json={"run": 1}, headers=as_(web, *roles)).status_code == want
    kit.drain()
    assert len(kit.sap_orders()) == (want == 200)


def test_tampered_and_foreign_tokens(web):
    import jwt
    good = as_(web, "viewer")["Authorization"].split()[1]
    head, body, sig = good.split(".")
    none = jwt.encode({"sub": "x", "roles": ["approver"], "aud": "poauto-dev", "exp": 9999999999}, None, "none")
    for t in (f"{head}.{body}.{sig[:-3]}abc", none, jwt.encode({"sub": "x", "roles": ["approver"]}, "k" * 40, "HS256"), "x"):
        assert web.get("/api/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401


def test_stale_page_cannot_approve(web, kit):
    kit.receive(message(order_text()))
    po, h = kit.po(), as_(web, "approver")
    web.post(f"/api/pos/{po.id}/correct", json={"changes": [{"line": 0, "name": "freight", "value": "0"}]}, headers=h)
    kit.drain()
    r = web.post(f"/api/pos/{po.id}/approve", json={"run": 1}, headers=h)
    assert r.status_code == 409 and "changed" in r.json()["detail"]


def test_reads(web, kit):
    eid = kit.receive(message("Purchase order", files=[("po.pdf", pdf(order_text()))], html="<p>Hi<img src='http://x/t.gif'><script>alert(1)</script></p>"))
    h = as_(web, "viewer", "admin")
    po = web.get(f"/api/pos/{kit.po().id}", headers=h).json()
    assert po["total"] == "250" and any(f["name"] == "total" and f["position"]["page"] == 1 for f in po["fields"])
    m = web.get(f"/api/emails/{eid}", headers=h).json()
    assert "script" not in m["html"] and "img" not in m["html"] and [s["step"] for s in m["steps"]] == ["classify", "read", "extract", "validate", "simulate"]
    r = web.get(f"/api/attachments/{po['attachment']['id']}/content", headers=h)
    assert r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF") and "sandbox" in r.headers["content-security-policy"]
    for path in ("dashboard", "reports?days=7", "emails?category=new_po&q=pur", "emails?q=%25", "tasks", "pos?q=PO-1", "admin", f"attachments/{po['attachment']['id']}/blocks"):
        assert web.get(f"/api/{path}", headers=h).status_code == 200, path


def test_settings_are_checked(web, kit):
    h = as_(web, "admin")
    for key, v, want in [("mode", "live", 200), ("mode", "x", 422), ("nope", 1, 404), ("mandatory_po_line", ["sku"], 422), ("gate", {"min_pos": 0}, 422),
                         ("gate", {"min_pos": 20, "min_accuracy": 0.99, "spot_check_percent": 5}, 200), ("price_tolerance_percent", 99, 422),
                         ("confidence_thresholds", {}, 422), ("auto_create_enabled", "yes", 422)]:
        assert web.put(f"/api/admin/settings/{key}", json={"value": v}, headers=h).status_code == want, (key, v)
    assert web.put("/api/admin/customers/C1/rollout", json={"rollout": "auto", "sign_off": True}, headers=h).status_code == 409


def test_graph_webhook(web, kit):
    kit.app.cfg.graph_client_state = "s3cret"
    assert web.post("/webhooks/graph?validationToken=a%20b").text == "a b"
    assert web.post("/webhooks/graph", json={"value": [{"clientState": "bad"}]}).status_code == 403
    assert web.post("/webhooks/graph", content=b"junk").status_code == 403
    (kit.app.mailbox.inbox / "1.eml").write_bytes(message(order_text()))
    mail.poll_when_due(kit.app)
    (kit.app.mailbox.inbox / "2.eml").write_bytes(message(order_text(po="PO-2"), subject="2"))
    mail.poll_when_due(kit.app)
    kit.drain()
    assert len(kit.pos()) == 1  # not due yet
    assert web.post("/webhooks/graph", json={"value": [{"clientState": "s3cret"}]}).status_code == 202
    mail.poll_when_due(kit.app)
    kit.drain()
    assert len(kit.pos()) == 2 and kit.all(MailboxCursor)


def test_failing_message_is_dead_lettered_then_retried(web, kit):
    real, kit.app.llm.extract = kit.app.llm.extract, lambda blocks: 1 / 0
    kit.receive(message(order_text()))
    for _ in range(8):
        kit.ready()
        kit.drain()
    del kit.app.llm.extract
    assert real and kit.pos() == [] and len(kit.all(DeadLetter)) == 1
    h = as_(web, "admin")
    (d,) = web.get("/api/admin", headers=h).json()["dead_letters"]
    assert web.post(f"/api/admin/dead-letters/{d['id']}/retry", headers=h).status_code == 200
    kit.drain()
    assert kit.po().state == "awaiting_approval"


def test_deployed_environment_refuses_stand_ins():
    with pytest.raises(ValueError) as e:
        Settings(env="production", _env_file=None)
    for word in ("PO_AUTH=dev", "PO_SAP=mock", "PO_LLM=rules", "PO_SCANNER=signature"):
        assert word in str(e.value)


def test_logs_hold_no_content(web, kit, capsys):
    import logging

    from poauto.shared.telemetry import JsonFormatter
    lines = []

    class H(logging.Handler):
        def emit(self, r):
            lines.append(JsonFormatter().format(r))
    root, h = logging.getLogger(), H()
    root.addHandler(h)
    try:
        kit.app.llm.extract = lambda blocks: (_ for _ in ()).throw(ValueError("SECRET-PRICE 250.00"))
        kit.receive(message(order_text()))
    finally:
        del kit.app.llm.extract
        root.removeHandler(h)
    assert lines and not any("SECRET-PRICE" in x or "acme.test" in x for x in lines)
