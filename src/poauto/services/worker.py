"""Runs one service: its queue, its outbox relay and its timed jobs. All eight share this image."""
import logging
import signal
import threading
import time

from ..shared.bus import relay
from ..shared.errors import Permanent
from ..shared.events import SERVICES, Event
from ..shared.telemetry import alert
from . import attachment, classification, inquiry, mail, po_processing, reporting, sap_adapter, workflow
from .app import App

log = logging.getLogger("poauto.worker")
RETRY_SECONDS = 30
MODULES = {"mail": mail, "classification": classification, "attachment": attachment, "po_processing": po_processing,
           "sap_adapter": sap_adapter, "inquiry": inquiry, "workflow": workflow, "reporting": reporting}
assert set(MODULES) == set(SERVICES)


def handler(app: App, service: str):
    table = MODULES[service].HANDLERS

    def run(e: Event):
        fn = table.get(e.type)
        if fn is None:
            raise Permanent(f"{service} does not handle {e.type}")
        fn(app, e)
    return run


def heartbeat(app: App):
    """An alert fires when this stops, so that total silence is noticed."""
    logging.getLogger("poauto.reporting").info("heartbeat")


def jobs(app: App, service: str) -> list[tuple[float, object]]:
    return {"mail": [(2, mail.poll_when_due), (6 * 3600, mail.renew)],
            "sap_adapter": [(600, sap_adapter.compare_shadow)],
            "reporting": [(60, heartbeat), (300, reporting.check_alerts), (24 * 3600, reporting.purge)]}.get(service, [])


def every(app, seconds, fn, stop: threading.Event):
    while not stop.is_set():
        try:
            fn(app)
        except Exception:
            log.exception("job failed", extra={"job": fn.__name__})
            alert("job_failed", job=fn.__name__)
            stop.wait(RETRY_SECONDS)
        stop.wait(seconds)


def relay_loop(app: App, stop: threading.Event):
    while not stop.is_set():
        try:
            if relay(app.db, app.bus):
                continue
        except Exception:
            log.exception("outbox relay failed")
            stop.wait(5)
        stop.wait(0.5)


def run(app: App, services: list[str], stop: threading.Event | None = None):
    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
    if not app.cfg.consumers_enabled:  # a staging slot: healthy, but it touches no live mail, queue or reply
        log.warning("consumers are disabled")
        stop.wait()
        return
    threads = [threading.Thread(target=relay_loop, args=(app, stop), daemon=True)]
    for svc in services:
        threads += [threading.Thread(target=consume, args=(app, svc, stop), daemon=True)
                    for _ in range(1 if svc == "sap_adapter" else app.cfg.concurrency)]
        threads += [threading.Thread(target=every, args=(app, sec, fn, stop), daemon=True) for sec, fn in jobs(app, svc)]
    for t in threads:
        t.start()
    stop.wait()
    deadline = time.monotonic() + 90  # finish the message in hand
    for t in threads:
        t.join(max(0, deadline - time.monotonic()))


def consume(app, svc, stop):
    while not stop.is_set():
        try:
            app.bus.run(svc, handler(app, svc), stop.is_set)
        except Exception:
            log.exception("consumer failed; restarting")
            stop.wait(5)


def drain(app: App, limit: int = 2000):
    """Tests: run every service until nothing is ready."""
    for _ in range(limit):
        worked = relay(app.db, app.bus)
        for svc in SERVICES:
            worked += app.bus.process_one(svc, handler(app, svc))
        if not worked:
            return
    raise AssertionError("events did not settle")
