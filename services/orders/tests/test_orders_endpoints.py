import pytest
import httpx
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError

from orders_svc import db, observability as obs


def rows(client):
    with client.app.state.engine.connect() as c:
        return c.execute(select(db.orders_table)).mappings().all()


def test_health_never_touches_db(make_client):
    client, _ = make_client()

    @event.listens_for(client.app.state.engine, "before_cursor_execute")
    def _fail(*a, **k):
        raise AssertionError("health touched the db")

    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "service": "orders", "version": "dev"}


def test_ready_ok_with_sqlite(make_client):
    client, _ = make_client()
    assert client.get("/ready").status_code == 200


def test_metrics_exposed(make_client):
    client, _ = make_client()
    client.post("/orders", json={"item": "a", "amount": 2})
    text = client.get("/metrics").text
    assert 'http_requests_total{method="POST",path="/orders",service="orders",status="201"}' in text
    assert "http_request_duration_seconds_bucket" in text
    assert 'db_connection_errors_total{service="orders"}' in text
    assert 'app_cache_bytes{service="orders"}' in text
    assert "# HELP app_cache_bytes Bytes held by the in-process cache" in text
    assert "chaos" not in text.lower()  # metric names and HELP text must not name the fault


def test_post_order_inserts_and_approves(make_client):
    client, reqs = make_client()
    r = client.post("/orders", json={"item": "book", "amount": 9.5}, headers={"X-Request-ID": "rid-1"})
    assert r.status_code == 201
    body = r.json()
    assert body == {"id": 1, "item": "book", "amount": 9.5, "payment_status": "APPROVED", "request_id": "rid-1"}
    assert r.headers["x-request-id"] == "rid-1"
    assert reqs[0].headers["x-request-id"] == "rid-1"
    assert reqs[0].url.path == "/payments"
    row = rows(client)[0]
    assert row["payment_status"] == "APPROVED" and row["request_id"] == "rid-1"


@pytest.mark.parametrize("payload", [{"item": "x", "amount": 0}, {"item": "x", "amount": 1e300},
                                     {"item": "x" * 201, "amount": 1}])
def test_validation_422(make_client, payload):
    client, _ = make_client()
    assert client.post("/orders", json=payload).status_code == 422
    assert rows(client) == []


def test_infinite_amount_is_422(make_client):
    client, _ = make_client()
    r = client.post("/orders", content=b'{"item": "x", "amount": Infinity}', headers={"Content-Type": "application/json"})
    assert r.status_code == 422 and rows(client) == []


def test_large_bodies_are_413(make_client):
    client, _ = make_client()
    r = client.post("/orders", content=b'{"item": "' + b"x" * 20_000 + b'", "amount": 1}',
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and rows(client) == []


def test_payments_5xx_gives_502_row_failed(make_client):
    client, _ = make_client(lambda req: httpx.Response(500, json={}))
    r = client.post("/orders", json={"item": "x", "amount": 3})
    assert r.status_code == 502
    assert r.json() == {"detail": "payments service unavailable"}
    assert rows(client)[0]["payment_status"] == "FAILED"


def test_payments_unreachable_gives_502(make_client, capsys):
    def boom(req):
        raise httpx.ConnectError("connection refused")
    client, _ = make_client(boom)
    assert client.post("/orders", json={"item": "x", "amount": 3}).status_code == 502
    assert rows(client)[0]["payment_status"] == "FAILED"
    assert "downstream call failed" in capsys.readouterr().out


def _break_db(client):
    def _raise(*a, **k):
        raise OperationalError("SELECT", {}, Exception("connection refused"))
    event.listen(client.app.state.engine, "before_cursor_execute", _raise)


def counter():
    return obs.DB_ERRORS.labels("orders")._value.get()


def test_db_failure_gives_503(make_client, capsys):
    client, reqs = make_client()
    _break_db(client)
    before = counter()
    r = client.post("/orders", json={"item": "x", "amount": 3})
    assert r.status_code == 503
    assert r.json() == {"detail": "database unavailable"}
    assert counter() == before + 1
    out = capsys.readouterr().out
    assert "database connection failed" in out and "connection refused" in out
    assert reqs == []


def test_ready_503_on_db_failure(make_client):
    client, _ = make_client()
    _break_db(client)
    before = counter()
    r = client.get("/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "not ready"
    assert counter() == before + 1


def test_pool_timeout_is_db_failure(make_client, capsys):
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    client, reqs = make_client()

    def _raise(*a, **k):
        raise PoolTimeout("QueuePool limit of size 5 overflow 0 reached, connection timed out, timeout 3.00")
    event.listen(client.app.state.engine, "before_cursor_execute", _raise)
    before = counter()
    r = client.post("/orders", json={"item": "x", "amount": 3})
    assert r.status_code == 503 and r.json() == {"detail": "database unavailable"}
    assert counter() == before + 1
    out = capsys.readouterr().out
    assert "database connection failed" in out and "QueuePool limit" in out


def test_integrity_error_is_not_db_unavailable(make_client):
    from sqlalchemy.exc import IntegrityError

    client, _ = make_client()

    def _raise(*a, **k):
        raise IntegrityError("INSERT", {}, Exception("unique violation"))
    event.listen(client.app.state.engine, "before_cursor_execute", _raise)
    before = counter()
    r = client.post("/orders", json={"item": "x", "amount": 3})
    assert r.status_code == 500
    assert counter() == before


def test_bad_request_id_replaced(make_client):
    client, reqs = make_client()
    r = client.post("/orders", json={"item": "x", "amount": 1}, headers={"X-Request-ID": "bad id!"})
    assert r.headers["x-request-id"] != "bad id!" and len(r.headers["x-request-id"]) == 32
    assert reqs[0].headers["x-request-id"] == r.headers["x-request-id"]


def test_pool_timeout_configured():
    from orders_svc.settings import Settings
    assert db.build_engine(Settings.from_env()).pool.timeout() == 3
