"""农事 API：塘口 AI 分析只读接口（假事务，不连库，只测主流程与权限顺序）。"""

from datetime import UTC, datetime
from pathlib import Path

from huahai_iot_farm import water_analysis as wa

NOW = datetime(2026, 11, 28, 4, 0, tzinfo=UTC)
UNIT = "10000000-0000-0000-0000-00000000000a"


class FakeTx:
    def __init__(self, row):
        self.row, self.calls = row, []

    def require(self, permission):
        self.calls.append(("require", permission))

    def resource(self, kind, resource_id):
        self.calls.append(("resource", kind, resource_id))
        return {"unit_id": resource_id}

    def one(self, sql, params=()):
        self.calls.append(("one", sql, params))
        return {"analysis": self.row}


def test_read_unit_checks_permission_then_reads():
    tx = FakeTx(row={"computed_at": NOW, "status": "OK", "method_version": 1,
                     "payload": {"status": "OK", "level": "LOW", "items": []}})
    assert wa.read_unit(tx, UNIT, now=NOW)["water_analysis"]["level"] == "LOW"
    assert tx.calls[:2] == [("require", "iot.telemetry.read"), ("resource", "unit", UNIT)]


def test_read_unit_parses_utc_text_from_sql():
    tx = FakeTx(row={"computed_at": "2026-11-28T03:55:00Z", "status": "OK", "method_version": 1,
                     "payload": {"status": "OK", "level": "MEDIUM", "items": []}})
    assert wa.read_unit(tx, UNIT, now=NOW)["water_analysis"]["level"] == "MEDIUM"


def test_read_unit_without_row_is_null():
    assert wa.read_unit(FakeTx(row=None), UNIT, now=NOW) == {"water_analysis": None}


def test_route_is_registered_and_whitelisted():
    assert "/units/{unit_id}/water-analysis" in Path("src/huahai_iot_farm/api.py").read_text()
    assert "water-analysis" in Path("deploy/farm/nginx-farm-route-map.conf.example").read_text()


def test_route_permission_is_telemetry_read_only():
    from huahai_iot_farm.permissions import route_permission

    base = "/api/iot/farm/v1/organizations/00000000-0000-0000-0000-000000000001"
    assert route_permission(f"{base}/units/{UNIT}/water-analysis", "GET") == "iot.telemetry.read"
    assert route_permission(f"{base}/units/{UNIT}", "GET") == "structure.unit.read"  # 其他塘接口不变
