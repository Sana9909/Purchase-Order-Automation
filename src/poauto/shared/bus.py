"""One queue per service. Both buses give at-least-once delivery, ordering per email, retry and dead-lettering."""
import logging
import time
import uuid
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from .errors import Permanent, outage
from .events import Event
from .models import BusMessage, DeadLetter, Outbox, now
from .telemetry import alert, traced

log = logging.getLogger("poauto.bus")
Handler = Callable[[Event], None]


def backoff(deliveries: int) -> float:
    return min(600, 2 ** deliveries * 2)


def record_dead_letter(db, service: str, event: dict, error: str):
    with db.begin() as s:
        s.add(DeadLetter(service=service, event=event, error=error))
    alert("dead_letter", service=service, event_type=event.get("type"), error_type=error)


def relay(db: sessionmaker[Session], bus, limit: int = 100) -> int:
    """Publish due outbox rows. A crash after publishing repeats them, which consumers tolerate."""
    with db.begin() as s:
        rows = s.scalars(select(Outbox).where(Outbox.published_at.is_(None), Outbox.available_at <= now())
                         .order_by(Outbox.seq).limit(limit).with_for_update(skip_locked=True)).all()
        for r in rows:
            bus.publish(Event.model_validate(r.event))
            r.published_at = now()
        return len(rows)


class PostgresBus:
    def __init__(self, db: sessionmaker[Session], max_deliveries: int = 6, lock_seconds: int = 300, outage_hours: float = 6):
        self.db, self.max_deliveries, self.lock_seconds, self.outage_hours = db, max_deliveries, lock_seconds, outage_hours

    def publish(self, e: Event):
        with self.db.begin() as s:
            for service in e.targets():
                s.execute(insert(BusMessage).values(service=service, event_id=e.id, key=str(e.email_id),
                                                    event=e.model_dump(mode="json")).on_conflict_do_nothing())

    def _take(self, service: str):
        with self.db.begin() as s:
            # Only the oldest unfinished message of each email is eligible, which keeps order per email.
            row = s.scalars(select(BusMessage).from_statement(text("""
                SELECT m.* FROM bus_messages m
                WHERE m.service = :svc AND m.available_at <= now()
                  AND (m.status = 'ready' OR (m.status = 'locked' AND m.locked_until < now()))
                  AND NOT EXISTS (SELECT 1 FROM bus_messages o WHERE o.service = m.service AND o.key = m.key
                                  AND o.id < m.id AND o.status IN ('ready','locked'))
                ORDER BY m.id LIMIT 1 FOR UPDATE SKIP LOCKED""")), {"svc": service}).first()
            if row is None:
                return None
            row.status, row.lock_token = "locked", str(uuid.uuid4())
            row.locked_until = now() + timedelta(seconds=self.lock_seconds)
            row.deliveries += 1
            s.flush()
            s.expunge(row)
            return row

    def _settle(self, m: BusMessage, **values):
        with self.db.begin() as s:
            s.execute(update(BusMessage).where(BusMessage.id == m.id, BusMessage.lock_token == m.lock_token)
                      .values(locked_until=None, **values))

    def process_one(self, service: str, handler: Handler) -> bool:
        m = self._take(service)
        if m is None:
            return False
        if m.deliveries > self.max_deliveries:  # the process died each time it handled this message
            record_dead_letter(self.db, service, m.event, "crash_loop")
            self._settle(m, status="dead")
            return True
        e = Event.model_validate(m.event)
        with traced(f"{service} {e.type}", e.correlation_id):
            try:
                handler(e)
                self._settle(m, status="done")
            except Exception as x:
                p = outage(x, e, self.outage_hours)
                if not p:
                    self._failed(service, m, e, x)
                    return True
                log.warning("queue paused", extra={"seconds": p.seconds, "error_type": type(x).__name__})
                self._settle(m, status="ready", deliveries=m.deliveries - 1,
                             available_at=now() + timedelta(seconds=p.seconds))
        return True

    def _failed(self, service: str, m: BusMessage, e: Event, x: Exception):
        if isinstance(x, Permanent) or m.deliveries >= self.max_deliveries:
            log.exception("message dead-lettered", extra={"event_type": e.type})
            record_dead_letter(self.db, service, m.event, type(x).__name__)
            self._settle(m, status="dead")
        else:
            log.exception("message will be retried", extra={"event_type": e.type, "delivery": m.deliveries})
            self._settle(m, status="ready", available_at=now() + timedelta(seconds=backoff(m.deliveries)))

    def run(self, service: str, handler: Handler, stop: Callable[[], bool]):
        while not stop():
            if not self.process_one(service, handler):
                time.sleep(0.5)


