class Permanent(Exception):
    """Retrying cannot help: dead-letter at once."""


class Pause(Exception):
    """A dependency is down. Hold the queue without using up delivery attempts."""

    def __init__(self, message: str, seconds: float = 60):
        super().__init__(message)
        self.seconds = seconds


def outage(x: Exception, event, hours: float) -> Pause | None:
    """How long to wait when a dependency, not the message, is at fault. After `hours` the message is treated as the
    cause, so that one document that always breaks a service cannot wait for ever."""
    if isinstance(x, Pause):
        return x
    import httpx
    from azure.core.exceptions import ClientAuthenticationError, HttpResponseError, ServiceRequestError, ServiceResponseError
    from sqlalchemy.exc import InterfaceError, OperationalError

    from .models import now
    from .telemetry import alert
    status = x.response.status_code if isinstance(x, httpx.HTTPStatusError) else x.status_code if isinstance(x, HttpResponseError) else None
    down = (isinstance(x, httpx.TransportError | OperationalError | InterfaceError | ConnectionError | TimeoutError
                       | ServiceRequestError | ServiceResponseError | ClientAuthenticationError)
            or (status is not None and (status in (401, 403, 408, 429) or status >= 500)))
    if not down or (now() - event.occurred_at).total_seconds() > hours * 3600:
        return None
    if status != 429:
        alert("dependency_unavailable", error_type=type(x).__name__, status=status)
    return Pause(type(x).__name__, 30)
