import asyncio
import json
from types import SimpleNamespace

import pytest

from huahai_iot.demo_capabilities import CATEGORIES, STATIONS, build_snapshots, refresh_snapshots
from huahai_iot.demo_generator import MULTI_SITE_CODES, ProtocolCadenceGenerator


def test_capability_refresh_is_bounded_per_minute_and_failed_refresh_can_retry():
    calls = []
    failure = [False]

    def refresh(now):
        calls.append(now)
        if failure[0]:
            raise RuntimeError("test outage")

    class Service:
        repository = SimpleNamespace(refresh_demo_capabilities=refresh)

        async def ingest_line(self, *args, **kwargs):
            return SimpleNamespace(duplicate=False)

    generator = ProtocolCadenceGenerator(Service(), profile="multi_site")

    async def run():
        await generator.emit_due(now=1800000000)
        await generator.emit_due(now=1800000005)
        await generator.emit_due(now=1800000059)
        assert len(calls) == 1
        failure[0] = True
        with pytest.raises(RuntimeError):
            await generator.emit_due(now=1800000060)
        failure[0] = False
        await generator.emit_due(now=1800000065)
        await generator.emit_due(now=1800000070)
        assert calls == [1800000000, 1800000060, 1800000065]

    asyncio.run(run())


@pytest.mark.parametrize("station", STATIONS)
def test_three_stations_have_eight_scoped_categories(station):
    records = build_snapshots(station, 1800000000, set(MULTI_SITE_CODES[station]))
    assert [row["category"] for row in records] == list(CATEGORIES)
    for row in records:
        assert row["source_type"] == "TEST_GENERATOR"
        assert row["data_truth"] == "TEST_ONLY" and row["scenario_only"] is True
        assert "非现场" in row["summary"]
        for field in row["fields"]:
            if "protocol_code" in field:
                assert field["value"] is None
                assert field["protocol_code"] in MULTI_SITE_CODES[station]
                assert field["key"] == f"protocol.{field['protocol_code']}"
            else:
                assert field["key"].startswith("demo.")
                assert isinstance(field["value"], (int, float))
        if "preview" in row:
            assert row["preview"]["kind"] in {"image_grid", "remote_grid", "sonar_points"}
            assert len(row["preview"]["values"]) == 36
            assert all(0 <= value <= 1 for value in row["preview"]["values"])
    json.dumps(records, allow_nan=False)


def test_cadence_determinism_and_other_station_exclusion():
    station = STATIONS[0]
    first = build_snapshots(station, 1800000000, set())
    assert first == build_snapshots(station, 1800000001, set())
    assert first != build_snapshots(station, 1800021600, set())
    assert first != build_snapshots(STATIONS[1], 1800000000, set())
    assert build_snapshots("aquaculture_station_01", 1800000000, set()) == []
    assert build_snapshots("untrusted", 1800000000, set()) == []
    with pytest.raises(ValueError):
        build_snapshots(station, True, set())


def test_admin_station_serializers_preserve_snapshot_contract():
    from huahai_iot_admin.api import _station_json as api_json
    from huahai_iot_admin.phase2 import _station_json as phase2_json
    from huahai_iot_admin.postgres_repository import PostgresAdminRepository

    payload = dict(
        station_id="id",
        organization_id="org",
        station_code=STATIONS[0],
        name="阳江",
        station_type="AQUACULTURE",
        status="ACTIVE",
        source_type="TEST_GENERATOR",
        data_truth="TEST_ONLY",
        truth_label="联调数据",
        field_telemetry_verified=False,
        version=1,
        demo_capabilities=build_snapshots(STATIONS[0], 1800000000, set()),
    )
    row = PostgresAdminRepository._station(payload)
    assert api_json(row)["demo_capabilities"] == payload["demo_capabilities"]
    assert phase2_json(row)["demo_capabilities"] == payload["demo_capabilities"]


def test_refresh_rollback_missing_table_only():
    class Missing(Exception):
        sqlstate = "42P01"

    class Connection:
        rolled_back = closed = False

        def cursor(self):
            raise Missing()

        def rollback(self):
            self.rolled_back = True

        def close(self):
            self.closed = True

    connection = Connection()
    assert refresh_snapshots(lambda: connection, 1800000000) == 0
    assert connection.rolled_back and connection.closed
    Missing.sqlstate = "42501"
    with pytest.raises(Missing):
        refresh_snapshots(lambda: connection, 1800000000)


def test_persistence_uses_monotonic_upsert_and_existing_metadata():
    class Database:
        executions = []
        commits = 0
        closed = False

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params):
            self.executions.append((query, params))

        def fetchall(self):
            if "FROM iot.stations" in self.executions[-1][0]:
                return [("station-uuid", STATIONS[0])]
            return [(41201,), (41101,)]

        def commit(self):
            self.commits += 1

        def rollback(self):
            raise AssertionError("unexpected rollback")

        def close(self):
            self.closed = True

    db = Database()
    assert refresh_snapshots(lambda: db, 1800000000) == 8
    inserts = [(query, params) for query, params in db.executions if query.startswith("INSERT")]
    assert len(inserts) == 8
    for query, params in inserts:
        assert "demo_capability_snapshots.observed_at < excluded.observed_at" in query
        assert params[0] == "station-uuid"
        payload = json.loads(params[3])
        assert payload["observed_at"] == params[2]
        for field in payload["fields"]:
            assert field.get("protocol_code") in {None, 41201, 41101}
    assert db.commits == 1 and db.closed
