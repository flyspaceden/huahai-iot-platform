from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot_admin.aeration_advice import (
    DO_POINT,
    YONGXING_STATION,
    build_aeration_advice,
)

# 11-21 现场换网关后的当前绑定（网关/通道/资产不再写死在生产代码里）。
DO_CHANNEL = "3466fb04-0000-4000-8000-000000000001"
DO_GATEWAY = "07ffd967-0000-4000-8000-000000000001"
DO_ASSET = "32ebaaf0-0000-4000-8000-000000000001"

NOW = datetime(2026, 10, 23, 11, tzinfo=UTC)  # 北京19:00


def readings(now=NOW, value=8, history=None, temp=29):
    oxygen = {
        "channel_id": DO_CHANNEL, "gateway_id": DO_GATEWAY, "asset_id": DO_ASSET,
        "rule": {"metric_code": 41206, "binding": {"point_id": DO_POINT}},
        "value": value, "observed_at": now.isoformat(), "quality": "SUSPECT",
        "status": "normal", "calibration_state": "UNVERIFIED",
        "history": history if history is not None else [
            {"at": (now - timedelta(seconds=s)).isoformat(), "value": value,
             "quality": "SUSPECT", "gap_before": False} for s in (180, 120, 60, 0)
        ],
    }
    temperature = {
        "gateway_id": DO_GATEWAY, "rule": {"metric_code": 41201, "binding": {"point_id": DO_POINT}},
        "value": temp, "observed_at": now.isoformat(), "quality": "SUSPECT", "status": "normal",
    }
    return [oxygen, temperature]


def predict(metrics=None, now=NOW):
    return build_aeration_advice(YONGXING_STATION, readings(now) if metrics is None else metrics, now)


def test_continuous_high_readings_produce_five_units_and_full_day_energy():
    result = predict()
    assert result["recommended_count"] == 5 and result["state"] == "REDUCE"
    assert result["baseline_kwh"] == 157.5 and result["predicted_kwh"] == 148.5
    assert result["saved_kwh"] == 9 and result["saved_percent"] == 5.71
    assert [row["count"] for row in result["schedule"]] == [5, 7, 1]
    assert result["mode"] == "PREDICTION_REFERENCE" and result["control_enabled"] is False
    assert result["evidence"]["calibration_state"] == "UNVERIFIED"


def test_new_samples_update_units_and_remaining_reduction_window():
    later = NOW + timedelta(hours=1)
    result = predict(readings(later, 6.2), later)
    assert result["recommended_count"] == 6 and result["saved_kwh"] == 3
    assert result["predicted_kwh"] == 154.5  # 剩余2小时少1台


def test_daytime_low_oxygen_can_increase_energy_instead_of_fabricating_savings():
    now = NOW.replace(hour=2)  # 北京10:00
    result = predict(readings(now, 4), now)
    assert result["recommended_count"] == 7 and result["state"] == "INCREASE"
    assert result["predicted_kwh"] == 162 and result["saved_kwh"] == -4.5
    assert result["switch_at"] == (now + timedelta(minutes=30)).isoformat()


@pytest.mark.parametrize("hour", [0, 3, 8, 14, 17, 18])
def test_other_local_hours_never_borrow_current_high_value_for_a_future_reduction(hour):
    now = NOW.replace(hour=0) + timedelta(hours=hour - 8)
    result = predict(readings(now), now)
    assert result["saved_kwh"] == 0 and result["state"] == "BASELINE"


@pytest.mark.parametrize("value", [0, -1, 13, 19, float("nan"), float("inf"), True, None])
def test_invalid_or_suspiciously_high_raw_do_preserves_numeric_baseline(value):
    result = predict(readings(value=value))
    assert result["recommended_count"] == 7
    assert result["saved_kwh"] == 0 and result["evidence"]["do_mg_l"] is None


@pytest.mark.parametrize("change", [
    {"quality": "BAD"}, {"status": "disabled"}, {"status": "quality"},
    {"gateway_id": "another-box"},  # 水温不在同一网关，不能支持减台
    {"rule": {"metric_code": 41206, "binding": {"point_id": "moved"}}},
    {"observed_at": (NOW - timedelta(seconds=121)).isoformat()},
    {"observed_at": (NOW + timedelta(seconds=1)).isoformat()},
])
def test_identity_quality_and_freshness_never_reuse_old_reduction(change):
    metrics = readings()
    metrics[0].update(change)
    assert predict(metrics)["saved_kwh"] == 0


def test_three_declining_samples_are_not_mistaken_for_flat_trend():
    metrics = readings(value=7)
    metrics[0]["history"] = [
        {"at": (NOW - timedelta(seconds=s)).isoformat(), "value": v, "quality": "GOOD"}
        for s, v in [(120, 7.2), (60, 7.1), (0, 7)]
    ]
    result = predict(metrics)
    assert result["evidence"]["trend_mg_l_h"] == pytest.approx(-6)
    assert result["state"] == "INCREASE" and result["saved_kwh"] == 0


@pytest.mark.parametrize("kind", ["duplicate", "gap", "bad", "future", "old_tail"])
def test_unusable_history_cannot_support_a_reduction(kind):
    metrics = readings()
    rows = metrics[0]["history"]
    if kind == "duplicate":
        rows[:] = [deepcopy(rows[-1])] * 4
    elif kind == "gap":
        rows[-2]["gap_before"] = True
    elif kind == "bad":
        rows[-2]["quality"] = "BAD"
    elif kind == "future":
        rows[:] = [{**r, "at": (NOW + timedelta(seconds=i + 1)).isoformat()} for i, r in enumerate(rows)]
    else:
        metrics[0]["observed_at"] = (NOW + timedelta(seconds=1)).isoformat()
    assert predict(metrics)["saved_kwh"] == 0


