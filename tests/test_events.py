from __future__ import annotations

import pytest

from huahai_iot.events import EventHub


@pytest.mark.asyncio
async def test_overflow_emits_gap_marker_and_latest_event() -> None:
    hub = EventHub(queue_size=2)
    async with hub.subscribe() as queue:
        await hub.publish({"event": "first"})
        await hub.publish({"event": "second"})
        await hub.publish({"event": "third"})
        gap = queue.get_nowait()
        latest = queue.get_nowait()

    assert gap["event"] == "stream.gap"
    assert gap["dropped_events"] == 2
    assert latest == {"event": "third"}


def test_queue_requires_space_for_gap_and_delta() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        EventHub(queue_size=1)
