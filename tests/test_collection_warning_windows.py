"""移动只隔开联调窗口，不生成恢复或提升原始质量；纯内存。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_admin.water_monitor import MonitorRule, evaluate

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)
GATEWAY, CHANNEL, STATION, UNIT, ASSET = [str(uuid4()) for _ in range(5)]
BINDING = {
    "gateway_id": GATEWAY,
    "channel_id": CHANNEL,
    "metric_code": 41206,
    "config_revision": 1,
    "binding_revision": 1,
    "unit": "mg/L",
}


def context(period, *, generation=1):
    return {
        "managed": True,
        "resolution_state": "RESOLVED",
        "is_current": True,
        "business_station_id": STATION,
        "unit_id": UNIT,
        "physical_asset_id": ASSET,
        "deployment_period_id": period,
        "deployment_version": generation,
        "installation_period_id": "same-installation",
        "installation_version": 1,
        "channel_instance_id": CHANNEL,
        "control_generation": generation,
        "attribution_revision": generation,
    }


def tick(state, seconds, provenance, value=4.0):
    rule = MonitorRule(metric_code=41206, channel_id=CHANNEL, minimum=5).model_dump()
    cfg = {
        "enabled": True,
        "configured_at": NOW.isoformat(),
        "station_id": STATION,
        "rules": [{**rule, "binding": BINDING}],
    }
    row = {
        **BINDING,
        "observed_at": (NOW + timedelta(seconds=seconds)).isoformat(),
        "value": value,
        "source_type": "DEVICE",
        "quality": "SUSPECT",
        "calibration_state": "UNVERIFIED",
        "collection_provenance": provenance,
    }
    return evaluate(cfg, state, {CHANNEL: row}, NOW + timedelta(seconds=seconds))


def test_new_pond_window_never_recovers_or_inherits_old_pond_breach():
    state = None
    old = context("old-A")
    for seconds in (0, 30, 60):
        state, _ = tick(state, seconds, old)
    old_range = next(event for event in state["events"] if event["kind"] == "range")
    state, metrics = tick(state, 90, context("new-B", generation=2), 6.0)
    assert metrics[0]["status"] == "normal"
    previous = next(event for event in state["events"] if event["id"] == old_range["id"])
    assert previous["status"] == "OPEN" and "resolved_at" not in previous
    assert previous["collection_provenance"]["deployment_period_id"] == "old-A"
    state, metrics = tick(state, 120, context("returned-A", generation=3))
    assert metrics[0]["status"] == "pending"
    track = state["channels"][f"{GATEWAY}:{CHANNEL}:collection:returned-A:same-installation:3"]
    assert track["count"] == 1 and len(track["history"]) == 1
    assert all(event["status"] == "OPEN" for event in state["events"] if event["kind"] == "range")


@pytest.mark.parametrize(
    "changes",
    [
        {"resolution_state": "UNPROVEN"},
        {"resolution_state": "CONFLICT"},
        {"is_current": False},
        {"business_station_id": str(uuid4())},
        {"control_generation": True},
        {"installation_period_id": None},
    ],
)
def test_old_period_wrong_station_or_unproven_mapping_cannot_fill_current_warning_window(changes):
    provenance = context("current-A") | changes
    state, metrics = tick(None, 0, provenance)
    assert metrics[0]["value"] is None and metrics[0]["status"] == "quality"
    assert not any(track["history"] for track in state["channels"].values())


def test_managed_window_does_not_reuse_old_single_metric_alias():
    state, metrics = tick(
        {"channels": {"dissolved_oxygen": {"count": 99, "history": []}}, "events": []}, 0, context("new-A")
    )
    assert metrics[0]["status"] == "pending"
    assert state["channels"]["dissolved_oxygen"]["count"] == 99
    assert state["channels"][f"{GATEWAY}:{CHANNEL}:collection:new-A:same-installation:1"]["count"] == 1


@pytest.mark.parametrize("readings", [{}, {CHANNEL: {**BINDING, "value": 4.0}}])
def test_saved_binding_provenance_cannot_replace_missing_current_observation(readings):
    rule = MonitorRule(metric_code=41206, channel_id=CHANNEL, minimum=5).model_dump()
    cfg = {
        "enabled": True,
        "configured_at": NOW.isoformat(),
        "station_id": STATION,
        "rules": [{**rule, "binding": {**BINDING, "collection_provenance": context("old-A")}}],
    }
    state, metrics = evaluate(cfg, None, readings, NOW + timedelta(minutes=5))
    assert metrics[0]["status"] == "quality" and metrics[0]["value"] is None
    assert not any(track["history"] for track in state["channels"].values())
    assert all("collection_provenance" not in event for event in state["events"])


def test_new_unmanaged_event_freezes_complete_source_for_later_registration_without_guessing_a_unit():
    state = None
    rule = MonitorRule(metric_code=41206, channel_id=CHANNEL, minimum=5).model_dump()
    cfg = {"enabled": True, "configured_at": NOW.isoformat(), "rules": [{**rule, "binding": BINDING}]}
    for seconds in (0, 30, 60):
        source = {
            **BINDING,
            "asset_id": "synthetic-probe",
            "config_epoch": 1,
            "observed_at": (NOW + timedelta(seconds=seconds)).isoformat(),
            "value": 4.0,
            "source_type": "DEVICE",
            "quality": "SUSPECT",
        }
        state, _ = evaluate(cfg, state, {CHANNEL: source}, NOW + timedelta(seconds=seconds))
    event = next(e for e in state["events"] if e["kind"] == "range")
    frozen = event["collection_source"]
    assert frozen["config_epoch"] == 1 and frozen["asset_id"] == "synthetic-probe"
    assert frozen["observed_at"] == (NOW + timedelta(seconds=60)).isoformat()
    assert "unit_id" not in frozen and "collection_provenance" not in event


def test_rule_accepts_real_v2_channel_identity_including_transfer_generated_id():
    assert MonitorRule(metric_code=41206, channel_id="ch-" + uuid4().hex).channel_id.startswith("ch-")


@pytest.mark.parametrize("value", ["*", "bad/id", "x\n", "x" * 65, ""])
def test_rule_does_not_accept_wildcards_paths_or_unbounded_channel_identity(value):
    with pytest.raises(ValueError):
        MonitorRule(metric_code=41206, channel_id=value)
