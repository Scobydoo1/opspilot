import os
import sys
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import insert, update
from sqlalchemy.engine import Engine

from . import chaos, db
from . import observability as obs
from .downstream import Downstream
from .settings import Settings

DB_DOWN = {"detail": "database unavailable"}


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


def create_app(settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None,
               engine: Engine | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    obs.setup_logging(settings.service, settings.log_level)
    obs.CHAOS_MEMORY.labels(settings.service).set(0)
    engine = engine or db.build_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            await run_in_threadpool(db.init_db, engine, settings.db_startup_timeout_s)
        except SystemExit as exc:
            if settings.hard_exit:
                sys.stdout.flush()
                os._exit(exc.code if isinstance(exc.code, int) else 1)
            raise
        chaos.start_memory_allocator(settings.chaos_memory_mb_per_min, settings.service)
        yield
        await app.state.client.aclose()
        engine.dispose()

    app = FastAPI(title="opspilot-orders", lifespan=lifespan)
    obs.setup_tracing(app, settings.otel_endpoint, settings.otel_service_name, engine=engine)
    app.state.client = Downstream(transport, timeout=5.0)
    app.state.engine = engine
    limit_body(app)
    obs.install_middleware(app, settings.service)

    def insert_order(item: str, amount: float, rid: str | None) -> int:
        with engine.begin() as c:
            res = c.execute(insert(db.orders_table).values(
                item=item, amount=amount, payment_status="PENDING", request_id=rid))
            return res.inserted_primary_key[0]

    def set_status(order_id: int, status: str) -> None:
        with engine.begin() as c:
            c.execute(update(db.orders_table).where(db.orders_table.c.id == order_id).values(payment_status=status))

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": settings.service, "version": settings.version}

    @app.get("/ready")
    async def ready():
        try:
            await run_in_threadpool(db.ping, engine)
        except db.CONNECTION_ERRORS as exc:
            db.record_db_error(exc)
            return JSONResponse({"status": "not ready", "reason": obs.fmt_exc(getattr(exc, "orig", None) or exc)}, status_code=503)
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics():
        return obs.metrics_response()

    @app.post("/orders")
    async def create_order(order: OrderIn, request: Request):
        short = await chaos.apply_chaos(settings)
        if short is not None:
            return short
        rid = obs.request_id_var.get()
        try:
            order_id = await run_in_threadpool(insert_order, order.item, order.amount, rid)
        except db.CONNECTION_ERRORS as exc:
            db.record_db_error(exc)
            return JSONResponse(DB_DOWN, status_code=503)

        status = "FAILED"
        try:
            r = await request.app.state.client.post(
                f"{settings.payments_url}/payments", json={"order_id": order_id, "amount": order.amount},
                headers={"X-Request-ID": rid or ""})
            if r.status_code >= 500:
                raise httpx.HTTPStatusError(f"payments returned {r.status_code}", request=r.request, response=r)
            if r.status_code == 201:
                payment = r.json()
                status = payment.get("status", "APPROVED")
                if settings.app_variant == "buggy":
                    # bad deploy: reads a field payments never returns (after the
                    # payment call, so payments still sees traffic - INC-12)
                    chaos.buggy_process(payment)
        except httpx.HTTPError as exc:
            obs.log.error("downstream call failed", extra={"error": obs.fmt_exc(exc)})
            await _safe_set_status(set_status, order_id, "FAILED")
            return JSONResponse({"detail": "payments service unavailable"}, status_code=502)

        try:
            await run_in_threadpool(set_status, order_id, status)
        except db.CONNECTION_ERRORS as exc:
            db.record_db_error(exc)
            return JSONResponse(DB_DOWN, status_code=503)
        return JSONResponse({"id": order_id, "item": order.item, "amount": order.amount,
                             "payment_status": status, "request_id": rid}, status_code=201)

    return app


async def _safe_set_status(fn, order_id: int, status: str) -> None:
    try:
        await run_in_threadpool(fn, order_id, status)
    except db.CONNECTION_ERRORS as exc:
        db.record_db_error(exc)


app = create_app()
