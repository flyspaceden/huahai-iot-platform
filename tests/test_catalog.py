from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from huahai_iot.catalog import PostgresCatalog


class _Database:
    def __init__(self, rows) -> None:
        self.rows = list(rows)
        self.executions = []
        self.commits = 0
        self.closes = 0

    def connect(self):
        return _Connection(self)


class _Connection:
    def __init__(self, database) -> None:
        self.database = database

    def cursor(self):
        return _Cursor(self.database)

    def commit(self) -> None:
        self.database.commits += 1

    def rollback(self) -> None:
        raise AssertionError("unexpected rollback")

    def close(self) -> None:
        self.database.closes += 1


class _Cursor:
    def __init__(self, database) -> None:
        self.database = database

    def execute(self, query, params=None) -> None:
        self.database.executions.append((query, tuple(params or ())))

    def fetchall(self):
        return list(self.database.rows)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


def test_station_catalog_returns_map_and_active_batch_fields() -> None:
    seen = datetime(2026, 8, 30, 6, 0, tzinfo=UTC)
    database = _Database(
        [
            (
                "aquaculture_station_01",
                "水产养殖演示基地",
                "AQUACULTURE",
                "湖北省",
                "武汉市",
                None,
                Decimal("30.592800"),
                Decimal("114.305500"),
                "ACTIVE",
                1,
                seen,
                "batch-demo-01",
                "grass-carp",
                "adult",
                Decimal("2000.000"),
                "TEST_GENERATOR",
                "TEST_ONLY",
                "测试数据（非现场传感器事实）",
                False,
            )
        ]
    )

    stations = PostgresCatalog(database.connect).stations()

    assert stations[0].station_id == "aquaculture_station_01"
    assert stations[0].latitude == 30.5928
    assert stations[0].longitude == 114.3055
    assert stations[0].active_batch_code == "batch-demo-01"
    assert stations[0].active_gateways == 1
    assert stations[0].source_type == "TEST_GENERATOR"
    assert stations[0].data_truth == "TEST_ONLY"
    assert stations[0].field_telemetry_verified is False
    assert "MAX(gw.last_seen_at) FILTER" in database.executions[0][0]


def test_inspection_catalog_excludes_private_asset_keys() -> None:
    sampled = datetime(2026, 8, 29, 5, 0, tzinfo=UTC)
    database = _Database(
        [
            (
                str(uuid4()),
                "batch-demo-01",
                "DRUG_RESIDUE",
                "PASS",
                "抽检项目均在限值内",
                "华海检测实验室",
                sampled,
                sampled,
                2,
            )
        ]
    )

    records = PostgresCatalog(database.connect).inspections(
        "aquaculture_station_01", limit=10
    )

    assert records[0].inspection_type == "DRUG_RESIDUE"
    assert records[0].asset_count == 2
    query, params = database.executions[0]
    assert "asset.oss_key" not in query
    assert "NOT coalesce((to_jsonb(batch)->>'farm_managed')::boolean, false)" in query
    assert params == ("aquaculture_station_01", 10)


def test_public_station_catalog_does_not_select_or_expose_private_farm_batches() -> None:
    row = ("pond-base", "多塘基地", "AQUACULTURE", None, None, None, None, None,
           "ACTIVE", 0, None, None, None, None, None, "TEST_GENERATOR", "TEST_ONLY", "测试", False, [])
    database = _Database([row])
    station = PostgresCatalog(database.connect).stations()[0]
    assert station.active_batch_code is None
    assert station.current_quantity is None
    assert not hasattr(station, "active_batches")
    assert "LIMIT 1" not in database.executions[0][0]
    assert "CASE WHEN count(*) = 1" in database.executions[0][0]
    assert "NOT coalesce((to_jsonb(pb)->>'farm_managed')::boolean, false)" in database.executions[0][0]
