"""JSON logs with one correlation ID, plus OpenTelemetry to Application Insights.

Never log email content, addresses, prices or tokens: log IDs, codes and counts.
"""
import json
import logging
import sys
from contextlib import contextmanager
from contextvars import ContextVar

correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")
service_name: ContextVar[str] = ContextVar("service_name", default="app")

try:
    from opentelemetry import trace
    _tracer = trace.get_tracer("poauto")
except ImportError:  # pragma: no cover
    _tracer = None

_STD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, r):
        out = {"time": self.formatTime(r), "level": r.levelname, "service": service_name.get(),
               "correlation_id": correlation_id.get(), "message": r.getMessage()}
        out |= {k: v for k, v in r.__dict__.items() if k not in _STD}
        if r.exc_info:
            # Type and place only: exception text can quote email content.
            tb = r.exc_info[2]
            while tb and tb.tb_next:
                tb = tb.tb_next
            out["exception"] = r.exc_info[0].__name__
            out["at"] = f"{tb.tb_frame.f_code.co_filename}:{tb.tb_lineno}" if tb else ""
        return json.dumps(out, default=str)


def without_exception_text(r: logging.LogRecord):
    """Application Insights would store the exception's text, which can quote an email. Keep its type and place."""
    if not r.exc_info:
        return r
    import copy
    out = copy.copy(r)
    out.exception, out.at = r.exc_info[0].__name__, json.loads(JsonFormatter().format(r)).get("at", "")
    out.exc_info = out.exc_text = None
    return out


def setup(service: str, connection_string: str = ""):
    service_name.set(service)
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(logging.INFO)
    for noisy in ("azure", "httpx", "httpcore", "pdfminer", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if connection_string:
        import os
        os.environ.setdefault("OTEL_SERVICE_NAME", f"poauto-{service}")
        from azure.monitor.opentelemetry import configure_azure_monitor
        # Automatic instrumentation stays off: it records URLs, and those can hold search words.
        libs = ("azure_sdk", "django", "fastapi", "flask", "psycopg2", "requests", "urllib", "urllib3")
        configure_azure_monitor(connection_string=connection_string, logger_name="poauto",
                                instrumentation_options={n: {"enabled": False} for n in libs})
        for handler in logging.getLogger("poauto").handlers:
            handler.addFilter(without_exception_text)


@contextmanager
def traced(name: str, correlation: str):
    """Spans of one email share a trace: the trace ID is derived from the correlation ID."""
    token = correlation_id.set(correlation)
    try:
        if _tracer is None:
            yield
            return
        import hashlib
        digest = hashlib.sha256(correlation.encode()).digest()
        parent = trace.SpanContext(trace_id=int.from_bytes(digest[:16]), span_id=int.from_bytes(digest[16:24]),
                                   is_remote=True, trace_flags=trace.TraceFlags(1))
        with _tracer.start_as_current_span(name, context=trace.set_span_in_context(trace.NonRecordingSpan(parent)),
                                           attributes={"correlation_id": correlation}):
            yield
    finally:
        correlation_id.reset(token)


def alert(code: str, **detail):
    """Azure Monitor alert rules match the message 'ALERT <code>'."""
    logging.getLogger("poauto").error("ALERT %s", code, extra=detail)
