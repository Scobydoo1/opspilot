"""Downstream HTTP client that never lets a call wait inside httpx's own pool.

Why: with httpcore 1.0.9 (the latest release), a call that waits in the pool queue
and times out, or is cancelled, just as the pool opens a new connection for it
leaves that connection in the pool for good, stuck in CONNECTING: never used,
never idle, never closed, yet counted toward max_connections. On the kind cluster
INC-19 (80 rps against a CPU-starved payments) leaked all 100 slots in about a
minute; afterwards the service answered every call with PoolTimeout, with no
traffic at all, until it was restarted.

So a call first takes one of our own slots (as many as the pool has connections,
so httpx never queues a call), httpx is never given a pool timeout, and the call
runs shielded: a caller that is cancelled (the client hung up) stops waiting, but
the call finishes on its own, bounded by its timeout, and then frees its slot.
A call that cannot get a slot in time fails with httpx.PoolTimeout without
touching the pool.

This file is the same in gateway_svc and orders_svc (each image ships only its own
package); tests/test_service_downstream_copies.py keeps the two identical.
"""

from __future__ import annotations

import asyncio

import httpx

MAX_CONNECTIONS = 100


class Downstream:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, *, timeout: float = 5.0,
                 slots: int = MAX_CONNECTIONS):
        self.timeout = timeout
        self.slots = slots
        self._free = asyncio.Semaphore(slots)
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, pool=None),
            limits=httpx.Limits(max_connections=slots, max_keepalive_connections=min(20, slots)),
            transport=transport)

    async def request(self, method: str, url: str, *, timeout: float | None = None, **kwargs) -> httpx.Response:
        limit = self.timeout if timeout is None else timeout
        try:
            await asyncio.wait_for(self._free.acquire(), limit)
        except TimeoutError:
            raise httpx.PoolTimeout(f"all {self.slots} downstream connections busy for {limit:g} s") from None
        call = asyncio.ensure_future(self._call(method, url, httpx.Timeout(limit, pool=None), kwargs))
        call.add_done_callback(_retrieve)
        return await asyncio.shield(call)

    async def _call(self, method: str, url: str, timeout: httpx.Timeout, kwargs: dict) -> httpx.Response:
        try:
            return await self.client.request(method, url, timeout=timeout, **kwargs)
        finally:
            self._free.release()

    async def get(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def aclose(self) -> None:
        await self.client.aclose()


def _retrieve(call: asyncio.Future) -> None:
    """A call whose caller was cancelled has nobody to read its error: read it here,
    so asyncio does not log 'exception was never retrieved'."""
    if not call.cancelled():
        call.exception()
