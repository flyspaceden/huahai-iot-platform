"""Small in-process event hub used by the demo WebSocket stream."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any


class EventHub:
    def __init__(self, *, queue_size: int = 100) -> None:
        if isinstance(queue_size, bool) or not isinstance(queue_size, int) or queue_size < 2:
            raise ValueError("queue_size must be an integer of at least 2")
        self._queue_size = queue_size
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    async def publish(self, event: dict[str, Any]) -> None:
        for queue in tuple(self._subscribers):
            if queue.full():
                dropped = 0
                while queue.qsize() > queue.maxsize - 2:
                    with suppress(asyncio.QueueEmpty):
                        queue.get_nowait()
                        dropped += 1
                queue.put_nowait(
                    {
                        "event": "stream.gap",
                        "dropped_events": dropped,
                        "recovery": "fetch REST snapshot before applying more deltas",
                    }
                )
            queue.put_nowait(dict(event))

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)


__all__ = ["EventHub"]
