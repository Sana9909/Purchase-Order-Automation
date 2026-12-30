"""The hard part: never book a wrong, duplicate or fraudulent order."""
import threading

import pytest
from helpers import message, order_text
from poauto.services import sap_adapter, workflow
from poauto.shared.bus import relay
from poauto.shared.events import Event
from poauto.shared.models import BusMessage, Customer, DeadLetter, MockSapOrder, Outbox, PurchaseOrder, SapCall


def waiting(kit, **kw):
    kit.receive(message(order_text(**kw)))
    po = kit.pos()[-1]
    assert po.state == "awaiting_approval", kit.codes()
    return po


def test_clean_po_needs_approval_then_is_booked_once(kit):
    po = waiting(kit)
    assert kit.sap_orders() == []
    po = kit.approve(po)
    assert po.state == "booked" and po.sap_order == "4500000001"
    (o,) = kit.sap_orders()
    assert (o.customer_id, o.reference, o.data["lines"][0]["quantity"]) == ("C1", "PO-1001", "100.000")


def test_same_po_number_sent_twice_is_stopped(kit):
    waiting(kit)
    kit.receive(message(order_text(), subject="Purchase order again"))
    second = kit.pos()[-1]
    assert second.state == "needs_review" and "duplicate" in kit.codes(second)


def test_duplicate_ignores_case_and_spaces(kit):
    waiting(kit)
    kit.receive(message(order_text(po="po - 1001"), subject="b"))
    assert "duplicate" in kit.codes(kit.pos()[-1])


def test_two_customers_may_use_the_same_po_number(kit):
    waiting(kit)
    kit.receive(message(order_text().replace("Buyer: Acme Tools", "Buyer: Other Ltd"), sender="x@other.test"))
    assert [p.state for p in kit.pos()] == ["awaiting_approval"] * 2


def test_order_keyed_by_hand_is_found_before_simulation(kit):
    with kit.db.begin() as s:
        s.add(MockSapOrder(customer_id="C1", reference="po-1001", data={"lines": []}))
    kit.receive(message(order_text()))
    assert kit.po().state == "needs_review" and "already_in_sap" in kit.codes()


def test_order_keyed_by_hand_after_approval_queue_is_found_before_create(kit):
    po = waiting(kit)
    with kit.db.begin() as s:
        s.add(MockSapOrder(customer_id="C1", reference="PO-1001", data={"lines": []}))
    po = kit.approve(po)
    assert po.state == "needs_review" and "already_in_sap" in kit.codes()
    assert kit.sap.creates == 0


def test_timeout_after_sap_saved_is_booked_without_a_second_order(kit):
    po = waiting(kit)
    kit.sap.fault = "timeout_saved"
    po = kit.approve(po)
    assert po.state == "booked" and len(kit.sap_orders()) == 1 and kit.sap.creates == 1


def test_timeout_and_nothing_saved_goes_to_a_person(kit):
    po = waiting(kit)
    kit.sap.fault = "timeout_unsaved"
    kit.app.cfg.sap_recheck_window_seconds = 0
    try:
        po = kit.approve(po)
    finally:
        kit.app.cfg.sap_recheck_window_seconds = 60
    assert po.state == "needs_review" and "create_unconfirmed" in kit.codes()
    assert kit.sap.creates == 1 and kit.sap_orders() == []
    # The person checks SAP and sends it again on purpose.
    kit.sap.fault = None
    kit.act(workflow.correct, po.id, "ann", [])
    po = kit.approve(kit.po())
    assert po.state == "booked" and len(kit.sap_orders()) == 1


def test_late_save_after_the_window_is_not_booked_again(kit):
    po = waiting(kit)
    kit.sap.fault = "timeout_unsaved"
    kit.app.cfg.sap_recheck_window_seconds = 0
    try:
        po = kit.approve(po)
    finally:
        kit.app.cfg.sap_recheck_window_seconds = 60
    kit.sap.fault = None
    with kit.db() as s:
        kit.sap._save(sap_adapter.order_of(s, po))
    kit.act(workflow.correct, po.id, "ann", [])
    assert "already_in_sap" in kit.codes() and len(kit.sap_orders()) == 1


