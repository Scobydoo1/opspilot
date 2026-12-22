import httpx
import pytest


def test_health_shape_and_never_calls_orders(make_client, orders_ok):
    client, rec = make_client(orders_ok)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "service": "gateway", "version": "dev"}
    assert rec.requests == []


def test_ready_ok_when_orders_healthy(make_client, orders_ok):
    client, rec = make_client(orders_ok)
    r = client.get("/ready")
    assert r.status_code == 200
    assert rec.requests[0].url.path == "/health"


def test_ready_503_when_orders_unhealthy(make_client, orders_ok, capsys):
    client, _ = make_client(lambda req: httpx.Response(503, json={}))
    r = client.get("/ready")
    assert r.status_code == 503
    assert r.json() == {"status": "not ready"}  # the reason goes to the log, not to callers
    assert "orders /health returned 503" in capsys.readouterr().out


def test_ready_503_when_orders_unreachable(make_client, orders_ok, capsys):
    def boom(req):
        raise httpx.ConnectError("connection refused")
    client, _ = make_client(boom)
    r = client.get("/ready")
    assert r.status_code == 503
    assert "connection refused" not in r.text
    assert "connection refused" in capsys.readouterr().out


def test_metrics_exposed(make_client, orders_ok):
    client, _ = make_client(orders_ok)
    client.post("/orders", json={"item": "a", "amount": 1})
    text = client.get("/metrics").text
    assert 'http_requests_total{method="POST",path="/orders",service="gateway",status="201"}' in text
    assert "http_request_duration_seconds_bucket" in text
    assert 'le="0.005"' in text and 'le="10.0"' in text
    assert 'app_cache_bytes{service="gateway"}' in text
    assert "# HELP app_cache_bytes Bytes held by the in-process cache" in text
    assert "chaos" not in text.lower()  # metric names and HELP text must not name the fault


def test_post_order_happy_path_and_request_id_forwarded(make_client, orders_ok):
    client, rec = make_client(orders_ok)
    r = client.post("/orders", json={"item": "book", "amount": 12.5})
    assert r.status_code == 201
    body = r.json()
    assert body["item"] == "book" and body["payment_status"] == "APPROVED"
    rid = r.headers["x-request-id"]
    assert rid
    assert rec.requests[0].headers["x-request-id"] == rid
    assert rec.requests[0].url.path == "/orders"


def test_incoming_request_id_reused(make_client, orders_ok):
    client, rec = make_client(orders_ok)
    r = client.post("/orders", json={"item": "b", "amount": 1}, headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"
    assert rec.requests[0].headers["x-request-id"] == "abc123"


def test_orders_5xx_gives_502(make_client, orders_ok):
    client, _ = make_client(lambda req: httpx.Response(500, json={"detail": "x"}))
    r = client.post("/orders", json={"item": "b", "amount": 1})
    assert r.status_code == 502
    assert r.json() == {"detail": "orders service unavailable"}


def test_orders_unreachable_gives_502(capsys, make_client, orders_ok):
    def boom(req):
        raise httpx.ConnectError("connection refused")
    client, _ = make_client(boom)
    r = client.post("/orders", json={"item": "b", "amount": 1})
    assert r.status_code == 502
    assert "downstream call failed" in capsys.readouterr().out


@pytest.mark.parametrize("payload", [{"item": "b", "amount": 0}, {"item": "b", "amount": -2},
                                     {"item": "", "amount": 1}, {"amount": 1},
                                     {"item": "b", "amount": 1e300}, {"item": "b", "amount": 1_000_001},
                                     {"item": "x" * 201, "amount": 1}])
def test_validation_422(payload, make_client, orders_ok):
    client, rec = make_client(orders_ok)
    assert client.post("/orders", json=payload).status_code == 422
    assert rec.requests == []


@pytest.mark.parametrize("raw", [b'{"item": "b", "amount": Infinity}', b'{"item": "b", "amount": NaN}'])
def test_infinite_amounts_are_422_not_502(raw, make_client, orders_ok):
    # audit L4: Infinity passed gt=0, then failed JSON encoding on the way to orders and became a 502
    client, rec = make_client(orders_ok)
    r = client.post("/orders", content=raw, headers={"Content-Type": "application/json"})
    assert r.status_code == 422 and rec.requests == []


def test_large_bodies_are_413(make_client, orders_ok):
    client, rec = make_client(orders_ok)
    r = client.post("/orders", content=b'{"item": "' + b"x" * 20_000 + b'", "amount": 1}',
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and rec.requests == []


def test_orders_non_json_body_gives_502(make_client, orders_ok, capsys):
    client, _ = make_client(lambda req: httpx.Response(201, content=b"<html>oops</html>"))
    r = client.post("/orders", json={"item": "b", "amount": 1})
    assert r.status_code == 502
    assert r.json() == {"detail": "orders service unavailable"}
    assert "downstream call failed" in capsys.readouterr().out


def test_orders_4xx_gives_502(make_client, orders_ok):
    client, _ = make_client(lambda req: httpx.Response(404, json={"detail": "x"}))
    assert client.post("/orders", json={"item": "b", "amount": 1}).status_code == 502


import pytest


@pytest.mark.parametrize("bad", ["x" * 65, "a b", "a;b"])
def test_bad_request_id_replaced(make_client, orders_ok, bad):
    client, rec = make_client(orders_ok)
    r = client.post("/orders", json={"item": "b", "amount": 1}, headers={"X-Request-ID": bad})
    rid = r.headers["x-request-id"]
    assert rid != bad and len(rid) == 32
    assert rec.requests[0].headers["x-request-id"] == rid


def test_request_id_64_chars_ok(make_client, orders_ok):
    client, _ = make_client(orders_ok)
    rid = "a-_" * 21 + "z"
    r = client.get("/health", headers={"X-Request-ID": rid})
    assert r.headers["x-request-id"] == rid
