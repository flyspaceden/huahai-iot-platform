from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from huahai_iot.aquaculture_real_engine import ApprovedLiveRule, PersistedDeviceObservation, evaluate_live

T = datetime(2026, 9, 7, tzinfo=UTC)
S = "10000000-0000-0000-0000-000000000001"
G = "10000000-0000-0000-0000-000000000002"
P = "10000000-0000-0000-0000-000000000003"
RULE = ApprovedLiveRule(
    "isolated-test-rule",
    1,
    "isolated-test-review",
    "bind-v1",
    S,
    G,
    P,
    41202,
    "—",
    T,
    minimum=6.5,
    maximum=8,
    critical_minimum=6,
    critical_maximum=8.4,
    ideal_minimum=7,
    ideal_maximum=7.5,
)


def facts(values):
    result = []
    for i, value in enumerate(values):
        at = T + timedelta(seconds=i * 300)
        result.append(
            PersistedDeviceObservation(
                str(i),
                f"20000000-0000-0000-0000-{i:012d}",
                S,
                G,
                P,
                41202,
                "—",
                value,
                at,
                at + timedelta(seconds=1),
                at + timedelta(seconds=2),
                "GOOD",
                "DEVICE",
                "DEVICE_RTC",
                "STORED",
                "isolated-test-receipt",
                "credential-v1",
                "bind-v1",
                "cal-v1",
                "isolated-test-approved-producer",
                T - timedelta(days=1),
                T + timedelta(days=1),
            )
        )
    return result


def evaluate(values, **kwargs):
    readings = facts(values)
    return evaluate_live(readings, kwargs.get("rule", RULE), kwargs.get("now", readings[-1].stored_at))


def test_boundary_attention_persistence_and_critical_first_point():
    assert evaluate([7.2])["status"] == "normal"
    assert evaluate([8])["status"] == "attention"
    assert evaluate([8.1])["status"] == "candidate"
    assert evaluate([8.1, 8.2])["status"] == "active"
    assert evaluate([8.4])["status"] == "critical"
    assert evaluate([6])["status"] == "critical"


def test_recovery_relapse_and_reentry_have_correct_identity():
    assert evaluate([8.4, 7.5])["status"] == "recovering"
    assert evaluate([8.4, 7.5, 8.1])["status"] == "critical"
    recovered = evaluate([8.4, 7.5, 7.5, 7.5])
    assert recovered["status"] == "recovered"
    again = evaluate([8.4, 7.5, 7.5, 7.5, 8.1, 8.2])
    assert again["status"] == "active" and again["event_id"] != recovered["event_id"]
    assert again["recovered_at"] is None


def test_stale_and_bad_quality_never_clear_active_risk():
    result = evaluate([8.4], now=T + timedelta(minutes=30))
    assert result["status"] == "stale" and result["risk_status"] == "critical"
    assert result["live_decision_allowed"] is False
    readings = facts([8.4, 7.5])
    readings[1] = replace(readings[1], value=None, quality="BAD")
    result = evaluate_live(readings, RULE, readings[-1].stored_at)
    assert result["status"] == "quality" and result["risk_status"] == "critical"
    assert result["live_decision_allowed"] is False


def test_duplicates_same_time_and_conflicts_are_deterministic():
    rows = facts([8.1, 8.2])
    result = evaluate_live(
        [*rows, replace(rows[1], observation_id="another")], replace(RULE, min_samples=3), rows[-1].stored_at
    )
    assert result["status"] == "candidate"
    a = facts([7.2])[0]
    b = replace(a, value=8.2)
    one = evaluate_live([a, b], RULE, a.stored_at)
    two = evaluate_live([b, a], RULE, a.stored_at)
    assert one == two and one["status"] == "quality"


