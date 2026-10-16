from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot_admin.pond_standards import evaluate_reading, remote_changes

NOW = datetime(2026, 10, 16, 12, tzinfo=UTC)


def reading(code=41202, value=9, **changes):
    return {
        "metric_code": code,
        "value": value,
        "unit": "—" if code == 41202 else "mg/L",
        "observed_at": NOW.isoformat(),
        "quality": "GOOD",
        "source_type": "DEVICE",
        "calibration_state": "VERIFIED",
        "invalidated": False,
        **changes,
    }


@pytest.mark.parametrize(
    "value,status",
    [
        (6.49, "WARNING"),
        (6.5, "NO_INSTANT_LIMIT_WARNING"),
        (8.5, "NO_INSTANT_LIMIT_WARNING"),
        (8.51, "WARNING"),
    ],
)
def test_freshwater_ph_national_boundaries_are_inclusive(value, status):
    assert evaluate_reading(reading(value=value), "FRESH", NOW)["status"] == status


@pytest.mark.parametrize("water_type", ["BRACKISH", "UNCONFIRMED"])
def test_brackish_and_unknown_do_not_implicitly_use_freshwater_ph(water_type):
    assert evaluate_reading(reading(), water_type, NOW)["status"] == "INSUFFICIENT"


@pytest.mark.parametrize(
    "value,status",
    [(2.99, "WARNING"), (3, "ATTENTION"), (5, "ATTENTION"), (5.01, "NO_INSTANT_LIMIT_WARNING")],
)
def test_do_instant_minimum_does_not_claim_full_day_conformity(value, status):
    result = evaluate_reading(reading(41206, value), "BRACKISH", NOW)
    assert result["status"] == status
    if value >= 5.01:
        assert "尚未判定24小时" in result["message"]


@pytest.mark.parametrize(
    "change",
    [
        {"quality": "SUSPECT"},
        {"calibration_state": "UNVERIFIED"},
        {"source_type": "SIMULATION"},
        {"unit": "%"},
        {"value": float("nan")},
        {"value": -1},
        {"invalidated": True},
        {"observed_at": (NOW - timedelta(minutes=6)).isoformat()},
        {"observed_at": (NOW + timedelta(seconds=1)).isoformat()},
    ],
)
def test_uncalibrated_stale_wrong_unit_or_invalid_do_cannot_generate_standard_alert(change):
    assert evaluate_reading(reading(41206, 2) | change, "FRESH", NOW)["status"] == "INSUFFICIENT"


def test_tan_chlorophyll_and_remote_reflectance_are_not_compared_to_nh3_or_ntu_limits():
    for code in [41207, 41209, "NDCI", "RED_REFLECTANCE_PROXY"]:
        assert evaluate_reading(reading(code, 0.5), "FRESH", NOW)["status"] == "INSUFFICIENT"


def test_remote_change_notes_require_comparable_periods_and_are_not_national_alerts(pond_entry):
    first = pond_entry()["data"]["ponds"][0]["observation"]
    newer = pond_entry(day="2026-10-15")["data"]["ponds"][0]["observation"]
    newer["water_quality"]["chlorophyll"]["value"] = 0.4
    notes = remote_changes([newer, first])
    assert any("较上期升高" in n and "不是国标超标结论" in n for n in notes)
    newer["status"] = "NOT_EFFECTIVELY_OBSERVED"
    assert all("较上期升高" not in n for n in remote_changes([newer, first]))


@pytest.mark.parametrize(
    "key",
    [
        "station_id",
        "gateway_id",
        "node_id",
        "channel_id",
        "asset_id",
        "point_id",
        "metric_code",
        "unit",
        "config_revision",
        "binding_revision",
    ],
)
def test_background_original_proof_cannot_be_replaced_by_display_defaults(key):
    from huahai_iot.pond_standards import PROOF_KEYS, checked_reading

    expected = {k: "same" for k in PROOF_KEYS} | {"metric_code": 41206, "unit": "mg/L"}
    raw = expected | {
        "observed_at_ms": NOW.timestamp() * 1000,
        "value": 2,
        "quality": "GOOD",
        "source_type": "DEVICE",
        "calibration_state": "VERIFIED",
    }
    assert checked_reading(raw, expected, "FRESH", NOW)["status"] == "WARNING"
    raw[key] = "wrong"
    result = checked_reading(raw, expected, "FRESH", NOW)
    assert result["status"] == "INSUFFICIENT"
    assert result["evidence"]["original"][key] == "wrong"


def test_background_view_invalidates_current_normal_on_new_binding_or_stale_check():
    from copy import deepcopy
    from types import SimpleNamespace
    from huahai_iot.pond_standards import PROOF_KEYS, checked_reading
    from huahai_iot_admin.pond_standards import measured_snapshot

    expected = {k: "same" for k in PROOF_KEYS} | {"metric_code": 41206, "unit": "mg/L"}
    raw = expected | {
        "observed_at_ms": NOW.timestamp() * 1000,
        "value": 7,
        "quality": "GOOD",
        "source_type": "DEVICE",
        "calibration_state": "VERIFIED",
    }
    profile = {"water_type": "BRACKISH", "point_id": "same", "updated_at": NOW.isoformat()}
    record = {
        "latest": {
            "profile": profile,
            "checked_at": NOW.isoformat(),
            "readings": [checked_reading(raw, expected, "BRACKISH", NOW)],
        },
        "events": [],
    }
    reader = SimpleNamespace(catalog=lambda station: [expected])
    assert (
        measured_snapshot(reader, None, profile, NOW, deepcopy(record))["readings"][0]["status"]
        == "NO_INSTANT_LIMIT_WARNING"
    )
    reader.catalog = lambda station: [expected | {"config_revision": "new"}]
    assert (
        measured_snapshot(reader, None, profile, NOW, deepcopy(record))["readings"][0]["status"]
        == "INSUFFICIENT"
    )
    old = measured_snapshot(reader, None, profile, NOW + timedelta(minutes=7), deepcopy(record))
    assert old["readings"] == [] and not old["background"]["fresh"]
