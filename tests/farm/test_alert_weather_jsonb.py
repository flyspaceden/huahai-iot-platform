"""真实psycopg编解码回归；无坐标、无供应商调用、无数据库连接。"""

import json
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from psycopg.adapt import PyFormat, Transformer
from psycopg.types.json import JsonbLoader

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_weather as weather


@pytest.mark.parametrize("sql_null", [False, True])
def test_weather_source_history_jsonb_uses_real_driver_and_preserves_sql_null(monkeypatch, sql_null):
    org, station_id, actor, point_id, record_id, revision_id = [uuid4() for _ in range(6)]
    station = {
        "organization_id": org,
        "station_id": station_id,
        "version": 1,
        "latitude": None,
        "longitude": None,
        "name": "无坐标合成基地",
        "status": "ACTIVE",
    }
    monkeypatch.setattr(
        center, "_audit", lambda *_: (record_id, {"revision_id": revision_id}, {"review_status": "NONE"})
    )

    class DriverTx:
        def is_company_permission_owner(self):
            return False

        def require(self, code):
            assert code == "iot.weather.configure"

        def permissions(self):
            return {"iot.weather.configure"}

        def resource(self, kind, identity):
            assert kind == "station" and identity == station_id
            return station

        def execute(self, *_):
            pass

        def one(self, sql, params=()):
            if "farm.environment_source_point_options(" in sql:
                return {
                    "items": [
                        {"point_id": str(point_id), "name": "独立二氧化碳测点", "metric_codes": [41107]}
                    ]
                }
            if sql.startswith("SELECT * FROM farm.alert_weather_sources"):
                return getattr(self, "source", None)
            assert sql.startswith("INSERT INTO farm.alert_weather_sources")
            loader = JsonbLoader(3802)
            self.source = {
                "organization_id": org,
                "station_id": station_id,
                "version": 1,
                "provider": None,
                "record_id": record_id,
                "updated_by": actor,
                "updated_at": datetime.now(UTC),
                "observed_point_ids": [point_id],
                "location_proof": None if sql_null else loader.load(json.dumps(params[4].obj).encode()),
                "station_snapshot": None if sql_null else loader.load(json.dumps(params[5].obj).encode()),
            }
            self.original = deepcopy(self.source)
            return self.source

        def insert(self, table, values):
            assert table == "alert_weather_source_versions"
            dumped = Transformer().dump_sequence(list(values.values()), [PyFormat.AUTO] * len(values))
            for key in ("location_proof", "station_snapshot"):
                value = dumped[list(values).index(key)]
                if sql_null:
                    assert values[key] is None and value is None
                else:
                    assert json.loads(bytes(value)) == self.original[key]
            assert values["revision_id"] == revision_id and values["observed_point_ids"] == [point_id]

        def command(self, _, body, apply):
            assert body.provider is None
            return apply()

    tx = DriverTx()
    tx.org, tx.actor = org, actor
    result = weather.save(
        tx,
        station_id,
        weather.SourceSave(
            client_command_id=uuid4(),
            expected_version=0,
            observed_point_ids=[point_id],
            reason="仅验证序列化，不绑定预报或位置",
        ),
        proof=None,
    )
    assert result["provider"] is None and result["review_status"] == "NONE"
    assert tx.source == tx.original
    assert station["latitude"] is None and station["longitude"] is None
    selected = weather.sources(tx, station_id)
    assert selected["point_options"] == [
        {"point_id": str(point_id), "name": "独立二氧化碳测点", "metric_codes": [41107]}
    ]
    assert selected["observed"]["point_ids"] == [point_id]
