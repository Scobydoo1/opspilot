import json

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway_svc.main import create_app
from gateway_svc.settings import Settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("PROCESSING_DELAY_MS", "CHAOS_ERROR_RATE", "CACHE_GROWTH_MB_PER_MIN",
              "APP_VARIANT", "OTEL_EXPORTER_OTLP_ENDPOINT", "ORDERS_URL"):
        monkeypatch.delenv(k, raising=False)


class Recorder:
    def __init__(self):
        self.requests: list[httpx.Request] = []


def _make_client(handler, **env_settings):
    """Build a TestClient whose downstream (orders) is a MockTransport."""
    rec = Recorder()

    def wrapped(request: httpx.Request):
        rec.requests.append(request)
        return handler(request)

    settings = Settings.from_env()
    for k, v in env_settings.items():
        setattr(settings, k, v)
    app = create_app(settings, transport=httpx.MockTransport(wrapped))
    return TestClient(app, raise_server_exceptions=False), rec


def _orders_ok(request: httpx.Request):
    if request.url.path == "/health":
        return httpx.Response(200, json={"status": "ok", "service": "orders", "version": "dev"})
    body = json.loads(request.content)
    return httpx.Response(201, json={"id": 1, "item": body["item"], "amount": body["amount"],
                                     "payment_status": "APPROVED",
                                     "request_id": request.headers.get("x-request-id")})


@pytest.fixture
def make_client():
    return _make_client


@pytest.fixture
def orders_ok():
    return _orders_ok
