"""Orders in photos and scans: read by the AI, always approved by a person."""
import io
import json

import httpx
import pypdfium2
import pytest
from helpers import pdf
from PIL import Image
from poauto import scenarios
from poauto.adapters.reader import ImageReader, Reader, Unreadable
from poauto.services import workflow
from poauto.services.sap_adapter import blocked
from poauto.shared.config import Settings
from poauto.shared.models import Attachment, PurchaseOrder, ReviewTask
from test_adapters import chat, lab


def picture(kind="PNG", size=(600, 400), **kw) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, kind, **kw)
    return out.getvalue()


def eye(text, clear=True):
    """A stand-in for the AI that reads images."""
    seen = []

    def read(jpeg):
        seen.append(Image.open(io.BytesIO(jpeg)).size)
        return [(line, clear) for line in text.split("\n")]
    return ImageReader(read), seen


@pytest.fixture
def auto(kit, monkeypatch):
    """The customer is on automatic booking, so that only the image stops it."""
    with kit.db.begin() as s:
        scenarios.master(s)

    def send(text, files, clear=True, subject="Purchase order"):
        monkeypatch.setattr(kit.app.reader, "layout", eye(text, clear)[0])
        kit.receive(scenarios.raw("x", subject, "Please see our order attached.", files, server="mx.us.test"))
        return kit.pos()[-1]
    return send


@pytest.mark.parametrize("name, data", [("po.png", picture()), ("po.tif", picture("TIFF")), ("po.pdf", picture("PDF"))])
def test_a_person_approves_every_order_from_an_image(kit, auto, name, data):
    po = auto(scenarios.order("PO-IMG"), [(name, data)])
    (task,) = kit.all(ReviewTask, ReviewTask.closed_at.is_(None))
    assert po.state == "awaiting_approval" and task.type == "approval" and task.reasons[0]["code"] == "read_from_image"
    kit.act(workflow.correct, po.id, "ann", [{"line": 0, "name": "total", "value": "250.00"}])  # a correction does not lift the rule
    po = kit.pos()[-1]
    assert po.state == "awaiting_approval" and not po.auto_booked
    kit.act(workflow.approve, po.id, "ann", po.run)
    po = kit.pos()[-1]
    assert po.state == "booked" and po.approved_by == "ann"


def test_the_last_guard_before_sap(kit, auto):
    po = auto(scenarios.order("PO-IMG"), [("po.png", picture())])
    with kit.db() as s:
        row = s.get(PurchaseOrder, po.id)
        row.auto_booked = True
        assert "need approval" in blocked(s, row)


def test_a_digital_pdf_is_still_booked_automatically(kit, auto):
    po = auto("must not be used", [("po.pdf", scenarios.pdf(scenarios.order("PO-DIG")))])
    assert po.state == "booked" and po.auto_booked and not kit.all(Attachment, Attachment.kind == "pdf")[0].ai_read


def test_an_unclear_line_goes_to_review(kit, auto):
    po = auto(scenarios.order("PO-IMG"), [("po.png", picture())], clear=False)
    assert po.state == "needs_review" and "low_confidence" in kit.codes(po)


def test_which_pages_go_to_the_ai():
    both, out = pypdfium2.PdfDocument.new(), io.BytesIO()
    for part in (pdf("digital text"), picture("PDF")):
        both.import_pages(pypdfium2.PdfDocument(part))
    both.save(out)
    layout, seen = eye("from the image")
    got = layout.read(out.getvalue(), "application/pdf")
    assert [(b.n, b.text, b.page, b.ai) for b in got] == [(1, "digital text", 1, False), (2, "from the image", 2, True)] and len(seen) == 1
    assert "ai" not in got[1].position() and got[1].position()["page"] == 2


def test_limits_and_view():
    layout, seen = eye("x")
    r = Reader(layout)
    blocks, view = r.read("a.tif", picture("TIFF", save_all=True, append_images=[Image.new("RGB", (9, 9))]))
    assert [b.page for b in blocks] == [1, 2] and view.startswith(b"%PDF")  # a browser cannot show a TIFF
    assert r.read("a.png", picture(size=(4000, 3000)))[1] is None and seen[-1] == (2000, 1500)
    for name, data, why in (("a.png", b"\x89PNG broken", "corrupt"), ("a.tif", picture("TIFF", save_all=True, append_images=[Image.new("RGB", (9, 9))] * 10), "too many")):
        with pytest.raises(Unreadable, match=why):
            r.read(name, data)
    with pytest.raises(Unreadable, match="no text"):
        Reader(eye("")[0]).read("a.png", picture())


def test_the_request_and_its_failures(kit):
    a, seen = lab(kit, chat(json.dumps({"lines": [{"text": "PO 1", "clear": True}]})), chat("{}"), chat('{"lines": []}', "length"),
                  httpx.Response(400, json={}), httpx.Response(429))
    assert a.read_image(b"jpeg") == [("PO 1", True)]
    system, user = json.loads(seen[0].content)["messages"]
    assert user["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,") and "untrusted" in system["content"]
    for _ in range(3):
        with pytest.raises(Unreadable):
            a.read_image(b"jpeg")
    with pytest.raises(httpx.HTTPStatusError):  # busy: the queue tries again
        a.read_image(b"jpeg")


def test_settings():
    s = Settings(env="local", genailab_api_key="k", _env_file=None)
    assert (s.llm, s.reader) == ("genailab", "genailab")
    with pytest.raises(ValueError, match="PO_READER=genailab is for local use only"):
        Settings(env="staging", reader="genailab", genailab_api_key="k", _env_file=None)
    with pytest.raises(ValueError, match="KEY is required"):
        Settings(env="local", reader="genailab", _env_file=None)
