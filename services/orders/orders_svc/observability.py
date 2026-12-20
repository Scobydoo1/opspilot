"""Metrics, JSON logging, request-id middleware and optional OpenTelemetry."""
import contextvars
import json
import logging
import sys
import re
import time
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

SERVICE = "orders"
LOGGER_NAME = "opspilot"
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)

# Own registry (not the global default) so that two services imported in one
# test process do not collide on metric names.
REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests",
                        ["service", "method", "path", "status"], registry=REGISTRY)
HTTP_DURATION = Histogram("http_request_duration_seconds", "HTTP request duration",
                          ["service", "method", "path"], buckets=BUCKETS, registry=REGISTRY)
CHAOS_MEMORY = Gauge("chaos_memory_allocated_bytes", "Memory retained by the chaos allocator",
                     ["service"], registry=REGISTRY)

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
_tracing_on = False
_RID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_EXTRA_KEYS = ("method", "path", "status", "duration_ms", "error")


def fmt_exc(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _trace_id() -> str | None:
    if not _tracing_on:
        return None
    from opentelemetry import trace
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self.service,
            "msg": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            out["request_id"] = rid
        tid = _trace_id()
        if tid:
            out["trace_id"] = tid
        for k in _EXTRA_KEYS:
            if k in record.__dict__:
                out[k] = record.__dict__[k]
        return json.dumps(out, default=str)


class _StdoutHandler(logging.StreamHandler):
    """Resolves sys.stdout at emit time so output capture works."""

    def __init__(self):
        super().__init__(sys.stdout)

    @property
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, _value):
        pass


def setup_logging(service: str, level: str = "INFO") -> logging.Logger:
    log = logging.getLogger(LOGGER_NAME)
    for h in list(log.handlers):
        log.removeHandler(h)
    handler = _StdoutHandler()
    handler.setFormatter(JsonFormatter(service))
    log.addHandler(handler)
    log.setLevel(level)
    log.propagate = False
    return log


log = logging.getLogger(LOGGER_NAME)


def install_middleware(app: FastAPI, service: str) -> None:
    @app.middleware("http")
    async def observe(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if _RID_RE.fullmatch(incoming) else uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception as exc:  # unhandled error in an endpoint
                log.error("unhandled exception", extra={"error": fmt_exc(exc)})
                response = JSONResponse({"detail": "internal error"}, status_code=500)
            response.headers["X-Request-ID"] = rid
            elapsed = time.perf_counter() - start
            route = request.scope.get("route")
            path = getattr(route, "path", None) or "unmatched"
            if path != "/metrics":
                HTTP_REQUESTS.labels(service, request.method, path, str(response.status_code)).inc()
                HTTP_DURATION.labels(service, request.method, path).observe(elapsed)
                log.info("request", extra={"method": request.method, "path": path,
                                           "status": response.status_code,
                                           "duration_ms": round(elapsed * 1000, 2)})
            return response
        finally:
            request_id_var.reset(token)


def metrics_response():
    from fastapi import Response
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


def setup_tracing(app: FastAPI, endpoint: str, service_name: str, engine=None) -> bool:
    """Enable OTLP/HTTP tracing when an endpoint is configured."""
    global _tracing_on
    if not endpoint:
        return False
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces")))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app)
    HTTPXClientInstrumentor().instrument()
    if engine is not None:
        try:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
            SQLAlchemyInstrumentor().instrument(engine=engine)
        except Exception as exc:  # tracing must never stop the service from starting
            log.warning("sqlalchemy tracing disabled", extra={"error": fmt_exc(exc)})
    _tracing_on = True
    return True


DB_ERRORS = Counter("db_connection_errors_total", "Database connection errors", ["service"], registry=REGISTRY)
DB_ERRORS.labels(SERVICE).inc(0)
