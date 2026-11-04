"""测点实际移位只隔离相应探头的旧基线，不伪造新位置采样。"""
from datetime import timedelta
from uuid import uuid4

import pytest

from test_rule_engine import NOW, UNIT, condition, evaluate, row, window

BASE = str(uuid4())


def baseline(snapshot=None):
    value = {"baseline_id": BASE, "version": 2, "status": "CONFIRMED", "unit_id": UNIT,
             "metric_code": 41206, "value": "4", "valid_from": NOW - timedelta(days=1),
             "valid_until": NOW + timedelta(days=1)}
    if snapshot is not None:
        value["position_snapshot"] = snapshot
    return {(BASE, 2): value}


def profile(epoch="old", moved=False, **kwargs):
    return {"state": "RESOLVED", "position_epoch": epoch, "profile_version": 1,
            "position_action": "MOVE" if moved else "INITIAL", "has_moved": moved,
            "layer": "底层", "measurement_role": "底层溶氧", "actual_at": (NOW - timedelta(seconds=10)).isoformat(), **kwargs}


def snapshot(**epochs):
    return {"schema_version": 1, "points": {point: profile(epoch) for point, epoch in epochs.items()}}


def deviation(rows, bases):
    return evaluate(condition(statistic="DEVIATION_PERCENT", comparison="GT", value="10",
                              baseline_id=BASE, baseline_version=2), rows, baselines=bases)


def test_legacy_baseline_keeps_initial_position_but_not_moved_probe():
    assert deviation([row("5")], baseline())["truth"] == "TRUE"
    assert deviation([row("5", point_profile=profile())], baseline())["truth"] == "TRUE"
    result = deviation([row("5", point_profile=profile("new", True))], baseline())
    assert result["truth"] == "UNKNOWN" and any("重新确认" in message for message in result["missing"])


def test_unitwide_baseline_only_pauses_moved_probe_and_reconfirmation_is_explicit():
    old = baseline(snapshot(bottom="old", other="unchanged"))
    rows = [row("5", point_profile=profile("new", True)),
            row("5", point_id="other", channel_id="other", point_profile=profile("unchanged"))]
    result = deviation(rows, old)
    assert result["truth"] == "TRUE"
    assert {item["point_id"] for item in result["evidence"]} == {"other"}
    assert deviation(rows[:1], old)["truth"] == "UNKNOWN"
    confirmed = baseline(snapshot(bottom="new"))
    result = deviation(rows[:1], confirmed)
    assert result["truth"] == "TRUE" and result["evidence"][0]["point_profile"]["position_epoch"] == "new"


@pytest.mark.parametrize("bad", [None, {}, {"state": "CONFLICT", "has_moved": True},
                                      profile(position_epoch=None), profile(has_moved="false")])
def test_new_confirmed_baseline_requires_position_proof(bad):
    assert deviation([row("5", point_profile=bad)], baseline(snapshot(bottom="old")))["truth"] == "UNKNOWN"


def test_known_move_without_new_sampling_cannot_reuse_old_position_as_current():
    original = row("2", at=NOW - timedelta(seconds=30), point_profile=profile(position_valid_until=NOW.isoformat()))
    assert evaluate(condition(), [original])["truth"] == "UNKNOWN"
    original["point_profile"]["position_valid_until"] = (NOW + timedelta(seconds=1)).isoformat()
    assert evaluate(condition(), [original])["truth"] == "TRUE"


def test_window_does_not_mix_positions_and_evidence_freezes_selected_profile():
    rows = [row("2", at=NOW - timedelta(seconds=30), point_profile=profile(position_valid_until=(NOW - timedelta(seconds=10)).isoformat())),
            row("5", point_profile=profile("new", True))]
    result = evaluate(window(window_seconds=60, minimum_samples=2, max_gap_seconds=60,
                             minimum_coverage_percent="1"), rows)
    assert result["truth"] == "UNKNOWN"
    result = evaluate(condition(comparison="GT", value="4"), rows)
    assert result["truth"] == "TRUE"
    rows[-1]["point_profile"]["layer"] = "更改后的标签"
    assert result["evidence"][0]["point_profile"]["layer"] == "底层"


def test_movement_restarts_pending_duration_but_does_not_clear_active_warning():
    from huahai_iot_farm.rule_engine import transition

    result = evaluate(condition(), [row("2", point_profile=profile("new", True))])
    assert result["position_context_at"] == (NOW - timedelta(seconds=10)).isoformat()
    old = {"active": False, "effective_at": (NOW - timedelta(seconds=120)).isoformat(),
           "bad_since": (NOW - timedelta(seconds=90)).isoformat()}
    state, actions = transition(old, result, now=NOW, effective_at=NOW-timedelta(seconds=120),
                                sustain_seconds=60, recovery_seconds=60, stale_after_seconds=120)
    assert not state.get("active") and actions == [] and state["bad_since"] == NOW.isoformat()
    state, actions = transition({**old, "active": True}, result, now=NOW, effective_at=NOW-timedelta(seconds=120),
                                sustain_seconds=60, recovery_seconds=60, stale_after_seconds=120)
    assert state["active"] and actions == []


def test_unknown_layer_does_not_remove_canonical_absolute_value_protection():
    data = row("2", point_profile={"state": "UNPROVEN", "has_moved": True})
    assert evaluate(condition(), [data])["truth"] == "TRUE"
    assert deviation([data], baseline())["truth"] == "UNKNOWN"
    assert evaluate(condition(measurement_role="底层溶氧"), [data])["truth"] == "UNKNOWN"


def test_movement_time_remains_the_clock_basis_after_later_attribute_correction():
    data = row("2", point_profile=profile("new", True, position_action="INITIAL",
                movement_actual_at=(NOW-timedelta(seconds=30)).isoformat()))
    assert evaluate(condition(), [data])["position_context_at"] == (NOW-timedelta(seconds=30)).isoformat()


def test_initial_digital_registration_does_not_expire_recent_absolute_measurement():
    data = row("2", at=NOW-timedelta(seconds=10), point_profile=profile(
        valid_until=(NOW-timedelta(seconds=5)).isoformat(), position_valid_until=None))
    assert evaluate(condition(), [data])["truth"] == "TRUE"
    assert evaluate(condition(measurement_role="底层溶氧"), [data])["truth"] == "UNKNOWN"
