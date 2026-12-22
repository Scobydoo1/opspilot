from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import chaos
from . import observability as obs
from .downstream import Downstream
from .settings import Settings


class OrderIn(BaseModel):
    item: str = Field(min_length=1)
    amount: float = Field(gt=0)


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
        return JSONResponse({"status": "not ready", "reason": reason}, status_code=503)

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
