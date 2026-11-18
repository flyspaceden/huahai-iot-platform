"""合成数据验证规则语义、证据时点和缺数保护；不读数据库或触发外部服务。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import rule_engine as e

NOW = datetime(2026, 10, 22, 16, 30, tzinfo=UTC)
UNIT = str(uuid4())


def condition(**kwargs):
    return {
        "op": "compare",
        "source": "WATER",
        "metric_code": 41206,
        "statistic": "LATEST",
        "comparison": "LT",
        "value": "4",
        **kwargs,
    }


def row(value="3", at=NOW, **kwargs):
    return {
        "unit_id": UNIT,
        "metric_code": 41206,
        "value_text": value,
        "observed_at": at.isoformat(),
        "source_type": "DEVICE",
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "point_id": "bottom",
        "gateway_id": "gateway",
        "channel_id": "oxygen",
        **kwargs,
    }


def evaluate(c, rows, **kwargs):
    return e.evaluate_condition(c, rows, now=NOW, unit_id=UNIT, stale_after_seconds=120, **kwargs)


def window(statistic="RANGE", **kwargs):
    return condition(
        **{
            "statistic": statistic,
            "window_seconds": 3600,
            "minimum_samples": 2,
            "max_gap_seconds": 1800,
            "minimum_coverage_percent": "90",
            **kwargs,
        }
    )


def definition(**kwargs):
    return {
        "title": "本地合成规则",
        "condition": condition(),
        "severity": "CRITICAL",
        "sustain_seconds": 0,
        "recovery_seconds": 0,
        "stale_after_seconds": 120,
        "unit_ids": [UNIT],
        **kwargs,
    }


def test_each_probe_keeps_its_low_reading_instead_of_averaging():
    result = evaluate(condition(), [row("2"), row("8", point_id="surface", channel_id="other")])
    assert result["truth"] == "TRUE" and len(result["values"]) == 2
    assert {v["value"] for v in result["values"]} == {"2", "8"}


@pytest.mark.parametrize(
    "bad", [{"quality": "BAD"}, {"calibration_state": "UNVERIFIED"}, {"value_text": "NaN"}]
)
def test_latest_invalid_value_does_not_fall_back_to_older_good_value(bad):
    result = evaluate(condition(), [row("8", NOW - timedelta(seconds=30)), row("3", **bad)])
    assert result["truth"] == "UNKNOWN"


def test_known_alarm_survives_unknown_without_fabricated_recovery():
    state, changes = e.transition(
        {},
        evaluate(condition(), [row()]),
        now=NOW,
        effective_at=NOW,
        sustain_seconds=0,
        recovery_seconds=0,
        stale_after_seconds=120,
    )
    assert changes == ["OPEN"]
    missing = evaluate(condition(), [])
    state, changes = e.transition(
        state,
        missing,
        now=NOW + timedelta(seconds=1),
        effective_at=NOW,
        sustain_seconds=0,
        recovery_seconds=0,
        stale_after_seconds=120,
    )
    assert state["active"] and changes == []


@pytest.mark.parametrize(
    "extra",
    [
        {"unit_id": str(uuid4())},
        {"current_source": False},
        {"source_type": "TEST_GENERATOR", "test_only": True},
        {"source_type": "UNKNOWN"},
    ],
)
def test_no_other_pond_moved_unknown_or_test_facts_in_formal_evaluation(extra):
    assert evaluate(condition(), [row(**extra)])["truth"] == "UNKNOWN"


def test_test_only_mode_requires_both_explicit_truth_markers():
    assert (
        evaluate(condition(), [row(source_type="TEST_GENERATOR", test_only=True)], test_only=True)["truth"]
        == "TRUE"
    )
    assert evaluate(condition(), [row(source_type="TEST_GENERATOR")], test_only=True)["truth"] == "UNKNOWN"
    assert evaluate(condition(), [row()], test_only=True)["truth"] == "UNKNOWN"


def test_latest_future_or_expired_value_is_not_current_normal():
    assert evaluate(condition(), [row(at=NOW + timedelta(seconds=1))])["truth"] == "UNKNOWN"
    assert evaluate(condition(), [row(at=NOW - timedelta(seconds=121))])["truth"] == "UNKNOWN"


def test_combination_three_valued_logic_keeps_missing_evidence():
    missing = condition(metric_code=41207)
    result = evaluate({"op": "any", "conditions": [condition(), missing]}, [row()])
    assert result["truth"] == "TRUE" and result["missing"]
    result = evaluate({"op": "all", "alignment_seconds": 30, "conditions": [condition(), missing]}, [row()])
    assert result["truth"] == "UNKNOWN"
    result = evaluate(
        {"op": "all", "alignment_seconds": 30, "conditions": [condition(), missing]}, [row("8")]
    )
    assert result["truth"] == "FALSE" and result["missing"]


def test_all_true_conditions_need_matching_measurement_times():
    c = {"op": "all", "alignment_seconds": 10, "conditions": [condition(), condition(metric_code=41207)]}
    values = [row(), row("1", NOW - timedelta(seconds=20), metric_code=41207, channel_id="ammonia")]
    assert evaluate(c, values)["truth"] == "UNKNOWN"


def test_range_and_first_last_change_are_different_algorithms():
    rows = [row("7", NOW - timedelta(hours=1)), row("9", NOW - timedelta(minutes=30)), row("7.1")]
    assert evaluate(window(comparison="GT", value="0.5"), rows)["truth"] == "TRUE"
    assert evaluate(window("CHANGE", comparison="GT", value="0.5"), rows)["truth"] == "FALSE"


def test_local_natural_day_range_does_not_include_yesterday():
    rows = [row("9", NOW - timedelta(hours=1)), row("7", NOW - timedelta(minutes=30)), row("7.2")]
    c = condition(
        statistic="DAY_RANGE",
        timezone="Asia/Shanghai",
        minimum_samples=2,
        max_gap_seconds=1800,
        minimum_coverage_percent="90",
        comparison="GT",
        value="0.5",
    )
    assert evaluate(c, rows)["truth"] == "FALSE"
    assert evaluate(window(comparison="GT", value="0.5"), rows)["truth"] == "TRUE"


def test_time_window_requires_coverage_and_no_unsupported_gaps():
    c = window()
    assert evaluate(c, [row("3", NOW - timedelta(minutes=2)), row("8")])["truth"] == "UNKNOWN"
    assert evaluate(c, [row("3", NOW - timedelta(hours=1)), row("8")])["truth"] == "UNKNOWN"
    assert evaluate(c, [row("3"), row("8")])["truth"] == "UNKNOWN"


def test_zero_percentage_start_and_unconfirmed_baseline_are_unknown():
    c = window("PERCENT_CHANGE", comparison="GT", value="10")
    rows = [row("0", NOW - timedelta(hours=1)), row("1", NOW - timedelta(minutes=30)), row("2")]
    assert evaluate(c, rows)["truth"] == "UNKNOWN"
    c = condition(statistic="DEVIATION_PERCENT", baseline_id="b", baseline_version=2)
    assert evaluate(c, [row()])["truth"] == "UNKNOWN"


def test_fixed_baseline_version_pond_point_and_expiry_are_enforced():
    c = condition(
        statistic="DEVIATION_PERCENT", baseline_id="b", baseline_version=2, comparison="GT", value="10"
    )
    base = {
        "status": "CONFIRMED",
        "version": 2,
        "value": "2",
        "unit_id": UNIT,
        "metric_code": 41206,
        "point_id": "bottom",
        "valid_from": (NOW - timedelta(days=1)).isoformat(),
    }
    result = evaluate(c, [row()], baselines={"b": base})
    assert result["truth"] == "TRUE" and result["evidence"][0]["baseline_version"] == 2
    assert result["evidence"][0]["baseline_value"] == "2"
    for changed in [
        {"version": 3},
        {"point_id": "other"},
        {"unit_id": str(uuid4())},
        {"valid_until": NOW.isoformat()},
        {"value": "0"},
    ]:
        assert evaluate(c, [row()], baselines={"b": {**base, **changed}})["truth"] == "UNKNOWN"


def test_spatial_difference_requires_exact_points_and_synchronized_valid_reference():
    c = condition(
        statistic="SPATIAL_DIFFERENCE",
        point_id="surface",
        reference_point_id="bottom",
        alignment_seconds=10,
        comparison="GT",
        value="3",
    )
    assert evaluate(c, [row("2"), row("8", point_id="surface", channel_id="surface")])["truth"] == "TRUE"
    assert (
        evaluate(
            c, [row("2", NOW - timedelta(seconds=20)), row("8", point_id="surface", channel_id="surface")]
        )["truth"]
        == "UNKNOWN"
    )
    assert (
        evaluate(c, [row("2", quality="BAD"), row("8", point_id="surface", channel_id="surface")])["truth"]
        == "UNKNOWN"
    )


@pytest.mark.parametrize("offset,alignment", [(-1000, 3600), (5, 10)])
def test_spatial_reference_must_be_fresh_and_not_future_even_with_wide_alignment(offset, alignment):
    c = condition(
        statistic="SPATIAL_DIFFERENCE",
        point_id="surface",
        reference_point_id="bottom",
        alignment_seconds=alignment,
        comparison="GT",
        value="3",
    )
    values = [row("2", NOW + timedelta(seconds=offset)), row("8", point_id="surface", channel_id="surface")]
    assert evaluate(c, values)["truth"] == "UNKNOWN"


def test_restart_or_unobserved_gap_does_not_count_as_sustained_anomaly_or_recovery():
    first = evaluate(condition(), [row()])
    state, changes = e.transition(
        {}, first, now=NOW, effective_at=NOW, sustain_seconds=60, recovery_seconds=60, stale_after_seconds=120
    )
    assert changes == []
    later = NOW + timedelta(hours=1)
    result = e.evaluate_condition(
        condition(), [row(at=later)], now=later, unit_id=UNIT, stale_after_seconds=120
    )
    state, changes = e.transition(
        state,
        result,
        now=later,
        effective_at=NOW,
        sustain_seconds=60,
        recovery_seconds=60,
        stale_after_seconds=120,
    )
    assert changes == [] and state["bad_since"] == later.isoformat()


def test_forecast_uses_valid_future_time_but_new_issued_batch_as_evidence_clock():
    issued = NOW - timedelta(minutes=5)
    rows = [
        row(
            str(20 + i),
            metric_code=41101,
            input_source="WEATHER_FORECAST",
            source_type="WEATHER_FORECAST",
            calibration_state="NOT_APPLICABLE",
            valid_at=(NOW + timedelta(hours=i)).isoformat(),
            issued_at=issued.isoformat(),
            expires_at=(NOW + timedelta(days=1)).isoformat(),
        )
        for i in range(1, 25)
    ]
    c = window(
        "MAX",
        metric_code=41101,
        source="WEATHER_FORECAST",
        forecast_hours=24,
        window_seconds=86400,
        max_gap_seconds=3600,
        comparison="GT",
        value="40",
    )
    result = e.evaluate_condition(c, rows, now=NOW, unit_id=UNIT, stale_after_seconds=3600)
    assert result["truth"] == "TRUE" and result["observed_at"] == issued.isoformat()
    assert all(x.get("valid_at") and x.get("issued_at") for x in result["evidence"])
    # 旧批次更高的值不能混进当前版本的预测。
    old = [{**r, "issued_at": (issued - timedelta(hours=1)).isoformat(), "value_text": "99"} for r in rows]
    result = e.evaluate_condition(
        {**c, "value": "90"}, old + rows, now=NOW, unit_id=UNIT, stale_after_seconds=3600
    )
    assert result["truth"] == "FALSE"


def test_rule_start_uses_fresh_existing_value_without_backdating_duration():
    old = row(at=NOW - timedelta(seconds=2))
    result = evaluate(condition(), [old])
    _, changes = e.transition(
        {}, result, now=NOW, effective_at=NOW, sustain_seconds=0, recovery_seconds=0, stale_after_seconds=120
    )
    assert changes == ["OPEN"]
    state, changes = e.transition(
        {}, result, now=NOW, effective_at=NOW, sustain_seconds=10, recovery_seconds=0, stale_after_seconds=120
    )
    assert not changes and state["bad_since"] == NOW.isoformat()
    state, changes = e.transition(
        state,
        result,
        now=NOW + timedelta(seconds=20),
        effective_at=NOW,
        sustain_seconds=10,
        recovery_seconds=0,
        stale_after_seconds=120,
    )
    assert not changes
    fresh = e.evaluate_condition(
        condition(),
        [row(at=NOW + timedelta(seconds=10))],
        now=NOW + timedelta(seconds=10),
        stale_after_seconds=120,
        unit_id=UNIT,
    )
    _, changes = e.transition(
        state,
        fresh,
        now=NOW + timedelta(seconds=10),
        effective_at=NOW,
        sustain_seconds=10,
        recovery_seconds=0,
        stale_after_seconds=120,
    )
    assert changes == ["OPEN"]


def test_fixed_local_schedule_handles_midnight_and_exclusive_end():
    s = {"start": "22:00", "end": "06:00", "timezone": "Asia/Shanghai"}
    assert e.in_time_window(s, NOW)
    assert not e.in_time_window(s, NOW.replace(hour=22, minute=0))
    assert e.in_time_window(s, NOW.replace(hour=14, minute=0))


@pytest.mark.parametrize(
    "change",
    [
        {"severity": "OTHER"},
        {"sustain_seconds": True},
        {"unit_ids": []},
        {"unexpected": "eval(1)"},
        {"time_window": {"start": "22:00", "end": "22:00", "timezone": "Asia/Shanghai"}},
    ],
)
def test_definition_rejects_untyped_or_ambiguous_configuration(change):
    with pytest.raises(ValueError):
        e.validate_definition(definition(**change))


def test_parser_is_bounded_and_does_not_accept_unregistered_metric_or_expressions():
    with pytest.raises(ValueError):
        e.validate_condition(condition(value="__import__('os')"))
    with pytest.raises(ValueError):
        e.validate_condition(condition(), metric_codes={41201})
    node = condition()
    for _ in range(8):
        node = {"op": "all", "conditions": [node], "alignment_seconds": 0}
    with pytest.raises(ValueError):
        e.validate_condition(node)


def test_automatic_checks_allow_low_oxygen_without_manual_calibration():
    result = evaluate(condition(), [row("2", calibration_state="AUTO_CHECKED")])
    assert result["truth"] == "TRUE"
    assert result["values"][0]["value"] == "2"
    assert evaluate(condition(), [row("2", calibration_state="AUTO_CHECKED", quality="BAD")])["truth"] == "UNKNOWN"
