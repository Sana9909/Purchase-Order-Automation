"""Runs the whole app for the browser tests, in an empty folder, with stand-ins and extra sample orders.

It stops by itself when its input closes, so PostgreSQL is shut down cleanly even if the test run is killed.
"""
import os
import signal
import sys
import threading
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

from poauto.dev import run_dev
from poauto.shared.models import now

# One order for each test that changes one, so that tests cannot disturb each other. All of these pass every check.
ORDERS = ["E2E-APPROVE", "E2E-BACK", "E2E-REJECT", "E2E-CLOSED", "E2E-LOCK", "E2E-ROLES", "E2E-EDIT", "E2E-SHADOW"]


def seed(inbox: Path):
    due = f"{now() + timedelta(days=45):%d.%m.%Y}"
    for po in ORDERS:
        m = EmailMessage()
        m["Authentication-Results"] = "local.test; dmarc=pass"
        m["From"], m["To"] = "Purchasing <purchasing@acme.example>", "orders@local.test"
        m["Subject"], m["Message-ID"] = f"Purchase order {po}", f"<{po}@acme.example>"
        m.set_content("Please see our purchase order attached.")
        rows = [f"PO number;{po}", "Ship to;Acme Tools, 1 Main Street, Hamburg", "Currency;EUR", f"Delivery date;{due}",
                "Item;Qty;Unit;Price;Amount", "BOLT-10;400;EA;2,50;1000,00", "Total;1000,00"]
        m.add_attachment("\n".join(rows).encode(), maintype="application", subtype="octet-stream", filename=f"{po}.csv")
        (inbox / f"{po}.eml").write_bytes(m.as_bytes())


def stop_with_parent():
    sys.stdin.read()
    signal.raise_signal(signal.SIGINT)


if __name__ == "__main__":
    port, folder = int(sys.argv[1]), Path(sys.argv[2])
    os.chdir(folder)
    os.environ["PO_LLM"] = "rules"  # never send test data to a real AI
    inbox = Path(".data/mailbox/inbox")
    inbox.mkdir(parents=True, exist_ok=True)
    seed(inbox)
    threading.Thread(target=stop_with_parent, daemon=True).start()
    try:
        run_dev(port, scenarios=False)
    except KeyboardInterrupt:
        pass
