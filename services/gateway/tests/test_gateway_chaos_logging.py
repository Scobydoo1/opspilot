import json
import time

from gateway_svc.settings import Settings


def _lines(out):
    return [json.loads(l) for l in out.splitlines() if l.startswith("{")]


def test_chaos_off_by_default(make_client, orders_ok):
    client, _ = make_client(orders_ok)
    for _ in range(5):
        assert client.post("/orders", json={"item": "b", "amount": 1}).status_code == 201


def test_chaos_error_rate_only_business(capsys, make_client, orders_ok):
    client, _ = make_client(orders_ok, chaos_error_rate=1.0)
    r = client.post("/orders", json={"item": "b", "amount": 1})
    assert r.status_code == 500 and r.json() == {"detail": "internal error"}
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    assert client.get("/metrics").status_code == 200
    err = [l for l in _lines(capsys.readouterr().out) if l["level"] == "ERROR"]
    assert err and err[0]["msg"] == "internal error"
    assert "chaos" not in json.dumps(err).lower()


def test_chaos_latency(make_client, orders_ok):
    client, _ = make_client(orders_ok, chaos_latency_ms=500)
    t = time.perf_counter()
    client.post("/orders", json={"item": "b", "amount": 1})
    assert time.perf_counter() - t >= 0.5
    t = time.perf_counter()
    client.get("/health")
    assert time.perf_counter() - t < 0.25  # /health never sleeps; loose bound for noisy CI runners


def test_fault_knobs_have_neutral_env_names(monkeypatch):
    monkeypatch.setenv("PROCESSING_DELAY_MS", "250")
    monkeypatch.setenv("CACHE_GROWTH_MB_PER_MIN", "30")
    s = Settings.from_env()
    assert (s.chaos_latency_ms, s.chaos_memory_mb_per_min) == (250, 30)


def test_buggy_variant_keyerror(capsys, make_client, orders_ok):
    client, _ = make_client(orders_ok, app_variant="buggy")
    r = client.post("/orders", json={"item": "b", "amount": 1})
    assert r.status_code == 500
    err = [l for l in _lines(capsys.readouterr().out) if l["level"] == "ERROR"]
    assert err[0]["msg"] == "unhandled exception"
    assert err[0]["error"] == "KeyError: 'currency'"
    assert client.get("/health").status_code == 200


def test_json_log_keys(capsys, make_client, orders_ok):
    client, _ = make_client(orders_ok)
    r = client.post("/orders", json={"item": "b", "amount": 1})
    lines = _lines(capsys.readouterr().out)
    access = [l for l in lines if l["msg"] == "request"][-1]
    for key in ("ts", "level", "service", "msg", "request_id", "method", "path", "status", "duration_ms"):
        assert key in access
    assert access["service"] == "gateway"
    assert access["request_id"] == r.headers["x-request-id"]
    assert access["path"] == "/orders" and access["status"] == 201
    assert access["ts"].endswith("Z") or "+00:00" in access["ts"]


def test_memory_allocator_updates_gauge():
    from gateway_svc import chaos, observability
    before = len(chaos._HOLD)
    chaos.allocate_chunk("gateway")
    assert len(chaos._HOLD) == before + 1
    val = observability.CHAOS_MEMORY.labels("gateway")._value.get()
    assert val >= 1024 * 1024
    chaos._HOLD.clear()
