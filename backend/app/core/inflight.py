"""Caps on AI work running at the same time.

Each chat answer, MCP answer or Guardian review holds a worker thread for as long as Gemini takes.
The per-IP rate limit counts requests per minute; it does not stop one account (several tabs, a
script) or a burst from many addresses from holding every thread and freezing the API for
everyone. These caps bound how many run at once, per account and in total.

A slot that is never released (should a release ever be missed)
expires after ``SLOT_TTL_SECONDS``, so a leak cannot lock anyone out for good.
"""

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

from fastapi import HTTPException, status

from app.core.settings import settings


logger = logging.getLogger("kavi.inflight")

# Longer than the slowest real answer (several Gemini calls with their own timeouts) so a running
# agent keeps its slot; short enough that a leaked slot does not lock anyone out for long.
SLOT_TTL_SECONDS = 900


class InFlightLimiter:
    def __init__(self, per_key: int, total: int):
        self.per_key = per_key
        self.total = total
        self._lock = threading.Lock()
        # slot id -> (key, acquired at)
        self._slots: dict[str, tuple[str, float]] = {}

    def acquire(self, key: str) -> str:
        """Take a slot for ``key`` or raise 429. Returns the slot id to pass to ``release``."""
        now = time.monotonic()
        with self._lock:
            for slot_id in [s for s, (_, at) in self._slots.items() if now - at > SLOT_TTL_SECONDS]:
                self._slots.pop(slot_id, None)
                logger.warning("An AI slot expired without being released")
            held_by_key = sum(1 for k, _ in self._slots.values() if k == key)
            if held_by_key >= self.per_key:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": "5"},
                    detail="You already have answers being written. Wait a few seconds for them to finish, then ask again.",
                )
            if len(self._slots) >= self.total:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": "10"},
                    detail="KAVI is busy answering other questions. Try again in a few seconds.",
                )
            slot_id = uuid4().hex
            self._slots[slot_id] = (key, now)
            return slot_id

    def release(self, slot_id: str) -> None:
        with self._lock:
            self._slots.pop(slot_id, None)

    @contextmanager
    def hold(self, key: str) -> Iterator[None]:
        slot_id = self.acquire(key)
        try:
            yield
        finally:
            self.release(slot_id)


ai_slots = InFlightLimiter(per_key=settings.AI_MAX_CONCURRENT_PER_USER, total=settings.AI_MAX_CONCURRENT_TOTAL)
