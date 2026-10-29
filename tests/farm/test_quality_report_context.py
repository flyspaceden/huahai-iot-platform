from copy import deepcopy
from datetime import UTC, datetime, timedelta

from huahai_iot_farm import quality_report_context as context


def base():
    return {
        "point_changes": [],
        "stage_versions": [],
        "baseline_versions": [],
        "protection_versions": [],
        "species_standard_versions": [],
    }


def test_date_only_context_stays_uncertain_and_original_snapshot_is_unchanged():
    raw = base()
    end = datetime(2026, 10, 10, tzinfo=UTC)
    raw["stage_versions"] = [
        {
            "operation": "CREATE",
            "precision": "DATE_ONLY",
            "standard_id": None,
            "change_id": "c",
            "version": 1,
            "record_id": "r",
            "record_revision_id": "v",
            "entry_id": "entry",
            "unit_id": "u",
            "effective_at": None,
            "actual_date": "2026-10-09",
            "business_timezone_snapshot": "Asia/Shanghai",
            "lower_bound": "2026-10-08T16:00:00+00:00",
            "upper_bound": "2026-10-09T16:00:00+00:00",
            "recorded_at": (end + timedelta(days=1)).isoformat(),
        }
    ]
    before = deepcopy(raw)
    result = context.summarize(raw, {}, {"time_to": end})
    assert result["summary"]["stages"]["date_only_changes"] == 1
    assert result["summary"]["stages"]["later_recorded_changes"] == 1
    assert result["summary"]["stages"]["unknown_standard_changes"] == 1
    assert result["basis"]["source_context"]["stage_versions"][0]["effective_at"] is None
    assert raw == before


def test_only_moved_probe_requires_baseline_reconfirmation(monkeypatch):
    raw = base()
    end = datetime(2026, 10, 10, tzinfo=UTC)
    raw["baseline_versions"] = [
        {
            "baseline_id": "baseline",
            "version": 1,
            "unit_id": "u",
            "point_id": None,
            "record_id": "r",
            "revision_id": "v",
            "status": "CONFIRMED",
            "confirmed_at": end - timedelta(days=2),
            "position_snapshot": {
                "schema_version": 1,
                "points": {
                    "p1": {"state": "RESOLVED", "position_epoch": "old1"},
                    "p2": {"state": "RESOLVED", "position_epoch": "old2"},
                },
            },
        }
    ]
    monkeypatch.setattr(
        context.point_profiles,
        "resolve_profile",
        lambda unit, point, *args: {
            "state": "RESOLVED",
            "position_epoch": "new1" if point == "p1" else "old2",
            "has_moved": point == "p1",
        },
    )
    result = context.summarize(
        raw, {("u", "p1"): {"attribution": {}}, ("u", "p2"): {"attribution": {}}}, {"time_to": end}
    )
    state = result["basis"]["baseline_states"][0]["status"]
    assert state["state"] == "PARTIAL"
    assert {row["point_id"]: row["state"] for row in state["points"]} == {
        "p1": "RECONFIRM_REQUIRED",
        "p2": "READY",
    }


def test_later_confirmation_is_only_a_reference_not_historical_alert_recalculation():
    raw = base()
    end = datetime(2026, 10, 10, tzinfo=UTC)
    raw["baseline_versions"] = [
        {
            "baseline_id": "baseline",
            "version": 1,
            "unit_id": "u",
            "point_id": None,
            "record_id": "r",
            "revision_id": "v",
            "status": "CONFIRMED",
            "confirmed_at": end + timedelta(days=1),
        }
    ]
    result = context.summarize(raw, {}, {"time_to": end})
    assert result["summary"]["baselines"]["reference_only"] == 1
    assert result["basis"]["baseline_states"][0]["status"]["state"] == "REFERENCE_ONLY"


def test_exclusive_end_position_uses_last_included_instant_but_late_flags_keep_end(monkeypatch):
    raw = base()
    end = datetime(2026, 10, 10, tzinfo=UTC)
    anchor = end - timedelta(microseconds=1)
    raw["baseline_versions"] = [
        {
            "baseline_id": "b",
            "version": 1,
            "unit_id": "u",
            "point_id": "p",
            "record_id": "r",
            "revision_id": "v",
            "status": "CONFIRMED",
            "confirmed_at": anchor,
            "position_snapshot": {
                "schema_version": 1,
                "points": {"p": {"state": "RESOLVED", "position_epoch": "old"}},
            },
        }
    ]
    seen = []
    monkeypatch.setattr(
        context.point_profiles,
        "resolve_profile",
        lambda unit, point, at, *args: (
            seen.append(at) or {"state": "RESOLVED", "position_epoch": "old", "has_moved": False}
        ),
    )
    result = context.summarize(raw, {("u", "p"): {"attribution": {"valid_until": end}}}, {"time_to": end})
    assert result["basis"]["baseline_states"][0]["status"]["state"] == "READY"
    assert seen == [anchor]
    assert result["summary"]["baselines"]["reference_only"] == 0


def test_recorded_sources_are_evidence_not_inferred_current_pond_stock():
    raw = base()
    raw["protection_versions"] = [
        {
            "unit_id": "u",
            "cycle_id": "cycle",
            "version": 1,
            "entries": [
                {
                    "entry_id": "entry",
                    "origin": "PRODUCTION",
                    "species_name": "甲鱼",
                    "source_record_id": "stock-record",
                    "arrival_at": "2026-10-01T00:00:00Z",
                    "standard_id": None,
                    "active": False,
                }
            ],
        }
    ]
    values = context.recorded_sources(raw)
    assert values[0]["species_name"] == "甲鱼" and values[0]["presence_state"] == "NOT_INFERRED"
    assert values[0]["source_record_id"] == "stock-record" and "active" not in values[0]
