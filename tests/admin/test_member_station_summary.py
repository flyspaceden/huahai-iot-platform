"""单塘基地入口保留定位资料，不能从后台序列化恢复整基地计数。"""

from huahai_iot_admin.api import _station_json
from huahai_iot_admin.postgres_repository import PostgresAdminRepository


def test_station_projection_preserves_the_database_count_boundary():
    raw = {
        "station_id": "test-a",
        "organization_id": "test-company",
        "station_code": "test-a",
        "name": "甲基地",
        "status": "ACTIVE",
        "source_type": "TEST_GENERATOR",
        "data_truth": "TEST_ONLY",
        "truth_label": "本地测试",
        "field_telemetry_verified": False,
        "station_type": "AQUACULTURE",
        "version": 1,
        "latitude": 21.84,
    }
    counts = {"gateway_count": 3, "sensor_count": 7, "batch_count": 2}
    selector = _station_json(PostgresAdminRepository._station({**raw, "selection_only": True}))
    assert selector["name"] == "甲基地" and selector["latitude"] == 21.84
    assert selector["selection_only"] is True
    assert not counts.keys() & selector.keys()
    whole = _station_json(PostgresAdminRepository._station({**raw, **counts}))
    assert "selection_only" not in whole
    assert {key: whole[key] for key in counts} == counts
