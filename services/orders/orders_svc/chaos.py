"""Chaos hooks. All off by default; applied only to business endpoints."""
import asyncio
import random
import threading
import time

from fastapi.responses import JSONResponse

from . import observability as obs
from .settings import Settings

_HOLD: list[bytearray] = []
_MB = 1024 * 1024


def allocate_chunk(service: str, size: int = _MB) -> None:
    # Non-zero fill so the pages are really touched (and counted in RSS).
    _HOLD.append(bytearray(b"x") * size)
    obs.CHAOS_MEMORY.labels(service).set(sum(len(c) for c in _HOLD))


def start_memory_allocator(mb_per_min: int, service: str, sleep=time.sleep,
                           stop: threading.Event | None = None) -> threading.Thread | None:
    if mb_per_min <= 0:
        return None
    interval = 60.0 / mb_per_min
    stop = stop or threading.Event()

    def run():
        while not stop.is_set():
            allocate_chunk(service)
            sleep(interval)

    t = threading.Thread(target=run, name="chaos-memory", daemon=True)
    t.start()
    return t


async def apply_chaos(settings: Settings):
    """Run latency / error-rate hooks. Returns a 500 response to short-circuit, or None."""
    if settings.chaos_latency_ms > 0:
        await asyncio.sleep(settings.chaos_latency_ms / 1000)
    if settings.chaos_error_rate > 0 and random.random() < settings.chaos_error_rate:
        obs.log.error("internal error", extra={"error": "RuntimeError: upstream processing failed"})
        return JSONResponse({"detail": "internal error"}, status_code=500)
    return None


def buggy_process(payload: dict) -> str:
    """Models a bad deploy: reads a key the payload never has."""
    return payload["currency"]
