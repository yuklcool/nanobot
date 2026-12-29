"""Bounded, revision-aware WebSocket read snapshots for a single workbench."""
from __future__ import annotations

import asyncio
import base64
import gzip
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from pydantic_core import from_json, to_json

Revision = tuple[int, int]
Key = tuple[Revision, str, bytes]


@dataclass
class _Snapshot:
    payload: bytes
    expires_at: float

    @cached_property
    def compressed(self) -> str:
        return base64.b64encode(gzip.compress(self.payload, compresslevel=1, mtime=0)).decode("ascii")

    def response(self, accept_gzip: bool) -> Any:
        # Keep one SQL flight and one snapshot regardless of client transport capabilities.
        if accept_gzip and len(self.payload) >= 128 * 1024:
            return {"gzip_base64": self.compressed}
        return from_json(self.payload)


class SnapshotCache:
    """Keep serialized values only. A cancelled waiter must not cancel the shared read."""

    def __init__(self, revision: Callable[[], Revision], *, ttl: float = 60, capacity: int = 40) -> None:
        self.revision = revision
        self.ttl = ttl
        self.capacity = capacity
        self._entries: OrderedDict[Key, _Snapshot] = OrderedDict()
        self._pending: dict[Key, tuple[asyncio.Task[_Snapshot | None], bool]] = {}

    def invalidate(self, action: str) -> None:
        """Discard dependent results. Superseded readers will rejoin a fresh flight."""
        for key in self._entries.keys() | self._pending.keys():
            if key[1] == action:
                self._entries.pop(key, None)
                self._pending.pop(key, None)

    async def read(
        self, action: str, params: dict[str, Any], load: Callable[[], Awaitable[Any]], *, force: bool = False,
        accept_gzip: bool = False,
    ) -> Any:
        args = to_json(dict(sorted(params.items())))
        while True:
            version = self.revision()
            key = (version, action, args)
            cached = self._entries.get(key)
            if not force and cached and time.monotonic() < cached.expires_at:
                self._entries.move_to_end(key)
                return cached.response(accept_gzip)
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
                return result.response(accept_gzip)
            force = False

    async def _fill(self, key: Key, load: Callable[[], Awaitable[Any]]) -> _Snapshot | None:
        try:
            data = to_json(await load())
            flight = self._pending.get(key)
            if not flight or flight[0] is not asyncio.current_task() or key[0] != self.revision():
                # A forced refresh or ledger write superseded this read. Rejoin the latest flight.
                return None
            snapshot = _Snapshot(data, time.monotonic() + self.ttl)
            self._entries[key] = snapshot
            while len(self._entries) > self.capacity:
                self._entries.popitem(last=False)
            return snapshot
        finally:
            flight = self._pending.get(key)
            if flight and flight[0] is asyncio.current_task():
                del self._pending[key]


def _observe(task: asyncio.Task[_Snapshot | None]) -> None:
    if not task.cancelled():
        task.exception()
