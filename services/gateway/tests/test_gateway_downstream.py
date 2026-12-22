"""The downstream client never lets a call wait inside httpx's own pool, and never
lets a timeout or cancellation reach httpx while it holds a connection.

Why: with httpcore 1.0.9, a call that waits in the pool queue and times out (or is
cancelled) just as the pool opens a new connection for it leaves that connection in
the pool for good, stuck in CONNECTING. INC-19 on the kind cluster (80 rps against a
CPU-starved payments) leaked all 100 slots; the gateway then answered every call
with PoolTimeout, with no traffic at all, until it was restarted."""

import asyncio

import httpx
import pytest

from gateway_svc.downstream import Downstream


def _gated(release: asyncio.Event, counts: dict):
    async def handler(request: httpx.Request):
        counts["now"] += 1
        counts["peak"] = max(counts["peak"], counts["now"])
        try:
            await release.wait()
        finally:
            counts["now"] -= 1
        counts["done"] += 1
        return httpx.Response(200, json={"ok": True})
    return handler


def test_calls_beyond_the_slots_give_up_without_reaching_the_pool():
    async def main():
        release, counts = asyncio.Event(), {"now": 0, "peak": 0, "done": 0}
        ds = Downstream(transport=httpx.MockTransport(_gated(release, counts)), slots=2, timeout=0.2)
        calls = [asyncio.create_task(ds.get("http://orders:8001/health")) for _ in range(5)]
        await asyncio.sleep(0.5)  # the three extra calls give up after their 0.2 s wait
        release.set()
        results = await asyncio.gather(*calls, return_exceptions=True)
        ok = [r for r in results if isinstance(r, httpx.Response)]
        busy = [r for r in results if isinstance(r, httpx.PoolTimeout)]
        assert counts["peak"] == 2 and len(ok) == 2 and len(busy) == 3
        assert "2 downstream connections busy" in str(busy[0])
        # every slot came back: a new call goes straight through
        assert (await ds.get("http://orders:8001/health", timeout=0.2)).status_code == 200
        await ds.aclose()

    asyncio.run(main())


def test_httpx_is_never_given_a_pool_timeout():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200)

    async def main():
        ds = Downstream(transport=httpx.MockTransport(handler), timeout=5.0)
        await ds.get("http://orders:8001/health", timeout=2.0)
        await ds.post("http://orders:8001/orders", json={"item": "x"})
        await ds.aclose()

    asyncio.run(main())
    assert [t["pool"] for t in seen] == [None, None]
    assert [t["read"] for t in seen] == [2.0, 5.0]


def test_a_cancelled_caller_does_not_cancel_the_call_holding_a_connection():
    async def main():
        release, counts = asyncio.Event(), {"now": 0, "peak": 0, "done": 0}
        ds = Downstream(transport=httpx.MockTransport(_gated(release, counts)), slots=1, timeout=1.0)
        caller = asyncio.create_task(ds.post("http://orders:8001/orders", json={}))
        await asyncio.sleep(0.05)
        caller.cancel()  # e.g. the client hung up
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert counts["now"] == 1  # the call itself is still running
        release.set()
        r = await ds.get("http://orders:8001/health", timeout=1.0)  # and its slot comes back
        assert r.status_code == 200 and counts["done"] == 2
        await ds.aclose()

    asyncio.run(main())