class ServiceBusBus:
    """Azure Service Bus: a session-enabled queue per service, named after it."""
    IDLE = 0.2  # seconds to wait for another message of the same email before taking the next email

    def __init__(self, db, namespace: str, credential, max_deliveries: int = 6, outage_hours: float = 6):
        from azure.servicebus import ServiceBusClient
        self.db, self.max_deliveries, self.outage_hours = db, max_deliveries, outage_hours
        self.client = ServiceBusClient(namespace, credential, retry_total=5)
        self.senders: dict = {}

    def publish(self, e: Event):
        from azure.servicebus import ServiceBusMessage
        for service in e.targets():
            q = service.replace("_", "-")
            sender = self.senders.get(q) or self.senders.setdefault(q, self.client.get_queue_sender(q))
            sender.send_messages(ServiceBusMessage(e.model_dump_json(), message_id=e.id, session_id=str(e.email_id),
                                                   correlation_id=e.correlation_id, subject=e.type))

    def run(self, service: str, handler: Handler, stop: Callable[[], bool]):
        from azure.servicebus import NEXT_AVAILABLE_SESSION, AutoLockRenewer
        from azure.servicebus.exceptions import OperationTimeoutError
        q = service.replace("_", "-")
        with AutoLockRenewer(max_lock_renewal_duration=3600) as renewer:
            while not stop():
                try:
                    with self.client.get_queue_receiver(q, session_id=NEXT_AVAILABLE_SESSION, max_wait_time=5) as r:
                        renewer.register(r, r.session)
                        # Iterating over the receiver would wait the full 5 seconds after each email's last message.
                        found = r.receive_messages(max_message_count=1, max_wait_time=5)
                        while found:
                            wait = self._handle(service, handler, r, found[0], stop)
                            if wait:
                                self._sleep(wait, stop)
                            if stop():
                                break
                            found = r.receive_messages(max_message_count=1, max_wait_time=self.IDLE)
                except OperationTimeoutError:
                    continue  # no session had work
                except Exception:
                    log.exception("receiver failed; reconnecting")
                    self._sleep(5, stop)

    @staticmethod
    def _sleep(seconds: float, stop):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not stop():
            time.sleep(0.5)

    def _handle(self, service, handler, r, m, stop=lambda: False) -> float:
        e = Event.model_validate_json(str(m))
        deliveries = (m.delivery_count or 0) + 1
        if deliveries > 2 * self.max_deliveries:  # the process died each time it handled this message
            record_dead_letter(self.db, service, e.model_dump(mode="json"), "crash_loop")
            r.dead_letter_message(m, reason="crash_loop")
            return 0
        with traced(f"{service} {e.type}", e.correlation_id):
            while True:
                try:
                    handler(e)
                    r.complete_message(m)
                    return 0
                except Exception as x:
                    if p := outage(x, e, self.outage_hours):
                        # Hold the message and its session lock (the renewer keeps both) while the dependency is down.
                        log.warning("queue paused", extra={"seconds": p.seconds, "error_type": type(x).__name__})
                        self._sleep(p.seconds, stop)
                        if not stop():
                            continue
                        r.abandon_message(m)
                        return 0
                    if isinstance(x, Permanent) or deliveries >= self.max_deliveries:
                        log.exception("message dead-lettered", extra={"event_type": e.type})
                        record_dead_letter(self.db, service, e.model_dump(mode="json"), type(x).__name__)
                        r.dead_letter_message(m, reason=type(x).__name__)
                        return 0
                    log.exception("message will be retried", extra={"event_type": e.type, "delivery": deliveries})
                    r.abandon_message(m)
                    return backoff(deliveries)