def test_out_of_order_and_timezone_representations_are_equal():
    rows = facts([8.1, 8.2, 7.5, 7.5, 7.5])
    assert evaluate_live(rows, RULE, rows[-1].stored_at) == evaluate_live(
        list(reversed(rows)), RULE, rows[-1].stored_at
    )
    zone = timezone(timedelta(hours=8))
    shifted = [
        replace(
            r,
            observed_at=r.observed_at.astimezone(zone),
            received_at=r.received_at.astimezone(zone),
            stored_at=r.stored_at.astimezone(zone),
        )
        for r in rows
    ]
    assert evaluate_live(rows, RULE, rows[-1].stored_at) == evaluate_live(shifted, RULE, rows[-1].stored_at)


def test_direction_gap_and_effective_time_reset_windows():
    assert evaluate([6.4, 8.1])["status"] == "candidate"
    rows = facts([8.1, 8.2])
    rows[1] = replace(
        rows[1],
        observed_at=T + timedelta(minutes=20),
        received_at=T + timedelta(minutes=20, seconds=1),
        stored_at=T + timedelta(minutes=20, seconds=2),
    )
    assert evaluate_live(rows, RULE, rows[-1].stored_at)["status"] == "candidate"
    assert (
        evaluate_live(
            facts([8.4]), replace(RULE, effective_at=T + timedelta(minutes=5)), T + timedelta(minutes=6)
        )["status"]
        == "stale"
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"source_type": "TEST_GENERATOR"},
        {"source_type": "AI_DERIVED"},
        {"storage_status": "QUEUED"},
        {"storage_status": "PROCESSED"},
        {"storage_receipt": ""},
        {"credential_version": ""},
        {"binding_revision": "other"},
        {"sensor_id": G},
        {"unit": "mg/L"},
        {"ingress_contract_version": ""},
        {"calibration_version": ""},
        {"time_source": "BACKFILL"},
        {"time_source": "SERVER_RECEIVE"},
        {"observed_at": T.replace(tzinfo=None)},
        {"calibration_valid_until": T},
        {"value": float("nan")},
        {"value": True},
    ],
)
def test_ineligible_or_misbound_facts_are_rejected(patch):
    row = replace(facts([7.2])[0], **patch)
    with pytest.raises(ValueError):
        evaluate_live([row], RULE, T + timedelta(seconds=3))


def test_received_backlog_and_future_storage_cannot_be_healthy():
    row = facts([7.2])[0]
    delayed = replace(
        row, received_at=T + timedelta(minutes=15), stored_at=T + timedelta(minutes=15, seconds=1)
    )
    assert evaluate_live([delayed], RULE, delayed.stored_at)["status"] == "quality"
    assert evaluate_live([row], RULE, T)["status"] == "stale"


@pytest.mark.parametrize(
    "patch",
    [
        {"approval_reference": ""},
        {"min_samples": True},
        {"duration_seconds": -1},
        {"hysteresis": -1},
        {"minimum": 9},
        {"critical_maximum": 7},
        {"ideal_minimum": 99},
        {"max_gap_seconds": 0},
    ],
)
def test_invalid_rules_fail_closed(patch):
    with pytest.raises(ValueError):
        evaluate([7.2], rule=replace(RULE, **patch))


def test_active_direction_reversal_keeps_incident_until_full_recovery():
    for sequence in ([8.4, 6.4], [6, 8.1]):
        initial = evaluate(sequence[:1])
        changed = evaluate(sequence)
        assert changed["status"] == "critical"
        assert changed["event_id"] == initial["event_id"]
        recovering = evaluate([*sequence, 7.3])
        assert recovering["status"] == "recovering"
        assert recovering["recovered_at"] is None
        completed = evaluate([*sequence, 7.3, 7.3, 7.3])
        assert completed["status"] == "recovered"
        assert any(event["type"] == "direction_changed" for event in completed["transitions"])


def test_freshness_gap_also_breaks_continuity_when_max_gap_is_longer():
    rows = facts([8.1, 8.2])
    rows[1] = replace(
        rows[1],
        observed_at=T + timedelta(seconds=600),
        received_at=T + timedelta(seconds=601),
        stored_at=T + timedelta(seconds=602),
    )
    result = evaluate_live(rows, replace(RULE, max_gap_seconds=900), rows[-1].stored_at)
    assert result["status"] == "candidate"