def test_process_killed_during_create_never_sends_again(kit):
    po = waiting(kit)
    real = kit.sap.create

    def die(order, corr):
        real(order, corr)
        raise KeyboardInterrupt  # the process ends: no code after this line runs
    kit.sap.create = die
    with kit.db.begin() as s:
        workflow.approve(s, po.id, "ann", po.run)
    with pytest.raises(KeyboardInterrupt):
        kit.drain()
    assert kit.all(SapCall, SapCall.operation == "create")[0].outcome == "pending"
    kit.sap.create = real
    with kit.db.begin() as s:  # the lock runs out and another worker picks the message up
        s.query(BusMessage).filter(BusMessage.status == "locked").update({"locked_until": po.created_at})
    kit.drain()
    assert kit.po().state == "booked" and kit.sap.creates == 1 and len(kit.sap_orders()) == 1


def test_create_message_delivered_twice_at_once_books_once(kit):
    po = waiting(kit)
    with kit.db.begin() as s:
        workflow.approve(s, po.id, "ann", po.run)
    with kit.db() as s:
        e = next(Event.model_validate(o.event) for o in s.query(Outbox) if o.event["type"] == "po.create_requested")
    ts = [threading.Thread(target=sap_adapter.create, args=(kit.app, e)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    kit.drain()
    assert kit.sap.creates == 1 and len(kit.sap_orders()) == 1 and kit.po().state == "booked"


def test_sap_down_pauses_without_losing_or_dead_lettering(kit):
    po = waiting(kit)
    kit.sap.fault = "down"
    po = kit.approve(po)
    for _ in range(10):  # more pauses than the delivery limit
        kit.ready()
        kit.drain()
    assert kit.po().state == "creating" and kit.all(DeadLetter) == []
    kit.receive(message(order_text(po="PO-2"), subject="while down"), settle=False)
    assert relay(kit.db, kit.app.bus) >= 1  # email is still accepted
    kit.sap.fault = None
    kit.ready()
    kit.drain()
    assert kit.po(po.id).state == "booked" and kit.pos()[-1].state == "awaiting_approval"


def test_sap_rejection_shows_its_message(kit):
    po = waiting(kit)
    kit.sap.fault = "reject"
    assert kit.approve(po).state == "needs_review" and "sap_rejected" in kit.codes()


def test_double_click_on_approve(kit):
    po = waiting(kit)
    kit.approve(po)
    with pytest.raises(workflow.Refused):
        kit.approve(po)
    assert len(kit.sap_orders()) == 1


def test_shadow_customer_cannot_be_approved(kit):
    po = waiting(kit)
    kit.set(mode="shadow")
    with pytest.raises(workflow.Refused):
        kit.approve(po)


def test_shadow_switched_on_after_approval_still_blocks(kit):
    po = waiting(kit)
    with kit.db.begin() as s:
        workflow.approve(s, po.id, "ann", po.run)
    kit.set(mode="shadow")
    kit.drain()
    assert kit.sap_orders() == [] and "booking_blocked" in kit.codes()


def auto(kit, on=True):
    with kit.db.begin() as s:
        s.get(Customer, "C1").rollout = "auto"
    kit.set(auto_create_enabled=on)


def test_automatic_booking_and_kill_switch(kit):
    auto(kit)
    kit.receive(message(order_text()))
    assert kit.po().state == "booked" and kit.po().auto_booked
    kit.set(auto_create_enabled=False)
    kit.receive(message(order_text(po="PO-2"), subject="2"))
    assert kit.pos()[-1].state == "awaiting_approval"


def test_kill_switch_stops_an_order_already_on_its_way(kit):
    auto(kit)
    kit.sap.fault = None
    kit.receive(message(order_text()), settle=False)
    real = sap_adapter.HANDLERS["po.create_requested"]

    def late(app, e):
        kit.set(auto_create_enabled=False)
        real(app, e)
    sap_adapter.HANDLERS["po.create_requested"] = late
    try:
        kit.drain()
    finally:
        sap_adapter.HANDLERS["po.create_requested"] = real
    assert kit.sap_orders() == [] and "booking_blocked" in kit.codes()


def test_database_refuses_a_second_active_po(kit):
    from sqlalchemy.exc import IntegrityError
    po = waiting(kit)
    with pytest.raises(IntegrityError), kit.db.begin() as s:
        s.add(PurchaseOrder(email_id=po.email_id, source_key="x", state="validating", customer_id="C1", po_key="PO-1001", waivers=[]))
