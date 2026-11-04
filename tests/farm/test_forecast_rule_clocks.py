"""预报有效期计时与真实采样计时分开；不访问提供方或数据库。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from huahai_iot_farm import rule_engine as engine

NOW = datetime(2026, 10, 22, 16, tzinfo=UTC)
UNIT = str(uuid4())
ISSUED = NOW - timedelta(minutes=20)


def actual(code=41206, value="3", at=NOW):
    return {
        "unit_id": UNIT,
        "metric_code": code,
        "observed_at": at.isoformat(),
        "value_text": value,
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "source_type": "DEVICE",
        "point_id": "pond",
        "channel_id": str(code),
    }


def predicted(expires=NOW + timedelta(days=1)):
    return [
        {
            "unit_id": UNIT,
            "metric_code": 41101,
            "value_text": "30",
            "input_source": "WEATHER_FORECAST",
            "source_type": "WEATHER_FORECAST",
            "quality": "GOOD",
            "calibration_state": "NOT_APPLICABLE",
            "point_id": "weather",
            "channel_id": "air",
            "issued_at": ISSUED.isoformat(),
            "valid_at": (NOW + timedelta(hours=i)).isoformat(),
            "expires_at": expires.isoformat(),
        }
        for i in range(1, 25)
    ]


def observed_condition(code=41206, value="4", comparison="LT"):
    return {
        "op": "compare",
        "source": "WATER",
        "metric_code": code,
        "statistic": "LATEST",
        "comparison": comparison,
        "value": value,
    }


def forecast_condition():
    return {
        "op": "compare",
        "source": "WEATHER_FORECAST",
        "metric_code": 41101,
        "statistic": "MAX",
        "comparison": "GT",
        "value": "25",
        "forecast_hours": 24,
        "window_seconds": 86400,
        "minimum_samples": 2,
        "max_gap_seconds": 3600,
        "minimum_coverage_percent": "90",
    }


def evaluate(condition, rows, seconds, stale=3600):
    return engine.evaluate_condition(
        condition, rows, now=NOW + timedelta(seconds=seconds), stale_after_seconds=stale, unit_id=UNIT
    )


def advance(state, result, seconds, stale=3600):
    return engine.transition(
        state,
        result,
        now=NOW + timedelta(seconds=seconds),
        effective_at=NOW,
        sustain_seconds=60,
        recovery_seconds=60,
        stale_after_seconds=stale,
    )


def test_same_valid_forecast_counts_wall_time_without_changing_publication_evidence():
    state, fingerprints = {}, []
    for seconds in (0, 30, 60):
        result = evaluate(forecast_condition(), predicted(), seconds)
        assert result["truth"] == "TRUE" and result["observed_at"] == ISSUED.isoformat()
        assert result["clock_mode"] == "FORECAST_VALIDITY"
        fingerprints.append(result["input_fingerprint"])
        state, changes = advance(state, result, seconds)
        assert changes == (["OPEN"] if seconds == 60 else [])
    assert len(set(fingerprints)) == 1
    assert state["last_observed_at"] == ISSUED.isoformat()
    assert state["last_clock_at"] == (NOW + timedelta(seconds=60)).isoformat()


def test_mixed_rule_aligns_and_advances_only_required_live_measurements():
    condition = {
        "op": "all",
        "conditions": [observed_condition(), forecast_condition()],
        "alignment_seconds": 60,
    }
    state = {}
    for seconds in (0, 30, 60):
        at = NOW + timedelta(seconds=seconds)
        result = evaluate(condition, [actual(at=at), *predicted()], seconds)
        assert result["truth"] == "TRUE"
        assert result["clock_mode"] == "OBSERVATION" and result["clock_at"] == at.isoformat()
        assert result["forecast_issued_at"] == ISSUED.isoformat()
        state, changes = advance(state, result, seconds)
        assert changes == (["OPEN"] if seconds == 60 else [])


def test_valid_forecast_does_not_advance_a_repeated_old_live_sample():
    for operator in ("all", "any"):
        condition = {
            "op": operator,
            "conditions": [observed_condition(), forecast_condition()],
            "alignment_seconds": 60,
        }
        state = {}
        for seconds in (0, 30, 60, 90):
            result = evaluate(condition, [actual(), *predicted()], seconds)
            assert result["truth"] == "TRUE" and result["clock_mode"] == "OBSERVATION"
            state, changes = advance(state, result, seconds)
            assert not changes and not state.get("active")


def test_forecast_expiration_or_rule_maximum_age_cannot_complete_a_pending_duration():
    for expires, stale in [(NOW + timedelta(seconds=45), 3600), (NOW + timedelta(days=1), 1230)]:
        state = {}
        for seconds in (0, 30, 60):
            result = evaluate(forecast_condition(), predicted(expires), seconds, stale)
            state, changes = advance(state, result, seconds, stale)
            assert not changes and not state.get("active")
        assert result["truth"] == "UNKNOWN" and "bad_since" not in state


def test_nested_alignment_keeps_all_required_measurement_timestamps():
    inner = {
        "op": "all",
        "alignment_seconds": 300,
        "conditions": [observed_condition(), observed_condition(41202, "8")],
    }
    outer = {
        "op": "all",
        "alignment_seconds": 60,
        "conditions": [inner, observed_condition(41201, "25", "GT"), forecast_condition()],
    }
    rows = [actual(), actual(41202, "7", NOW + timedelta(seconds=90)), actual(41201, "30"), *predicted()]
    result = evaluate(outer, rows, 90)
    assert all(child["truth"] == "TRUE" for child in result["children"])
    assert result["truth"] == "UNKNOWN"
    assert "组合条件采样时间不匹配" in result["missing"]


def test_cached_forecast_evaluation_and_expired_certificate_cannot_fake_new_checks():
    result = evaluate(forecast_condition(), predicted(), 0)
    state, _ = advance({}, result, 0)
    state, changes = advance(state, result, 60)
    assert not changes and not state.get("active")
    expired = {**result, "clock_valid_until": (NOW + timedelta(seconds=45)).isoformat()}
    state, changes = advance(state, expired, 60)
    assert not changes and state["decision"] == "UNKNOWN" and "bad_since" not in state


def test_nested_any_preserves_alternative_proofs_for_outer_alignment():
    any_water = {
        "op": "any",
        "alignment_seconds": 0,
        "conditions": [observed_condition(), observed_condition(41202, "8")],
    }
    outer = {"op": "all", "alignment_seconds": 60, "conditions": [any_water, forecast_condition()]}
    rows = [actual(at=NOW - timedelta(seconds=120)), actual(41202, "7"), *predicted()]
    result = evaluate(outer, rows, 0)
    assert result["truth"] == "TRUE" and result["clock_at"] == NOW.isoformat()

    # 不能贪选ANY的最新分支；旧分支可能才与另一个必需实测匹配。
    old = NOW - timedelta(seconds=90)
    outer["conditions"].append(observed_condition(41201, "25", "GT"))
    result = evaluate(outer, [actual(at=old), actual(41202, "7"), actual(41201, "30", old), *predicted()], 0)
    assert result["truth"] == "TRUE" and result["clock_at"] == old.isoformat()


def test_temporally_required_forecast_is_not_classified_as_independent_actual_proof():
    alternative = {
        "op": "any",
        "alignment_seconds": 0,
        "conditions": [observed_condition(), forecast_condition()],
    }
    outer = {
        "op": "all",
        "alignment_seconds": 60,
        "conditions": [alternative, observed_condition(41202, "8")],
    }
    result = evaluate(outer, [actual(at=NOW - timedelta(seconds=120)), actual(41202, "7"), *predicted()], 0)
    assert result["truth"] == "TRUE" and result["requires_forecast"]
    assert result["measurement_times"] == [NOW.isoformat()]
    assert result["supporting_paths"] == [[0, 1], [1]]
    assert 0 not in result["supporting_input_indices"] and 1 in result["supporting_input_indices"]
    assert len(result["supporting_input_indices"]) == 25


def test_expired_previous_batch_cannot_lend_its_pending_duration_to_a_late_new_batch():
    state = {}
    for seconds in (0, 30):
        result = evaluate(forecast_condition(), predicted(NOW + timedelta(seconds=45)), seconds)
        state, changes = advance(state, result, seconds)
        assert not changes
    next_batch = [{**r, "issued_at": (NOW + timedelta(seconds=60)).isoformat()} for r in predicted()]
    result = evaluate(forecast_condition(), next_batch, 60)
    state, changes = advance(state, result, 60)
    assert not changes and state["bad_since"] == (NOW + timedelta(seconds=60)).isoformat()
    state, changes = advance(state, evaluate(forecast_condition(), next_batch, 120), 120)
    assert changes == ["OPEN"]


def test_switching_to_measurement_clock_does_not_backdate_the_new_pending_period():
    condition = {
        "op": "any",
        "alignment_seconds": 0,
        "conditions": [observed_condition(), forecast_condition()],
    }
    state = {}
    for seconds in (0, 30):
        state, changes = advance(
            state, evaluate(condition, [actual(value="8"), *predicted()], seconds), seconds
        )
        assert not changes and state["clock_mode"] == "FORECAST_VALIDITY"
    state, changes = advance(state, evaluate(condition, [actual(), *predicted()], 60), 60)
    assert not changes and state["bad_since"] == (NOW + timedelta(seconds=60)).isoformat()
    for seconds in (61, 120):
        result = evaluate(condition, [actual(at=NOW + timedelta(seconds=seconds)), *predicted()], seconds)
        state, changes = advance(state, result, seconds)
        assert changes == (["OPEN"] if seconds == 120 else [])


def test_proof_combinations_are_bounded_and_excess_is_unknown_not_safe():
    conditions, rows = [], []
    for index in range(7):
        pair = []
        for choice in range(2):
            code = 41200 + index * 2 + choice
            pair.append(observed_condition(code))
            rows.append(actual(code, at=NOW + timedelta(seconds=index * 2 + choice)))
        conditions.append({"op": "any", "alignment_seconds": 0, "conditions": pair})
    result = evaluate({"op": "all", "alignment_seconds": 300, "conditions": conditions}, rows, 30)
    assert result["truth"] == "UNKNOWN"
    assert any("可选依据过多" in message for message in result["missing"])


def test_zero_duration_still_judges_immediately_when_the_clock_mode_restarts():
    for operator, old_value, new_value, measured_value, expected in [
        ("all", "20", "30", "3", ["OPEN"]),
        ("any", "30", "20", "8", ["RECOVER"]),
    ]:
        condition = {
            "op": operator,
            "alignment_seconds": 60,
            "conditions": [observed_condition(), forecast_condition()],
        }
        initial_forecast = [{**r, "value_text": old_value} for r in predicted()]
        initial = evaluate(condition, initial_forecast, 0)
        state, _ = engine.transition(
            {},
            initial,
            now=NOW,
            effective_at=NOW,
            sustain_seconds=0,
            recovery_seconds=0,
            stale_after_seconds=3600,
        )
        updated = [
            {**r, "value_text": new_value, "issued_at": (NOW + timedelta(seconds=60)).isoformat()}
            for r in predicted()
        ]
        current = evaluate(condition, [actual(value=measured_value), *updated], 60)
        _, changes = engine.transition(
            state,
            current,
            now=NOW + timedelta(seconds=60),
            effective_at=NOW,
            sustain_seconds=0,
            recovery_seconds=0,
            stale_after_seconds=3600,
        )
        assert changes == expected


def test_selected_input_indices_distinguish_two_true_probes_at_one_condition():
    older = {**actual(at=NOW - timedelta(seconds=90)), "point_id": "old-probe"}
    newer = {**actual(), "point_id": "new-probe"}
    result = evaluate(observed_condition(), [older, newer], 0)
    assert result["truth"] == "TRUE" and len(result["values"]) == 2
    assert result["supporting_paths"] == [[]]
    assert result["supporting_input_indices"] == [1]
    assert {item["input_index"] for item in result["evidence"]} == {0, 1}
