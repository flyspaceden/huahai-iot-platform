from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm.repository import FarmError

NOW = datetime(2026, 11, 4, tzinfo=UTC)
UNIT = UUID(int=500)
METRIC = 41206


def source(count):
    # 第一页边界上的 stored_at 相同，只有 UUID 能继续稳定翻页。
    return [
        {
            "unit_id": str(UNIT),
            "stored_at": (NOW + timedelta(seconds=index // 3000)).isoformat(),
            "event_id": str(UUID(int=index + 1)),
            "metric_code": METRIC,
            "quality": "BAD" if index == 2000 else "GOOD",
        }
        for index in range(count)
    ]


def test_reads_all_pages_with_identical_storage_clock_and_preserves_bad_samples():
    rows = source(5760)
    calls = []

    def read(size, timestamp, event):
        index = event.int if event is not None else 0
        calls.append((size, timestamp, index))
        return {"items": rows[index : index + size], "has_more": len(rows) > index + size}

    assert center.live_observation_pages(read, UNIT, [METRIC]) == (rows, False, None)
    assert calls == [(2000, None, 0), (2000, NOW, 2000), (2000, NOW + timedelta(seconds=1), 4000)]


@pytest.mark.parametrize(("count", "truncated"), [(10000, False), (10001, True)])
def test_budget_does_not_treat_truncated_samples_as_complete(count, truncated):
    rows = source(count)

    def read(size, timestamp, event):
        index = event.int if event is not None else 0
        return {"items": rows[index : index + size], "has_more": len(rows) > index + size}

    assert center.live_observation_pages(read, UNIT, [METRIC]) == (
        [] if truncated else rows, truncated, None
    )


@pytest.mark.parametrize("fault", ["duplicate", "wrong-pond", "wrong-metric", "no-progress", "source-changed", "wrong-point"])
def test_page_contract_rejects_broken_proof(fault):
    rows = [{**item, "point_id": "specified", "channel_id": "oxygen"} for item in source(2002)]

    def read(size, timestamp, event):
        if event is None:
            return {"items": rows[:size], "has_more": True, "source_version": 1}
        items, more, version = rows[2000:], False, 1
        if fault == "duplicate":
            items = rows[1999:2001]
        elif fault == "wrong-pond":
            items[0] = {**items[0], "unit_id": str(UUID(int=501))}
        elif fault == "wrong-metric":
            items[0] = {**items[0], "metric_code": 41201}
        elif fault == "wrong-point":
            items[0] = {**items[0], "point_id": "other-probe"}
        elif fault == "no-progress":
            items, more = [], True
        else:
            version = 2
        return {"items": items, "has_more": more, "source_version": version}

    with pytest.raises(FarmError) as caught:
        center.live_observation_pages(read, UNIT, [METRIC], [(METRIC, "specified", "oxygen")])
    assert caught.value.code == "DEPENDENCY_NOT_READY"
