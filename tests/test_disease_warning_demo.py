from datetime import UTC, datetime, timedelta

from disease_warning_demo.domain import (
    Reading,
    evaluate_aquaculture_rules,
    evaluate_aquaculture_signals,
    evaluate_plant_rules,
    evaluate_plant_signals,
)
from disease_warning_demo.server import DemoRun
from disease_warning_demo.simulation import sample


def _water_history(values):
    start = datetime(2026, 9, 27, tzinfo=UTC)
    return [Reading(start + timedelta(hours=i), {"do": value, "ph": 7.3}) for i, value in enumerate(values)]


def test_national_standard_boundaries_and_full_window():
    passing = evaluate_aquaculture_rules(_water_history([5.4] * 16 + [3.0] * 8))
    assert [rule["status"] for rule in passing] == ["pass", "pass"]
    assert passing[1]["evidence"]["above_5_hours"] == 16
    assert evaluate_aquaculture_rules(_water_history([5.0] * 24))[1]["status"] == "breach"
    assert evaluate_aquaculture_rules(_water_history([5.5] * 23 + [2.9]))[1]["status"] == "breach"
    assert evaluate_aquaculture_rules(_water_history([5.5] * 23))[1]["status"] == "insufficient"
    assert evaluate_aquaculture_rules([Reading(datetime.now(UTC), {"ph": 8.5})])[0]["status"] == "pass"
    assert evaluate_aquaculture_rules([Reading(datetime.now(UTC), {"ph": 8.51})])[0]["status"] == "breach"


def test_invalid_reading_does_not_clear_an_open_standard_event():
    run = DemoRun("water_gap")
    run.advance(2)
    assert next(rule for rule in run.rules if rule["id"] == "gb_do_24h")["status"] == "insufficient"
    assert any(event["kind"] == "QUALITY" and event["status"] == "OPEN" for event in run.events)
    run.advance(1)
    assert any(event["kind"] == "QUALITY" and event["status"] == "RESOLVED" for event in run.events)
    assert next(rule for rule in run.rules if rule["id"] == "gb_do_24h")["status"] == "insufficient"


def test_plant_standard_scope_is_irrigation_water_only():
    current = Reading(
        datetime.now(UTC),
        {
            "irrigation_ph": 5.5,
            "irrigation_temp": 35,
            "air_temp": 28,
            "leaf_wet_hours": 8,
            "whiteflies": 1,
        },
    )
    rules = evaluate_plant_rules(current)
    assert all(rule["status"] == "pass" and rule["source_type"] == "NATIONAL_STANDARD" for rule in rules)
    assert all("灌溉用水" in rule["label"] for rule in rules)
    assert (
        evaluate_plant_rules(Reading(current.at, {"irrigation_ph": 8.6, "irrigation_temp": 35.1}))[0][
            "status"
        ]
        == "breach"
    )
    assert evaluate_plant_signals(current, "unknown")[0]["level"] == "high"


def test_model_signal_keeps_pathogen_evidence_separate_from_environment():
    current = Reading(datetime.now(UTC), {"water_temp": 21, "do": 6.3})
    unknown = evaluate_aquaculture_signals(current, "unknown")[0]
    detected = evaluate_aquaculture_signals(current, "detected")[0]
    assert unknown["level"] == "watch"
    assert detected["level"] == "high"
    assert unknown["probability"] is None
    assert "不是感染诊断" in unknown["reason"]


def test_replay_is_reproducible_and_event_has_ack_task_and_recovery():
    one = [sample("water_decline", 7, tick)[0].values for tick in range(-23, 7)]
    two = [sample("water_decline", 7, tick)[0].values for tick in range(-23, 7)]
    assert one == two
    run = DemoRun("water_decline", 7)
    run.advance(3)
    event = next(event for event in run.events if event["key"] == "gb_do_24h")
    assert event["status"] == "OPEN"
    assert event["severity"] == "严重预警"
    assert run.tasks
    run.acknowledge(event["id"], "现场复核")
    run.complete_task(f"task-{event['id']}", "已记录复测")
    run.advance(26)
    assert event["status"] == "RESOLVED"
    assert event["ack"]["note"] == "现场复核"
    assert any(item["type"] == "task_completed" for item in run.audit)


def test_positive_plant_detection_is_not_erased_by_later_vector_decline():
    run = DemoRun("plant_pathogen")
    run.advance(3)
    event = next(item for item in run.events if item["key"] == "tylcv")
    assert event["status"] == "OPEN"
    run.advance(5)
    assert run.evidence == "detected"
    assert event["status"] == "OPEN"
    assert all(item["probability"] is None for item in run.signals)


def test_parasite_microscopy_is_separate_from_viral_evidence():
    run = DemoRun("water_parasite")
    run.advance(2)
    assert run.evidence == "unknown"
    assert run.parasite_evidence == "detected"
    assert next(item for item in run.signals if item["id"] == "parasite")["level"] == "high"
    assert next(item for item in run.signals if item["id"] == "khv")["level"] == "watch"
    assert any(item["key"] == "parasite" for item in run.events)
