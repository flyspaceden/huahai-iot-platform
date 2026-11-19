"""预警状态机的质量、乱序、持续恢复与身份边界。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import pond_alerts as p
from huahai_iot_farm.permissions import FARMER_BASE, baseline, route_permission
from huahai_iot_farm.pond_alert_worker import run_once

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)


def rule(**values):
    return p.AlertRule(
        rule_id=uuid4(),
        metric_code=41206,
        lower="4",
        severity="CRITICAL",
        sustain_seconds=0,
        recovery_seconds=0,
        stale_after_seconds=120,
        **values,
    )


def reading(at=NOW, value="3", **values):
    return {
        "observed_at": at.isoformat(),
        "value_text": value,
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "source_type": "DEVICE",
        "gateway_id": "g",
        "channel_id": "c",
        "point_id": "p",
        **values,
    }


def test_configuration_is_an_explicit_action_and_route_rechecks_inside_transaction():
    assert "iot.alerts.configure" not in FARMER_BASE
    assert "iot.alerts.configure" not in baseline("MANAGER")
    assert "iot.alerts.configure" not in baseline("COMPANY_ADMIN")
    assert route_permission("/organizations/company/alert-center", "GET") is None  # 已停用，返回“请更新小程序”
    assert route_permission("/organizations/company/alerts", "GET") == "iot.alerts.read"  # 新预警列表
    assert route_permission("/organizations/company/units/u/alert-rules", "PUT") is None
    assert p.NotificationPolicy().mode == "DISABLED"
    assert p.NotificationPolicy().repeat_seconds is None


@pytest.mark.parametrize(
    "values",
    [
        {"upper": "3"},
        {"recovery_lower": "3"},
        {"recovery_upper": "5"},
        {"upper": "8", "recovery_lower": "7", "recovery_upper": "6"},
        {"metric_code": 999999},
        {"stale_after_seconds": 0},
        {"lower": 3.1},
    ],
)
def test_invalid_rules_are_rejected(values):
    defaults = {
        "rule_id": uuid4(),
        "metric_code": 41206,
        "lower": "4",
        "severity": "CRITICAL",
        "sustain_seconds": 0,
        "recovery_seconds": 0,
        "stale_after_seconds": 120,
    }
    with pytest.raises(ValidationError):
        p.AlertRule(**{**defaults, **values})


def test_threshold_trigger_and_recovery_need_strictly_new_good_evidence():
    r = rule()
    state, changes = p.transition(r, {}, reading(), NOW)
    assert ("OPEN", "LOW") in changes
    _, duplicate = p.transition(r, state, reading(value="6"), NOW)
    assert not any(k in {"LOW", "HIGH"} for _, k in duplicate)
    unchanged, late = p.transition(r, state, reading(NOW - timedelta(seconds=1), "6"), NOW)
    assert unchanged["reading"]["value_text"] == "3"
    assert not any(k in {"LOW", "HIGH"} for _, k in late)
    _, recovered = p.transition(
        r, state, reading(NOW + timedelta(seconds=1), "6"), NOW + timedelta(seconds=1)
    )
    assert ("RECOVER", "LOW") in recovered


@pytest.mark.parametrize(
    "values",
    [
        {"quality": "SUSPECT"},
        {"quality": "BAD"},
        {"calibration_state": "UNVERIFIED"},
        {"value_text": "NaN"},
        {"collection_provenance": {"resolution_state": "PENDING_REVIEW"}},
        {"observed_at": (NOW + timedelta(hours=1)).isoformat()},
    ],
)
def test_bad_quality_cannot_trigger_threshold_or_recover(values):
    _, changes = p.transition(rule(), {}, reading(**values), NOW)
    assert changes == [("OPEN", "DATA_QUALITY")]


def test_new_bad_evidence_prevents_older_good_evidence_recovering_it():
    r = rule()
    state, _ = p.transition(r, {}, reading(NOW, "3"), NOW)
    at = NOW + timedelta(seconds=2)
    state, changes = p.transition(r, state, reading(at, "6", quality="BAD"), at)
    assert ("OPEN", "DATA_QUALITY") in changes
    _, changes = p.transition(r, state, reading(NOW + timedelta(seconds=1), "6"), at)
    assert not any(a == "RECOVER" for a, _ in changes)


def test_no_reading_waits_for_explicit_offline_timeout_and_does_not_mean_normal():
    r = rule()
    state, changes = p.transition(r, {}, {"observed_at": None, "value_text": None}, NOW)
    assert changes == []
    _, changes = p.transition(
        r, state, {"observed_at": None, "value_text": None}, NOW + timedelta(seconds=120)
    )
    assert changes == [("OPEN", "OFFLINE")]
    state, _ = p.transition(r, {}, reading(), NOW)
    _, changes = p.transition(r, state, reading(), NOW + timedelta(seconds=121))
    assert changes == [("OPEN", "OFFLINE")]


def test_sustain_and_recovery_use_sample_times_not_repeated_clock_ticks():
    defaults = rule().model_dump()
    r = p.AlertRule(**{**defaults, "sustain_seconds": 10, "recovery_seconds": 10, "recovery_lower": "5"})
    state, changes = p.transition(r, {}, reading(), NOW)
    assert ("OPEN", "LOW") not in changes
    state, changes = p.transition(r, state, reading(), NOW + timedelta(seconds=15))
    assert ("OPEN", "LOW") not in changes
    state, changes = p.transition(r, state, reading(NOW + timedelta(seconds=10)), NOW + timedelta(seconds=15))
    assert ("OPEN", "LOW") in changes
    state, changes = p.transition(
        r, state, reading(NOW + timedelta(seconds=20), "4.5"), NOW + timedelta(seconds=20)
    )
    assert ("RECOVER", "LOW") not in changes
    state, changes = p.transition(
        r, state, reading(NOW + timedelta(seconds=30), "6"), NOW + timedelta(seconds=30)
    )
    assert ("RECOVER", "LOW") not in changes
    _, changes = p.transition(
        r, state, reading(NOW + timedelta(seconds=40), "6"), NOW + timedelta(seconds=40)
    )
    assert ("RECOVER", "LOW") in changes


def test_sensor_identity_is_stable_before_first_device_reading_and_test_is_isolated():
    assert p._sensor_key(reading(source_type=None)) == p._sensor_key(reading())
    assert p._sensor_key(reading(), True) != p._sensor_key(reading())


def test_test_only_and_disabled_policy_never_enqueue_external_notifications():
    tx = SimpleNamespace(execute=lambda *args: pytest.fail("外部发件箱不应写入"))
    p._outbox(tx, {"test_only": True}, {"mode": "ALL_AUTHORIZED"}, NOW)
    p._outbox(tx, {"test_only": False}, {"mode": "DISABLED"}, NOW)


def test_worker_is_explicit_and_requires_real_reader():
    with pytest.raises(RuntimeError, match="读取未配置"):
        run_once(SimpleNamespace(iot_reader=None), {}, uuid4())


def test_rule_semantics_are_independent_of_settings_order_or_unrelated_metric():
    oxygen = rule().model_dump(mode="json")
    ph = {**rule().model_dump(mode="json"), "metric_code": 41202, "lower": "6"}
    assert p.changed_rule_ids([oxygen], [oxygen, ph]) == []
    assert p.changed_rule_ids([oxygen, ph], [ph, oxygen]) == []
    assert p.changed_rule_ids([oxygen, ph], [oxygen, {**ph, "lower": "5"}]) == [ph["rule_id"]]
    assert p.changed_rule_ids([oxygen, ph], [oxygen]) == [ph["rule_id"]]
    assert p.changed_rule_ids([oxygen], [{**oxygen, "enabled": False}]) == [oxygen["rule_id"]]


@pytest.mark.parametrize("value,quality", [("3", "GOOD"), ("6", "GOOD"), ("NaN", "BAD")])
def test_before_effective_history_only_preserves_original_evidence_for_offline(value, quality):
    r = p.AlertRule(**{**rule().model_dump(), "sustain_seconds": 10, "recovery_seconds": 10})
    sample = reading(value=value, quality=quality)
    cutoff = NOW + timedelta(seconds=1)
    state, changes = p.transition(r, {}, sample, NOW + timedelta(seconds=2), effective_since=cutoff)
    assert changes == []
    assert state["bad_since"] is None and state["good_since"] is None
    assert state["reading"]["observed_at"] == NOW.isoformat()
    assert state["reading"]["value_text"] == value and state["reading"]["quality"] == quality
    _, changes = p.transition(r, state, sample, NOW + timedelta(seconds=121), effective_since=cutoff)
    assert changes == [("OPEN", "OFFLINE")]
    first = NOW + timedelta(seconds=10)
    state, changes = p.transition(r, state, reading(first, "3"), first, effective_since=cutoff)
    assert ("OPEN", "LOW") not in changes and state["bad_since"] == first.isoformat()
    _, changes = p.transition(
        r,
        state,
        reading(first + timedelta(seconds=10), "3"),
        first + timedelta(seconds=10),
        effective_since=cutoff,
    )
    assert ("OPEN", "LOW") in changes


def test_fresh_latest_before_activation_is_immediate_for_zero_sustain_without_retiming_sample():
    sample = reading(NOW - timedelta(seconds=2), "3")
    state, changes = p.transition(rule(), {}, sample, NOW, effective_since=NOW, current_latest=True)
    assert ("OPEN", "LOW") in changes
    assert state["bad_since"] == NOW.isoformat()
    assert state["reading"]["observed_at"] == sample["observed_at"]
    assert state["last_observed_at"] == sample["observed_at"]


@pytest.mark.parametrize(
    "value,timer,action", [("3", "bad_since", ("OPEN", "LOW")), ("6", "good_since", ("RECOVER", "LOW"))]
)
def test_latest_before_activation_clamps_candidates_and_duplicate_polls_never_accumulate(
    value, timer, action
):
    r = p.AlertRule(**{**rule().model_dump(), "sustain_seconds": 10, "recovery_seconds": 10})
    sample = reading(NOW - timedelta(seconds=2), value)
    state, changes = p.transition(r, {}, sample, NOW, effective_since=NOW, current_latest=True)
    assert action not in changes and state[timer] == NOW.isoformat()
    state, changes = p.transition(
        r, state, sample, NOW + timedelta(seconds=20), effective_since=NOW, current_latest=True
    )
    assert action not in changes and state[timer] == NOW.isoformat()
    new_at = NOW + timedelta(seconds=20)
    _, changes = p.transition(
        r, state, reading(new_at, value), new_at, effective_since=NOW, current_latest=True
    )
    assert action in changes


def test_latest_before_activation_bad_quality_is_not_normal_and_old_data_is_offline():
    sample = reading(NOW - timedelta(seconds=2), "3", quality="BAD")
    _, changes = p.transition(rule(), {}, sample, NOW, effective_since=NOW, current_latest=True)
    assert changes == [("OPEN", "DATA_QUALITY")]
    sample = reading(NOW - timedelta(seconds=121), "3")
    state, changes = p.transition(rule(), {}, sample, NOW, effective_since=NOW, current_latest=True)
    assert changes == [("OPEN", "OFFLINE")]
    assert state["reading"]["observed_at"] == sample["observed_at"]
