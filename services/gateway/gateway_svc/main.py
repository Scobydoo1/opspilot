from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import chaos
from . import observability as obs
from .downstream import Downstream
from .settings import Settings


MAX_BODY_BYTES = 16_384
MAX_AMOUNT = 1_000_000  # payments stores numeric(19,2); keep every hop's limit the same


class OrderIn(BaseModel):
    item: str = Field(min_length=1, max_length=200)
    # no Infinity/NaN and an upper bound: otherwise a client could make a later hop fail
    # (JSON encoding, the DB column) and raise a 5xx alert with no fault injected
    amount: float = Field(gt=0, le=MAX_AMOUNT, allow_inf_nan=False)


def limit_body(app: FastAPI) -> None:
    """413 for bodies over MAX_BODY_BYTES, before anything reads them; 422 answers
    without echoing the input (an echoed Infinity broke the response into a 500, and a
    200-character limit is no use if the error repeats the 16 KB value)."""
    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        errors = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.middleware("http")
    async def _limit(request: Request, call_next):
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            return JSONResponse({"detail": "request body too large"}, status_code=413)
        return await call_next(request)


def create_app(settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    obs.setup_logging(settings.service, settings.log_level)
    obs.CHAOS_MEMORY.labels(settings.service).set(0)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        chaos.start_memory_allocator(settings.chaos_memory_mb_per_min, settings.service)
        yield
        await app.state.client.aclose()

    app = FastAPI(title="opspilot-gateway", lifespan=lifespan)
    obs.setup_tracing(app, settings.otel_endpoint, settings.otel_service_name)
    app.state.client = Downstream(transport, timeout=5.0)
    limit_body(app)
    obs.install_middleware(app, settings.service)

    def headers() -> dict:
        return {"X-Request-ID": obs.request_id_var.get() or ""}

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": settings.service, "version": settings.version}

    @app.get("/ready")
    async def ready(request: Request):
        try:
            r = await request.app.state.client.get(f"{settings.orders_url}/health", headers=headers(), timeout=2.0)
            if r.status_code == 200:
                return {"status": "ready"}
            reason = f"orders /health returned {r.status_code}"
        except httpx.HTTPError as exc:
            reason = obs.fmt_exc(exc)
        obs.log.warning("not ready", extra={"error": reason})  # logged, not returned: callers get no internals
        return JSONResponse({"status": "not ready"}, status_code=503)

    @app.get("/metrics")
    async def metrics():
        return obs.metrics_response()

    @app.post("/orders")
    async def create_order(order: OrderIn, request: Request):
        short = await chaos.apply_chaos(settings)
        if short is not None:
            return short
        payload = order.model_dump()
        if settings.app_variant == "buggy":
            chaos.buggy_process(payload)
        try:
            r = await request.app.state.client.post(f"{settings.orders_url}/orders", json=payload, headers=headers())
            if not r.is_success:
                raise httpx.HTTPStatusError(f"orders returned {r.status_code}", request=r.request, response=r)
            data = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            obs.log.error("downstream call failed", extra={"error": obs.fmt_exc(exc)})
            return JSONResponse({"detail": "orders service unavailable"}, status_code=502)
        return JSONResponse(data, status_code=r.status_code)

    return app


app = create_app()
