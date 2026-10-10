from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_admin.real_case_engine import assess

NOW = datetime(2026, 10, 9, 12, tzinfo=UTC)


def job():
    channels = []
    readings = []
    for code, unit, value in [(41201, "℃", 20), (41206, "mg/L", 3.5), (41202, "—", 7.4)]:
        c = {
            "gateway_id": "g",
            "channel_id": str(code),
            "asset_id": "a",
            "point_id": str(code),
            "point_name": "实际测点",
            "metric_code": code,
            "unit": unit,
            "config_revision": 1,
            "binding_revision": 1,
        }
        channels.append(c)
        for seconds in (60, 30, 0):
            readings.append(
                {
                    **c,
                    "event_id": str(uuid4()),
                    "station_id": "s",
                    "observed_at": (NOW - timedelta(seconds=seconds)).isoformat(),
                    "stored_at": (NOW - timedelta(seconds=seconds)).isoformat(),
                    "source_type": "DEVICE",
                    "state": "STORED",
                    "value": value,
                    "quality": "SUSPECT",
                    "calibration_state": "UNVERIFIED",
                }
            )
    return {
        "profile": {
            "station_id": "s",
            "water_type": "FRESHWATER",
            "version": 1,
            "effective_at": (NOW - timedelta(minutes=3)).isoformat(),
            "channels": channels,
        },
        "checked_at": NOW.isoformat(),
        "binding_valid": True,
        "truncated": False,
        "readings": readings,
        "previous": None,
    }


def test_explicit_same_pond_can_join_distinct_points_without_rewriting_them():
    j = job()
    a = assess(j)
    assert a["status"] == "REVIEW" and a["case_kind"] == "ENVIRONMENT"
    assert "ich" in a["findings"][-1]["pathogen_ids"]
    assert {e["point_id"] for e in a["evidence"]} == {"41201", "41206", "41202"}
    assert "UNVERIFIED" in str(a) and "缺少现场症状" in a["gaps"][0]
    assert not any(k in a for k in ["probability", "diagnosis", "medication"])


@pytest.mark.parametrize(
    "change",
    [
        {"source_type": "TEST_GENERATOR"},
        {"state": "QUEUED"},
        {"station_id": "other"},
        {"binding_revision": 2},
        {"quality": "BAD"},
        {"value": float("nan")},
        {"value": True},
    ],
)
def test_non_real_or_invalid_samples_never_trigger(change):
    j = job()
    for r in j["readings"]:
        r.update(change)
    assert not assess(j)["findings"]


def test_replayed_samples_bad_gap_and_old_epoch_do_not_manufacture_duration():
    for transform in ("repeat", "bad", "old"):
        j = job()
        if transform == "repeat":
            j["readings"] = [r for r in j["readings"] if r["observed_at"] == NOW.isoformat()] * 3
        if transform == "bad":
            for r in j["readings"]:
                if r["observed_at"] == (NOW - timedelta(seconds=30)).isoformat():
                    r["quality"] = "BAD"
        if transform == "old":
            j["profile"]["effective_at"] = NOW.isoformat()
        assert not assess(j)["findings"]


def test_missing_binding_uses_data_review_and_no_probability():
    j = job()
    j["binding_valid"] = False
    a = assess(j)
    assert a["case_kind"] == "DATA_REVIEW" and not a["findings"]
    j["previous"] = a
    assert assess(j)["episode_key"] == a["episode_key"]


def test_stable_episode_and_separate_recurrence():
    j = job()
    first = assess(j)
    j["previous"] = first
    assert assess(j)["episode_key"] == first["episode_key"]
    for r in j["readings"]:
        if r["metric_code"] == 41206:
            r["value"] = 6
    normal = assess(j)
    assert normal["status"] == "OBSERVING"
    j["previous"] = normal
    j["checked_at"] = (NOW + timedelta(seconds=10)).isoformat()
    for r in j["readings"]:
        if r["metric_code"] == 41206:
            r["value"] = 3.5
    assert assess(j)["episode_key"] != first["episode_key"]


def test_low_oxygen_recurs_when_other_channel_is_bad():
    j = job()
    first = assess(j)
    j["previous"] = first
    for r in j["readings"]:
        if r["metric_code"] == 41206:
            r["value"] = 6
        if r["metric_code"] == 41202:
            r["quality"] = "BAD"
    recovered = assess(j)
    assert recovered["status"] == "INSUFFICIENT"
    j["previous"] = recovered
    j["checked_at"] = (NOW + timedelta(seconds=10)).isoformat()
    for r in j["readings"]:
        if r["metric_code"] == 41206:
            r["value"] = 3
    assert assess(j)["episode_key"] != first["episode_key"]


def test_duplicate_replay_order_and_partial_coverage():
    j = job()
    j["readings"] += deepcopy(j["readings"])
    assert assess(j)["status"] == "REVIEW"
    j["profile"]["channels"] = [c for c in j["profile"]["channels"] if c["metric_code"] == 41206]
    for r in j["readings"]:
        r["value"] = 6
    assert assess(j)["status"] == "INSUFFICIENT"


def test_manual_estimates_are_separate_from_device_evidence_and_not_dosing():
    j = job()
    j["profile"].update(
        age_days=60,
        estimated_fish_count=1000,
        average_weight_g=100,
        water_volume_m3=200,
        husbandry_observed_on="2026-10-08",
    )
    a = assess(j)
    assert a["husbandry_context"]["source_type"] == "MANUAL_ESTIMATE"
    assert a["husbandry_context"]["estimated_biomass_kg"] == 100
    assert a["husbandry_context"]["estimated_density_kg_m3"] == 0.5
    assert a["husbandry_context"]["estimated_age_days_now"] == 61
    assert all(e["source_type"] == "DEVICE" for e in a["evidence"])
    j["profile"]["water_type"] = "MARINE"
    assert "ich" not in assess(j)["findings"][-1]["pathogen_ids"]
