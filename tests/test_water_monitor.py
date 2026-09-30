from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.water_monitor import MonitorConfig, MonitorRule, PostgresMonitorStore, evaluate

NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)
CHANNEL = str(uuid4())
BINDING = {
    "channel_id": CHANNEL,
    "gateway_id": str(uuid4()),
    "metric_code": 41206,
    "config_revision": 13,
    "binding_revision": 1,
    "unit": "mg/L",
}


def config():
    rule = MonitorRule(metric_code=41206, channel_id=CHANNEL, minimum=5.0).model_dump()
    rule["binding"] = BINDING
    return {"enabled": True, "configured_at": NOW.isoformat(), "rules": [rule]}


def row(seconds, value=4.0, **kwargs):
    return {
        **BINDING,
        "observed_at": (NOW + timedelta(seconds=seconds)).isoformat(),
        "value": value,
        "source_type": "DEVICE",
        "quality": "SUSPECT",
        "calibration_state": "UNVERIFIED",
        **kwargs,
    }


def tick(state, seconds, value=4.0, **kwargs):
    reading = row(seconds, value, **kwargs)
    return evaluate(config(), state, {CHANNEL: reading}, NOW + timedelta(seconds=seconds))


def test_distinct_samples_duration_and_refresh_replay():
    state, metrics = tick({}, 0)
    assert metrics[0]["status"] == "pending"
    state, _ = tick(state, 0)
    assert state["channels"]["do"]["count"] == 1
    state, _ = tick(state, 30)
    assert not state["events"]
    state, metrics = tick(state, 60)
    assert metrics[0]["status"] == "breach" and len(state["events"]) == 1
    event_id = state["events"][0]["id"]
    repeated, _ = tick(state, 60)
    assert repeated == state and repeated["events"][0]["id"] == event_id


def test_stale_does_not_resolve_range_and_recovery_requires_duration():
    state = None
    for seconds in (0, 30, 60):
        state, _ = tick(state, seconds)
    state, metrics = evaluate(config(), state, {CHANNEL: row(60)}, NOW + timedelta(seconds=190))
    assert metrics[0]["status"] == "stale"
    assert [e for e in state["events"] if e["kind"] == "range"][0]["status"] == "OPEN"
    state, metrics = tick(state, 200, 6.0)
    assert metrics[0]["status"] == "recovering"
    state, _ = tick(state, 230, 6.0)
    state, metrics = tick(state, 260, 6.0)
    assert metrics[0]["status"] == "normal"
    assert all(e["status"] == "RESOLVED" for e in state["events"])


@pytest.mark.parametrize(
    "change",
    [
        {"source_type": "TEST_GENERATOR"},
        {"quality": "BAD"},
        {"value": float("nan")},
        {"config_revision": 10},
        {"gateway_id": str(uuid4())},
        {"binding_revision": 2},
    ],
)
def test_provenance_quality_binding_fail_closed(change):
    reading = row(130)
    reading.update(change)
    state, metrics = evaluate(config(), {}, {CHANNEL: reading}, NOW + timedelta(seconds=130))
    assert metrics[0]["status"] == "quality"
    assert metrics[0]["value"] is None
    assert not state["channels"]["do"]["history"]


def test_future_and_out_of_order_do_not_count_as_new_samples():
    state, _ = tick({}, 30)
    state, _ = tick(state, 0)
    assert state["channels"]["do"]["count"] == 1
    state, metrics = evaluate(config(), state, {CHANNEL: row(300)}, NOW + timedelta(seconds=130))
    assert metrics[0]["status"] == "quality"


def test_gap_restarts_confirmation_and_initial_sample_wait_has_no_fault():
    state, metrics = evaluate(config(), {}, {CHANNEL: row(-30)}, NOW)
    assert metrics[0]["status"] == "waiting" and not state["events"]
    state, _ = tick(state, 0)
    state, metrics = tick(state, 100)
    assert metrics[0]["status"] == "pending" and state["channels"]["do"]["count"] == 1
    assert state["channels"]["do"]["history"][-1]["gap_before"]


def test_unconfigured_metric_not_reported_normal_and_strict_inputs():
    cfg = config()
    cfg["rules"][0]["minimum"] = None
    state, metrics = evaluate(cfg, {}, {CHANNEL: row(0)}, NOW)
    assert metrics[0]["status"] == "unconfigured" and not state["events"]
    with pytest.raises(ValidationError):
        MonitorConfig(rules=[MonitorRule(metric_code=41206, channel_id=CHANNEL)], source_type="GOOD")
    with pytest.raises(ValidationError):
        MonitorRule(metric_code=41303, channel_id=CHANNEL)
    with pytest.raises(ValidationError):
        MonitorRule(metric_code=41206, channel_id=CHANNEL, minimum=5.0, maximum=4.0)


def test_serializable_monitor_conflicts_retry_boundedly_without_retrying_permission_failures():
    from types import SimpleNamespace

    class Repo:
        calls = 0
        reason = "SERIALIZATION_CONFLICT"
        always = False

        def _protected_rpc(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1 or self.always:
                raise MetadataRepositoryError(409, self.reason, "Conflict")
            return False

    station = SimpleNamespace(station_id="station", organization_id="org")
    repo = Repo()
    assert PostgresMonitorStore(repo).state(station, 1, 0, {}) is False
    assert repo.calls == 2
    repo.calls, repo.always = 0, True
    with pytest.raises(MetadataRepositoryError):
        PostgresMonitorStore(repo).state(station, 1, 0, {})
    assert repo.calls == 3
    repo.calls, repo.reason = 0, "SCOPE_FORBIDDEN"
    with pytest.raises(MetadataRepositoryError):
        PostgresMonitorStore(repo).state(station, 1, 0, {})
    assert repo.calls == 1
