from huahai_iot.api import _public_dashboard_event


def test_public_dashboard_event_drops_internal_enqueue_and_unknown_events() -> None:
    assert _public_dashboard_event({"event": "telemetry.enqueued", "raw": "secret"}) is None
    assert _public_dashboard_event({"event": "feeding.command", "duration": 30}) is None


def test_public_stream_gap_keeps_only_recovery_summary() -> None:
    assert _public_dashboard_event(
        {
            "event": "stream.gap",
            "dropped_events": 4,
            "recovery": "fetch REST snapshot before applying more deltas",
            "internal_queue_size": 100,
        }
    ) == {
        "event": "stream.gap",
        "dropped_events": 4,
        "recovery": "fetch REST snapshot before applying more deltas",
    }


def test_public_dashboard_event_strips_unapproved_fields() -> None:
    event = _public_dashboard_event(
        {
            "event": "telemetry.persisted",
            "node_id": "aquaculture_station_01",
            "code": 41206,
            "value": 6.8,
            "source_type": "TEST_GENERATOR",
            "raw_json": {"should": "not escape"},
            "admin_subject": "private",
        }
    )
    assert event == {
        "event": "telemetry.persisted",
        "node_id": "aquaculture_station_01",
        "code": 41206,
        "value": 6.8,
        "source_type": "TEST_GENERATOR",
    }


def test_public_advice_event_has_summary_only() -> None:
    event = _public_dashboard_event(
        {
            "event": "advice.approved",
            "advice_id": "advice-1",
            "station_id": "aquaculture_station_01",
            "status": "APPROVED",
            "severity": "INFO",
            "evidence": ["internal"],
            "review_comment": "private",
        }
    )
    assert event == {
        "event": "advice.approved",
        "advice_id": "advice-1",
        "station_id": "aquaculture_station_01",
        "status": "APPROVED",
        "severity": "INFO",
    }
