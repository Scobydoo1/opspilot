import json

import httpx
import pytest
from fastapi.testclient import TestClient

from orders_svc.main import create_app
from orders_svc.settings import Settings

MEM_URL = "sqlite+pysqlite:///:memory:"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("PROCESSING_DELAY_MS", "CHAOS_ERROR_RATE", "CACHE_GROWTH_MB_PER_MIN", "APP_VARIANT",
              "OTEL_EXPORTER_OTLP_ENDPOINT", "PAYMENTS_URL", "DATABASE_URL", "DB_STARTUP_TIMEOUT_S"):
        monkeypatch.delenv(k, raising=False)


def _payments_ok(request: httpx.Request):
    body = json.loads(request.content)
    return httpx.Response(201, json={"id": 7, "order_id": body["order_id"], "amount": body["amount"],
                                     "status": "APPROVED"})


@pytest.fixture
def payments_ok():
    return _payments_ok


@pytest.fixture
def make_client():
    """Factory returning (client, recorder-list). Use as a context manager to run lifespan."""
    clients = []

    def factory(handler=_payments_ok, **overrides):
        requests: list[httpx.Request] = []

        def wrapped(req):
            requests.append(req)
            return handler(req)

        settings = Settings.from_env()
        settings.database_url = MEM_URL
        for k, v in overrides.items():
            setattr(settings, k, v)
        app = create_app(settings, transport=httpx.MockTransport(wrapped))
        client = TestClient(app, raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client, requests

    yield factory
    for c in clients:
        c.__exit__(None, None, None)
