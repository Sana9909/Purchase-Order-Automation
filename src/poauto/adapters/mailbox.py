"""Where email comes from and goes to."""
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

log = logging.getLogger("poauto.mailbox")


@dataclass
class Item:
    item_id: str
    raw: bytes
    received_at: datetime


class SendUnclear(Exception):
    """The mail may or may not have gone out."""


class FolderMailbox:
    """Local stand-in: .eml files in inbox/, replies written to sent/."""

    def __init__(self, root: str):
        self.inbox, self.sent = Path(root) / "inbox", Path(root) / "sent"
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.sent.mkdir(parents=True, exist_ok=True)

    def fetch(self, cursor: str | None) -> Iterator[tuple[list[Item], str | None]]:
        yield [Item(f.name, f.read_bytes(), datetime.fromtimestamp(f.stat().st_mtime, timezone.utc))
               for f in sorted(self.inbox.glob("*.eml"))], None

    def send(self, key: str, raw: bytes):
        (self.sent / f"{key}.eml").write_bytes(raw)

    def ensure_subscription(self):
        pass


class GraphMailbox:
    BASE = "https://graph.microsoft.com/v1.0"

    def __init__(self, mailbox: str, credential, public_url: str, client_state: str):
        self.mailbox, self.cred = mailbox, credential
        self.public_url, self.client_state = public_url.rstrip("/"), client_state
        self.http = httpx.Client(timeout=60)

    def _headers(self):
        token = self.cred.get_token("https://graph.microsoft.com/.default").token
        # Immutable IDs survive a move between folders.
        return {"Authorization": f"Bearer {token}", "Prefer": 'IdType="ImmutableId"'}

    def _get(self, url: str, **kw):
        r = self.http.get(url, headers=self._headers(), **kw)
        r.raise_for_status()
        return r

    def fetch(self, cursor: str | None):
        """A delta query, so an email is found even when its notification is lost."""
        start = f"{self.BASE}/users/{self.mailbox}/mailFolders/inbox/messages/delta?$select=id,receivedDateTime"
        url = cursor or start
        while url:
            r = self.http.get(url, headers=self._headers())
            if r.status_code == 410 and url != start:  # the delta token expired: read again from the start, repeats are skipped
                log.warning("delta token expired; full read")
                url = start
                continue
            r.raise_for_status()
            page = r.json()
            items = []
            for m in page["value"]:
                if "@removed" in m:
                    continue
                raw = self.http.get(f"{self.BASE}/users/{self.mailbox}/messages/{m['id']}/$value", headers=self._headers())
                if raw.status_code == 404:
                    continue
                raw.raise_for_status()
                at = m.get("receivedDateTime")
                items.append(Item(m["id"], raw.content, datetime.fromisoformat(at) if at else datetime.now(timezone.utc)))
            url = page.get("@odata.nextLink")
            yield items, url or page.get("@odata.deltaLink")

    def send(self, key: str, raw: bytes):
        import base64
        try:
            r = self.http.post(f"{self.BASE}/users/{self.mailbox}/sendMail",
                               headers={**self._headers(), "Content-Type": "text/plain"}, content=base64.b64encode(raw))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise
        except httpx.TransportError as e:
            raise SendUnclear from e
        if r.status_code >= 500:
            raise SendUnclear(str(r.status_code))
        r.raise_for_status()

    def ensure_subscription(self):
        """Create or renew the change notification. Subscriptions lapse unless renewed."""
        url = f"{self.public_url}/webhooks/graph"
        until = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        mine = [x for x in self._get(f"{self.BASE}/subscriptions").json()["value"] if x["notificationUrl"] == url]
        if mine:
            r = self.http.patch(f"{self.BASE}/subscriptions/{mine[0]['id']}", headers=self._headers(),
                                json={"expirationDateTime": until})
        else:
            r = self.http.post(f"{self.BASE}/subscriptions", headers=self._headers(), json={
                "changeType": "created", "notificationUrl": url, "lifecycleNotificationUrl": url,
                "resource": f"users/{self.mailbox}/mailFolders('inbox')/messages",
                "expirationDateTime": until, "clientState": self.client_state})
        r.raise_for_status()
