import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from orders_svc import chaos, db, observability as obs
from orders_svc.main import create_app
from orders_svc.settings import Settings


def test_startup_timeout_exits_1(capsys, tmp_path):
    s = Settings.from_env()
    s.database_url = f"sqlite:///{tmp_path.as_posix()}/missing_dir/x.db"
    s.db_startup_timeout_s = 1
    s.hard_exit = False
    app = create_app(s)

    async def run():
        async with app.router.lifespan_context(app):
            pass

    t = time.perf_counter()
    with pytest.raises(SystemExit) as ei:
        asyncio.run(run())
    assert ei.value.code == 1
    assert time.perf_counter() - t < 5
    lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]
    assert any(l["msg"] == "database connection failed" and l["level"] == "ERROR" and l["error"] for l in lines)


def test_init_db_retries_then_succeeds(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.exc import OperationalError
    engine = create_engine("sqlite+pysqlite:///:memory:")
    calls = {"n": 0}
    real = db.metadata.create_all

    def flaky(e):
        calls["n"] += 1
        if calls["n"] < 3:
            raise OperationalError("x", {}, Exception("connection refused"))
        return real(e)

    monkeypatch.setattr(db.metadata, "create_all", flaky)
    sleeps = []
    db.init_db(engine, 20, sleep=sleeps.append)
    assert calls["n"] == 3 and sleeps == [1, 1]


def test_postgres_url_built_from_env(monkeypatch):
    monkeypatch.setenv("DB_HOST", "dbhost")
    monkeypatch.setenv("DB_PASSWORD", "p@ss")
    monkeypatch.setenv("DB_POOL_SIZE", "3")
    e = db.build_engine(Settings.from_env())
    assert e.url.host == "dbhost" and e.url.drivername == "postgresql+psycopg"
    assert e.pool.size() == 3


def test_chaos_error_rate_only_business(make_client, capsys):
    client, _ = make_client(chaos_error_rate=1.0)
    r = client.post("/orders", json={"item": "x", "amount": 1})
    assert r.status_code == 500 and r.json() == {"detail": "internal error"}
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    out = capsys.readouterr().out
    assert "chaos" not in out.lower()


def test_chaos_latency(make_client):
    client, _ = make_client(chaos_latency_ms=500)
    t = time.perf_counter()
    client.post("/orders", json={"item": "x", "amount": 1})
    assert time.perf_counter() - t >= 0.5
    t = time.perf_counter()
    client.get("/health")
    assert time.perf_counter() - t < 0.25  # /health never sleeps; loose bound for noisy CI runners


def test_fault_knobs_have_neutral_env_names(monkeypatch):
    monkeypatch.setenv("PROCESSING_DELAY_MS", "250")
    monkeypatch.setenv("CACHE_GROWTH_MB_PER_MIN", "30")
    s = Settings.from_env()
    assert (s.chaos_latency_ms, s.chaos_memory_mb_per_min) == (250, 30)


def test_buggy_variant(make_client, capsys):
    client, calls = make_client(app_variant="buggy")
    assert client.post("/orders", json={"item": "x", "amount": 1}).status_code == 500
    # the bug hits after the payment call, so payments still sees the traffic
    assert len(calls) == 1 and calls[0].url.path == "/payments"
    lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]
    err = [l for l in lines if l["level"] == "ERROR"][0]
    assert err["msg"] == "unhandled exception" and err["error"] == "KeyError: 'currency'"
    assert client.get("/health").status_code == 200


def test_memory_allocator_gauge():
    chaos._HOLD.clear()
    chaos.allocate_chunk("orders")
    chaos.allocate_chunk("orders")
    assert obs.CHAOS_MEMORY.labels("orders")._value.get() >= 2 * 1024 * 1024
    chaos._HOLD.clear()


def test_memory_allocator_thread_runs(monkeypatch):
    chaos._HOLD.clear()
    ticks = []

    import threading
    stop = threading.Event()

    def fake_sleep(sec):
        ticks.append(sec)
        if len(ticks) >= 3:
            stop.set()

    t = chaos.start_memory_allocator(60, "orders", sleep=fake_sleep, stop=stop)
    t.join(2)
    assert ticks[0] == 1.0 and len(chaos._HOLD) == 3
    chaos._HOLD.clear()
