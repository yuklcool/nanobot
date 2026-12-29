"""Bounded, revision-aware WebSocket read snapshots for a single workbench."""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic_core import from_json, to_json

Revision = tuple[int, int]
Key = tuple[Revision, str, bytes]


class SnapshotCache:
    """Keep serialized values only. A cancelled waiter must not cancel the shared read."""

    def __init__(self, revision: Callable[[], Revision], *, ttl: float = 60, capacity: int = 40) -> None:
        self.revision = revision
        self.ttl = ttl
        self.capacity = capacity
        self._entries: OrderedDict[Key, tuple[float, bytes]] = OrderedDict()
        self._pending: dict[Key, tuple[asyncio.Task[bytes | None], bool]] = {}

    async def read(
        self, action: str, params: dict[str, Any], load: Callable[[], Awaitable[Any]], *, force: bool = False,
    ) -> Any:
        args = to_json(dict(sorted(params.items())))
        while True:
            version = self.revision()
            key = (version, action, args)
            cached = self._entries.get(key)
            if not force and cached and time.monotonic() < cached[0]:
                self._entries.move_to_end(key)
                return from_json(cached[1])
            self._entries.pop(key, None)
            flight = self._pending.get(key)
            if flight is None or (force and not flight[1]):
                task = asyncio.create_task(self._fill(key, load))
                task.add_done_callback(_observe)
                self._pending[key] = (task, force)
            else:
                task = flight[0]
            result = await asyncio.shield(task)
            if result is not None and version == self.revision():
                return from_json(result)
            force = False

    async def _fill(self, key: Key, load: Callable[[], Awaitable[Any]]) -> bytes | None:
        try:
            data = to_json(await load())
            flight = self._pending.get(key)
            if not flight or flight[0] is not asyncio.current_task() or key[0] != self.revision():
                # A forced refresh or ledger write superseded this read. Rejoin the latest flight.
                return None
            self._entries[key] = (time.monotonic() + self.ttl, data)
            while len(self._entries) > self.capacity:
                self._entries.popitem(last=False)
            return data
        finally:
            flight = self._pending.get(key)
            if flight and flight[0] is asyncio.current_task():
                del self._pending[key]


def _observe(task: asyncio.Task[bytes | None]) -> None:
    if not task.cancelled():
        task.exception()
