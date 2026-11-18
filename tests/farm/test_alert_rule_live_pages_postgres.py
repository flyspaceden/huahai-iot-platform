"""本地专库真实 SQL 游标、同一快照及塘范围验证。"""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene, strict_configuration_scene  # noqa: F401
from test_collection_reads_postgres import reads_scene, register, store  # noqa: F401
from test_pond_maps_postgres import iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import alert_rule_center as center, alert_simulations
from huahai_iot_farm.repository import FarmError


@pytest.fixture
def page_scene(request):
    assert not os.environ.get("PGOPTIONS")
    return request.getfixturevalue("reads_scene")


def test_5760_rows_after_legacy_limit_and_frozen_proof_retained(page_scene):
    scene = page_scene
    now = datetime.now(UTC).replace(microsecond=0)
    first = now - timedelta(seconds=30 * 5759)
    register(scene, first - timedelta(hours=1))
    one_id = store(scene, first, 5)
    sample = scene.sql(
        "SELECT frozen,stream_key,gateway_id,station_id,stored_at FROM iot.channel_ingest WHERE event_id=%s",
        (one_id,),
    )[0]
    scene.sql(
        """INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,
        canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at)
        SELECT gen_random_uuid(),%s,%s,'page-131-'||step,%s,'{}',
        %s::jsonb||jsonb_build_object('value',CASE WHEN step=5759 THEN '2' ELSE '6' END,
        'quality',CASE WHEN step=2000 THEN 'BAD' ELSE 'GOOD' END,
        'calibration_state','VERIFIED'),%s,%s::bigint+step*30000,%s::bigint+step*30000,'STORED',%s
        FROM generate_series(1,5759) step""",
        (
            sample["gateway_id"], sample["station_id"], "a" * 64, Jsonb(sample["frozen"]), sample["stream_key"],
            int(first.timestamp() * 1000), int(first.timestamp() * 1000), sample["stored_at"],
        ),
    )

    def verify(tx):
        unit = scene.s.ids["ua"]
        old, more = center.observations(tx, unit, first, now)
        assert len(old) == 2000 and more
        rows, more = center.live_observations(tx, unit, first, now, [41206])
        assert not more and len(rows) == 5760
        assert rows[:2000] == old
        assert len({row["event_id"] for row in rows}) == len(rows)
        assert any(row["quality"] == "BAD" for row in rows)
        assert all(row["collection_provenance"]["resolution_state"] == "RESOLVED" for row in rows)
        assert next(row for row in rows if row["observed_at"].startswith(now.isoformat()[:19]))["value"] == "2"
        history_rows, unavailable = alert_simulations._inputs(
            tx, {"unit_id": unit, "station_id": scene.s.ids["a"], "input_family": ["WATER"],
                 "input_definitions": [{"condition": {"op": "compare", "source": "WATER",
                     "metric_code": 41206, "statistic": "LATEST"}}], "rows": {}},
            {"WATER": first}, now,
        )
        assert not unavailable and len(history_rows) == 5760
        assert all(row["historical_attribution"] for row in history_rows)
        other, truncated = center.live_observations(tx, unit, first, now, [41201])
        assert other == [] and not truncated
        point = sample["frozen"]["point_id"]
        channel = sample["frozen"]["channel_id"]
        exact, truncated = center.live_observations(tx, unit, first, now, [41206], [(41206, point, channel)])
        assert exact == rows and not truncated
        missing, truncated = center.live_observations(
            tx, unit, first, now, [41206], [(41206, str(uuid4()), channel)]
        )
        assert missing == [] and not truncated
        foreign, truncated = center.live_observations(tx, scene.s.ids["ub"], first, now, [41206])
        assert foreign == [] and not truncated

    scene.run(verify)

    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"):
        scene.run(
            lambda tx: tx.one(
                "SELECT farm.alert_water_live_page(%s,%s,%s,2000,ARRAY[41206],NULL,NULL)",
                (scene.s.ids["ua"], first, now),
            ),
            read_only=True,
        )
    with pytest.raises((psycopg.Error, FarmError)):
        scene.run(
            lambda tx: tx.one(
                "SELECT farm._alert_observation_page(%s,%s,%s,2000,NULL,ARRAY[41206],NULL,NULL)",
                (scene.s.ids["ua"], first, now),
            )
        )
