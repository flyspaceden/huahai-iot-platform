"""目录是合成输入；这些测试不提供鱼种安全阈值或硬件证据。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_alert_rule_center import Tx, definition

from huahai_iot.metric_catalog import build_snapshot, catalog_scope
from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import overview, pond_alerts
from huahai_iot_farm.repository import FarmError

CODE = 41355


def metric(*, status="ACTIVE", family="WATER"):
    return {
        "code": CODE,
        "name": "专库合成指标",
        "unit": "test-unit",
        "value_type": "NUMBER",
        "registry_status": status,
        "version_id": str(uuid4()),
        "version_no": 1,
        "metadata": {
            "execution_contract": {
                "measurement_object": "SYNTHETIC",
                "measurement_basis": "SYNTHETIC",
                "source_family": family,
                "wire_schema": "HH-MQTT-v2",
                "decoder": "MODBUS_RTU_NUMERIC_V1",
            }
        },
    }


def candidate(source="WATER"):
    value = definition()
    value["condition"].update(metric_code=CODE, source=source)
    return value


def test_new_metric_without_numeric_prefix_guessing_reaches_rule_and_home_options():
    snapshot = build_snapshot([metric()])
    with catalog_scope(snapshot):
        normalized = center.normalized(Tx(), candidate())
        assert normalized["condition"]["metric_code"] == CODE
        for options in (pond_alerts.metric_options(), overview.metric_options()):
            option = next(row for row in options if row["code"] == CODE)
            assert option["label"] == "专库合成指标"
            assert option["unit"] == "test-unit" and option["rule_sources"] == ["WATER"]
        assert center.metric_bindings(normalized)[0]["metric_version_id"] == snapshot.get(CODE).version_id


def test_new_weather_metric_uses_approved_family_instead_of_water_number_prefix():
    with catalog_scope(
        build_snapshot(
            [metric(family="WEATHER_OBSERVED")], supported_source_families=("WATER", "WEATHER_OBSERVED")
        )
    ):
        assert center.normalized(Tx(), candidate("WEATHER_OBSERVED"))
        with pytest.raises(FarmError, match="数据来源"):
            center.normalized(Tx(), candidate())


def test_disabling_metric_keeps_saved_rule_unknown_and_does_not_execute_old_values():
    with catalog_scope(build_snapshot([metric(status="DEPRECATED")])):
        assert CODE not in {row["code"] for row in pond_alerts.metric_options()}
        with pytest.raises(FarmError):
            center.normalized(Tx(), candidate())
        result = center._result(candidate(), [], now=datetime.now(UTC), unit_id=uuid4())
        assert result["truth"] == "UNKNOWN"
        assert any("已停用" in item for item in result["missing"])
        assert center.metric_bindings(candidate())[0]["registry_status"] == "DEPRECATED"


@pytest.mark.parametrize("value", [{}, {"condition": {}}, {"condition": {"op": "compare"}}])
def test_partial_drafts_do_not_invent_metric_bindings(value):
    assert center.metric_bindings(value) == []


def test_stage_routes_rely_on_explicit_stage_permissions_not_structure_read():
    from huahai_iot_farm.permissions import route_permission

    path = "/api/iot/farm/v1/organizations/company/units/pond/species-stage-changes"
    assert route_permission(path, "GET") is None
    # 鱼种阶段变更属于已停用的旧预警配置：任何已登录成员都应看到 410“请更新小程序”，不再要求旧权限
    assert route_permission(path, "POST") is None


def test_new_metric_without_receive_time_reference_cannot_open_or_recover_low_alert():
    snapshot = build_snapshot([metric()])
    now = datetime.now(UTC)
    with catalog_scope(snapshot):
        rule = pond_alerts.AlertRule(
            rule_id=uuid4(),
            metric_code=CODE,
            lower="4",
            severity="WARNING",
            sustain_seconds=0,
            recovery_seconds=0,
            stale_after_seconds=120,
        )
        reading = {
            "metric_code": CODE,
            "observed_at": now,
            "quality": "GOOD",
            "calibration_state": "VERIFIED",
            "source_type": "DEVICE",
            "value_text": "2",
        }
        _, changes = pond_alerts.transition(rule, None, reading, now)
        assert ("OPEN", "LOW") not in changes and ("OPEN", "DATA_QUALITY") in changes
        valid = {**reading, "metric_binding": snapshot.get(CODE).freeze()}
        state, changes = pond_alerts.transition(rule, None, valid, now)
        assert ("OPEN", "LOW") in changes
        from datetime import timedelta

        later = now + timedelta(seconds=1)
        _, changes = pond_alerts.transition(
            rule, state, {**reading, "observed_at": later, "value_text": "6"}, later
        )
        assert ("RECOVER", "LOW") not in changes


def test_home_reading_preserves_receive_time_metric_name_after_catalog_rename():
    row = metric()
    row["name"] = "当前目录新名称"
    with catalog_scope(build_snapshot([row])):
        reading = overview.reading_view(
            {
                "metric_code": CODE,
                "value_text": "2",
                "observed_at": None,
                "metric_binding": {"metric_code": CODE, "metric_name": "采集时旧名称"},
            },
            datetime.now(UTC),
        )
        assert reading["metric_label"] == "采集时旧名称"
