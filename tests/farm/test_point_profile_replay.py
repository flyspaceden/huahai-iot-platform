"""位置历史只作用于隔离回放，移动后不挪用旧位置样本或旧基线。"""
from copy import deepcopy
from uuid import uuid4

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm.point_profiles import project_rows
from test_alert_historical_replay import NOW, UNIT, actual, bundle, definition, replay, stamp


def history():
    point = actual(NOW)["point_id"]
    binding = {"binding_id": str(uuid4()), "point_id": point, "valid_from": stamp(-3600), "valid_until": None}
    source = {"managed": False, **binding}
    initial = {"unit_id": str(UNIT), "point_id": point, "change_id": str(uuid4()), "version": 1,
               "operation": "CREATE", "position_action": "INITIAL", "position_epoch": str(uuid4()),
               "actual_at": stamp(-60), "recorded_at": stamp(-60), "attribution_snapshot": source,
               "measurement_role": "原水层", "layer": "表层", "depth_m": "0.5"}
    move = {**initial, "change_id": str(uuid4()), "position_action": "MOVE", "position_epoch": str(uuid4()),
            "actual_at": stamp(30), "recorded_at": stamp(90), "measurement_role": "新水层", "layer": "底层", "depth_m": "2"}
    return point, {"changes": [initial, move], "legacy_bindings": [binding]}


def test_latest_historical_move_is_a_boundary_without_inventing_a_new_measurement():
    point, context = history()
    selected = definition(sustain_seconds=0, stale_after_seconds=3600)
    data = bundle(selected)
    data["rows"].update(point_profiles=context["changes"], point_bindings=context["legacy_bindings"])
    result, segments, _ = replay(data, [actual(NOW, "3")])
    assert result["truth"] == "UNKNOWN" and segments == [{"action": "OPEN", "at": NOW}]
    unknown = next(row for row in result["context_segments"] if row["truth"] == "UNKNOWN")
    assert unknown["start_at"] == stamp(30)


def test_fixed_baseline_cannot_follow_probe_to_another_layer_in_historical_replay():
    point, context = history()
    baseline_id = str(uuid4())
    selected = definition(sustain_seconds=0, stale_after_seconds=3600)
    selected["condition"].update(statistic="DEVIATION_PERCENT", comparison="GT", value="10",
                                 baseline_id=baseline_id, baseline_version=2)
    data = bundle(selected)
    data["rows"].update(point_profiles=context["changes"], point_bindings=context["legacy_bindings"])
    old_profile = project_rows(str(UNIT), [actual(NOW, "12")], context)[0]["point_profile"]
    data["rows"]["baselines"] = [{"baseline_id": baseline_id, "version": 2, "status": "CONFIRMED",
        "unit_id": str(UNIT), "metric_code": 41206, "point_id": point, "value": "10", "unit": "mg/L",
        "confirmed_at": stamp(-60), "valid_from": stamp(-3600), "valid_until": stamp(3600),
        "position_snapshot": {"schema_version": 1, "points": {point: old_profile}}}]
    inputs = [actual(NOW, "12"), actual(center.pond_alerts.instant(stamp(60)), "12")]
    frozen = deepcopy(data)
    result, segments, _ = replay(data, inputs)
    assert result["truth"] == "UNKNOWN" and any("重新确认" in message for message in result["missing"])
    assert segments == [{"action": "OPEN", "at": NOW}]
    assert data == frozen


def test_frozen_physical_boundary_is_scheduled_even_without_raw_profile_history():
    data = bundle(definition(sustain_seconds=0, stale_after_seconds=3600))
    sample = {**actual(NOW, "3"), "point_profile": {"state": "RESOLVED", "has_moved": False,
              "valid_until": stamp(10), "position_valid_until": stamp(30)}}
    result, _, _ = replay(data, [sample])
    unknown = next(row for row in result["context_segments"] if row["truth"] == "UNKNOWN")
    assert unknown["start_at"] == stamp(30)
