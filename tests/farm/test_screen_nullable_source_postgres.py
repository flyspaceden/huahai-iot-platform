"""迁移前实物身份未知与登记后的读数必须可分别选择，不能合并或丢失。"""

# ruff: noqa: F811 -- 复用受控fixture。

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401
from test_screen_pond_reads_postgres import interval, map_event, pond_read_scene, read, store  # noqa: F401


def test_unknown_physical_identity_is_selectable_without_merging_into_registered_probe(pond_read_scene):
    s, now = pond_read_scene, datetime.now(UTC)
    event = store(s, now - timedelta(days=6), 3.1)
    map_event(s, event, now - timedelta(days=4))
    s.deploy(s.gateways[0], when=now - timedelta(days=3))
    s.register(when=now - timedelta(days=3))
    store(s, now - timedelta(days=1), 9.2)
    start, end = interval(now)
    with pytest.raises(psycopg.Error, match="SCREEN_SOURCE_IDENTITY_REQUIRED"):
        read(s, "ua", start=start, end=end, buckets=1)
    sources = s.run(lambda tx: tx.one(
        "SELECT farm.screen_pond_history_channels(%s,%s,%s) AS items", (s.s.ids["ua"], start, end),
    )["items"])
    assert len(sources) == 2 and sum(row["physical_asset_id"] is None for row in sources) == 1
    physical = next(row["physical_asset_id"] for row in sources if row["physical_asset_id"] is not None)

    def chosen(unknown, physical_id=None):
        return s.run(lambda tx: tx.one(
            "SELECT farm.screen_pond_telemetry("
            "%s,41206,%s,%s,false,NULL,NULL,NULL,%s,NULL,1,'mg/L',%s) AS items",
            (s.s.ids["ua"], start, end, physical_id, unknown),
        )["items"])

    old = chosen(True)
    assert [row["original"]["value_text"] for row in old] == ["3.1"]
    assert old[0]["physical_asset_id"] is None
    assert [row["original"]["value_text"] for row in chosen(False, physical)] == ["9.2"]
    with pytest.raises(psycopg.Error, match="VALIDATION_FAILED"):
        chosen(True, physical)
