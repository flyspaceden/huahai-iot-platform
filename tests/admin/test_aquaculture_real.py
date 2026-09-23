from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from huahai_iot_admin.aquaculture_real import LiveConfigBody, LiveRule, prepare_snapshot


def test_rules_reject_wrong_units_nonfinite_and_inconsistent_ranges():
    for extra in [
        {"unit": "ml/L"},
        {"minimum": float("nan")},
        {"minimum": True},
        {"min_samples": 1},
        {"min_samples": 2.5},
        {"minimum": 9, "maximum": 8},
        {"critical_minimum": 7},
        {"critical_maximum": 7},
        {"ideal_minimum": 9},
        {"ideal_maximum": 5},
        {"hysteresis": 2},
        {"duration_seconds": 1.5},
        {"min_samples": 101},
        {"freshness_seconds": 0},
        {"standard_url": "javascript:bad"},
    ]:
        with pytest.raises(ValidationError):
            LiveRule(metric_code=41202, **{"minimum": 6.5, "maximum": 8, **extra})
    assert LiveRule(metric_code=41202, minimum=6.5, maximum=8).metric_code == 41202
    with pytest.raises(ValidationError):
        LiveConfigBody(
            unit_name="池",
            species_name="黄鳝",
            rules=[LiveRule(metric_code=41202, minimum=6.5), LiveRule(metric_code=41202, minimum=6)],
        )


def test_readiness_never_activates_and_reports_independent_missing_fields():
    config = LiveConfigBody(
        unit_name="A池", species_name="黄鳝", rules=[LiveRule(metric_code=41202, minimum=6.5)]
    ).model_dump()
    snapshot = {"configs": [config], "candidates": {"sensors": [], "batches": [], "metrics": []}}
    value = prepare_snapshot(snapshot)
    blockers = {x["code"] for x in value["configs"][0]["readiness"]["blockers"]}
    assert {
        "DEVICE_INGRESS_NOT_VERIFIED",
        "RULE_REVIEW_REQUIRED",
        "SPECIES_NOT_CONFIRMED",
        "BATCH_REQUIRED",
        "SENSOR_REQUIRED",
        "STANDARD_EVIDENCE_REQUIRED",
        "GROWTH_STAGE_REQUIRED",
        "RESPONSIBLE_REQUIRED",
    } <= blockers
    assert value["configs"][0]["readiness"]["ready"] is False
    assert value["ingress"]["verified"] is False


def test_test_source_and_expired_calibration_are_not_eligible():
    now = datetime.now(UTC)
    sensor = {
        "id": "s",
        "source_type": "TEST_GENERATOR",
        "status": "ACTIVE",
        "gateway_status": "ACTIVE",
        "calibration_status": "VERIFIED",
        "calibration_due_at": (now - timedelta(seconds=1)).isoformat(),
    }
    snapshot = {"configs": [], "candidates": {"sensors": [sensor], "batches": [], "metrics": []}}
    result = prepare_snapshot(snapshot, now)["candidates"]["sensors"][0]
    assert not result["eligible"]
    assert {x["code"] for x in result["blockers"]} == {
        "TEST_SENSOR_REGISTRATION",
        "CALIBRATION_EXPIRED",
        "FIELD_OBSERVATION_UNVERIFIED",
    }
    # A second preparation must not degrade qualification by consuming input fields.
    assert prepare_snapshot(deepcopy(snapshot), now) == prepare_snapshot(snapshot, now)
    assert "eligible" not in snapshot["candidates"]["sensors"][0]
    manual = deepcopy(snapshot)
    manual["candidates"]["sensors"][0]["source_type"] = "MANUAL"
    manual["candidates"]["sensors"][0]["calibration_due_at"] = (now + timedelta(days=1)).isoformat()
    item = prepare_snapshot(manual, now)["candidates"]["sensors"][0]
    assert item["metadata_eligible"] and not item["eligible"]
    assert {x["code"] for x in item["blockers"]} == {"FIELD_OBSERVATION_UNVERIFIED"}
