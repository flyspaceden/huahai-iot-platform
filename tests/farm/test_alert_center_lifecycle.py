"""智能方案内存集成：显式测试来源，不调用worker、数据库、通知或真实采集。"""

from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

from test_rule_engine import NOW, UNIT, condition, definition, row

from huahai_iot_farm import point_profiles as points
from huahai_iot_farm import rule_engine as engine


def scenario():
    point, baseline_id = str(uuid4()), str(uuid4())
    binding = {
        "binding_id": str(uuid4()),
        "point_id": point,
        "valid_from": NOW - timedelta(days=1),
        "valid_until": None,
    }
    initial = {
        "unit_id": UNIT,
        "point_id": point,
        "change_id": str(uuid4()),
        "version": 1,
        "operation": "CREATE",
        "position_action": "INITIAL",
        "position_epoch": str(uuid4()),
        "actual_at": NOW - timedelta(minutes=10),
        "recorded_at": NOW - timedelta(minutes=10),
        "measurement_role": "测试底层",
        "layer": "底层",
        "depth_m": "0.5",
        "attribution_snapshot": {"managed": False, **binding},
    }
    context = {"changes": [initial], "legacy_bindings": [binding]}
    profile = points.resolve_profile(UNIT, point, NOW, context, initial["attribution_snapshot"])
    baseline = {
        "baseline_id": baseline_id,
        "version": 2,
        "status": "CONFIRMED",
        "unit_id": UNIT,
        "point_id": point,
        "metric_code": 41206,
        "value": "6",
        "unit": "mg/L",
        "valid_from": NOW - timedelta(days=1),
        "valid_until": NOW + timedelta(days=1),
        "position_snapshot": {"schema_version": 1, "points": {point: deepcopy(profile)}},
    }
    absolute = condition(point_id=point)
    deviation = condition(
        point_id=point,
        statistic="DEVIATION_PERCENT",
        comparison="LT",
        value="-20",
        baseline_id=baseline_id,
        baseline_version=2,
    )
    rule = engine.validate_definition(
        definition(
            condition={"op": "all", "alignment_seconds": 0, "conditions": [absolute, deviation]},
            sustain_seconds=30,
            recovery_seconds=20,
        )
    )
    return point, baseline_id, context, baseline, rule


def sample(point, value, seconds):
    return row(
        value,
        NOW + timedelta(seconds=seconds),
        point_id=point,
        source_type="TEST_GENERATOR",
        test_only=True,
        current_source=True,
        data_truth="TEST_ONLY",
    )


def decide(rule, context, baseline_id, baseline, readings, seconds, state=None):
    projected = points.project_rows(UNIT, readings, context)
    assert all(value["source_type"] == "TEST_GENERATOR" and value["test_only"] is True for value in projected)
    result = engine.evaluate_condition(
        rule["condition"],
        projected,
        now=NOW + timedelta(seconds=seconds),
        unit_id=UNIT,
        stale_after_seconds=rule["stale_after_seconds"],
        baselines={(baseline_id, baseline["version"]): baseline},
        test_only=True,
    )
    state, actions = engine.transition(
        state,
        result,
        now=NOW + timedelta(seconds=seconds),
        effective_at=NOW,
        sustain_seconds=rule["sustain_seconds"],
        recovery_seconds=rule["recovery_seconds"],
        stale_after_seconds=rule["stale_after_seconds"],
    )
    return state, actions, result


def test_test_only_smart_plan_lifecycle_requires_fresh_samples_after_activation():
    point, baseline_id, context, baseline, rule = scenario()
    before_activation = sample(point, "3", -5)
    state, actions, result = decide(rule, context, baseline_id, baseline, [before_activation], 0)
    assert result["truth"] == "TRUE" and actions == []
    assert state["bad_since"] == NOW.isoformat()
    state, actions, _ = decide(rule, context, baseline_id, baseline, [before_activation], 20, state)
    assert actions == [] and not state.get("active")
    fresh = sample(point, "3", 21)
    state, actions, _ = decide(rule, context, baseline_id, baseline, [fresh], 21, state)
    assert actions == []
    state, actions, _ = decide(rule, context, baseline_id, baseline, [fresh], 60, state)
    assert actions == [] and not state.get("active")
    state, actions, _ = decide(rule, context, baseline_id, baseline, [sample(point, "3", 61)], 61, state)
    assert actions == ["OPEN"] and state["active"] is True
    healthy = sample(point, "6", 70)
    state, actions, result = decide(rule, context, baseline_id, baseline, [healthy], 70, state)
    assert result["truth"] == "FALSE" and actions == [] and state["active"] is True
    state, actions, _ = decide(rule, context, baseline_id, baseline, [healthy], 100, state)
    assert actions == [] and state["active"] is True
    state, actions, _ = decide(rule, context, baseline_id, baseline, [sample(point, "6", 101)], 101, state)
    assert actions == ["RECOVER"] and state["active"] is False
    state, actions, _ = decide(rule, context, baseline_id, baseline, [sample(point, "3", 110)], 110, state)
    assert actions == [] and state["active"] is False
    state, actions, _ = decide(rule, context, baseline_id, baseline, [sample(point, "3", 141)], 141, state)
    assert actions == ["OPEN"] and state["active"] is True


def test_moved_probe_old_baseline_stays_unknown_while_absolute_bound_still_protects():
    point, baseline_id, context, baseline, rule = scenario()
    rule.update(sustain_seconds=0, recovery_seconds=0)
    frozen_baseline = deepcopy(baseline)
    state, actions, _ = decide(rule, context, baseline_id, baseline, [sample(point, "3", 0)], 0)
    assert actions == ["OPEN"] and state["active"] is True
    initial = context["changes"][0]
    moved = {
        **initial,
        "change_id": str(uuid4()),
        "position_action": "MOVE",
        "position_epoch": str(uuid4()),
        "actual_at": NOW + timedelta(seconds=30),
        "recorded_at": NOW + timedelta(seconds=30),
        "measurement_role": None,
        "layer": None,
        "depth_m": None,
    }
    context["changes"].append(moved)
    state, actions, result = decide(rule, context, baseline_id, baseline, [sample(point, "3", 20)], 40, state)
    assert result["truth"] == "UNKNOWN" and actions == [] and state["active"] is True
    fresh = sample(point, "3", 40)
    state, actions, result = decide(rule, context, baseline_id, baseline, [fresh], 40, state)
    assert result["truth"] == "UNKNOWN" and actions == [] and state["active"] is True
    assert any("重新确认" in message for message in result["missing"])
    projected = points.project_rows(UNIT, [fresh], context)
    absolute = engine.evaluate_condition(
        condition(point_id=point),
        projected,
        now=NOW + timedelta(seconds=40),
        unit_id=UNIT,
        stale_after_seconds=120,
        test_only=True,
    )
    assert absolute["truth"] == "TRUE"
    rechecked = deepcopy(baseline)
    rechecked.update(
        version=3, position_snapshot={"schema_version": 1, "points": {point: projected[0]["point_profile"]}}
    )
    new_rule = deepcopy(rule)
    new_rule["condition"]["conditions"][1]["baseline_version"] = 3
    _, _, restored = decide(new_rule, context, baseline_id, rechecked, [fresh], 40, state)
    assert restored["truth"] == "TRUE" and baseline == frozen_baseline