@pytest.mark.parametrize("temp", [32, 40, None])
def test_warm_or_missing_temperature_prevents_reduction(temp):
    assert predict(readings(temp=temp))["saved_kwh"] == 0


def test_other_pond_temperature_cannot_supply_missing_current_pond_temperature():
    metrics = readings()
    metrics[1]["rule"]["binding"]["point_id"] = "other-pond"
    assert predict(metrics)["saved_kwh"] == 0


def test_scope_no_mutation_and_missing_data_baseline():
    metrics = readings()
    original = deepcopy(metrics)
    assert build_aeration_advice("another-station", metrics, NOW) is None
    predict(metrics)
    assert metrics == original
    assert predict([])["saved_kwh"] == 0


@pytest.mark.parametrize("hour,minute,second", [
    (0, 0, 0), (8, 29, 45), (8, 30, 0), (18, 59, 59), (21, 59, 59), (22, 0, 0), (23, 59, 59),
])
def test_midnight_and_switch_boundaries_cover_exactly_24_hours(hour, minute, second):
    now = datetime(2026, 10, 23, hour, minute, second, tzinfo=UTC) - timedelta(hours=8)
    result = predict(readings(now, 4), now)
    for key in ("schedule", "baseline_schedule"):
        rows = result[key]
        def start(r):
            return datetime.fromisoformat(r["start_at"])

        def stop(r):
            return datetime.fromisoformat(r["end_at"])
        assert start(rows[0]) == now and stop(rows[-1]) == now + timedelta(hours=24)
        assert all(stop(a) == start(b) for a, b in zip(rows, rows[1:], strict=False))
        assert sum((stop(r) - start(r)).total_seconds() for r in rows) == 86400
        assert all(1 <= r["count"] <= 7 for r in rows)
    assert result["baseline_kwh"] == 157.5


def test_expiry_never_refreshes_the_age_of_the_same_sensor_sample():
    metrics = readings()
    result = predict(metrics, NOW + timedelta(seconds=100))
    assert datetime.fromisoformat(result["valid_until"]) == NOW + timedelta(seconds=120)


def test_at_freshness_boundary_returns_a_valid_numeric_baseline_instead_of_expiring_immediately():
    result = predict(readings(), NOW + timedelta(seconds=120))
    assert result["state"] == "BASELINE" and result["saved_kwh"] == 0
    assert datetime.fromisoformat(result["valid_until"]) > datetime.fromisoformat(result["generated_at"])


def test_reduction_expires_when_its_temperature_evidence_expires():
    metrics = readings()
    metrics[1]["observed_at"] = (NOW - timedelta(seconds=119)).isoformat()
    result = predict(metrics)
    assert result["state"] == "REDUCE"
    assert datetime.fromisoformat(result["valid_until"]) == NOW + timedelta(seconds=1)
    assert result["evidence"]["temperature_observed_at"] == metrics[1]["observed_at"]
    assert predict(metrics, NOW + timedelta(seconds=1))["state"] == "BASELINE"


def test_replaced_box_channel_and_asset_still_predict_by_point_and_metric():
    metrics = readings()
    metrics[0].update(channel_id="new-channel", gateway_id="new-box", asset_id="new-asset")
    metrics[1]["gateway_id"] = "new-box"
    result = predict(metrics)
    assert result["state"] == "REDUCE" and result["recommended_count"] == 5
    assert result["evidence"]["channel_id"] == "new-channel"
    assert result["evidence"]["gateway_id"] == "new-box"
    assert result["evidence"]["asset_id"] == "new-asset"


def test_two_matching_oxygen_rows_are_ambiguous_and_never_reduce():
    metrics = readings()
    metrics.append({**deepcopy(metrics[0]), "channel_id": "second"})
    result = predict(metrics)
    assert result["saved_kwh"] == 0 and result["evidence"]["do_mg_l"] is None


def test_reported_oxygen_channel_matches_station_point_and_metric_only():
    from huahai_iot_admin.aeration_advice import reported_oxygen_channel
    row = {"gateway_id": "07ffd967", "channel_id": "3466fb04", "asset_id": "32ebaaf0",
           "point_id": DO_POINT, "metric_code": 41206}
    assert reported_oxygen_channel(YONGXING_STATION, [row]) is row
    assert reported_oxygen_channel(YONGXING_STATION, [{**row, "point_id": "other"}]) is None
    assert reported_oxygen_channel(YONGXING_STATION, [{**row, "metric_code": 41201}]) is None
    assert reported_oxygen_channel(YONGXING_STATION, [row, {**row, "channel_id": "b"}]) is None
    assert reported_oxygen_channel("another-station", [row]) is None
    assert reported_oxygen_channel(YONGXING_STATION, [{**row, "gateway_id": None}]) is None


def test_oxygen_without_gateway_cannot_pair_with_gatewayless_temperature():
    metrics = readings()
    metrics[0]["gateway_id"] = None
    metrics[1]["gateway_id"] = None
    result = predict(metrics)
    assert result["saved_kwh"] == 0 and result["evidence"]["temperature_c"] is None
