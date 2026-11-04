"""仅显式一次性库验证真实事件存储；通知入口用spy，不发送任何消息。"""

# ruff: noqa: F811 -- pytest显式导入的受控fixture。

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from test_collection_postgres import collection_scene, strict_configuration_scene  # noqa: F401
from test_collection_reads_postgres import reads_scene  # noqa: F401
from test_pond_maps_postgres import iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import pond_alerts, rule_engine


def scene_values(scene):
    unit = scene.run(
        lambda tx: next(row for row in center._units(tx) if str(row["unit_id"]) == scene.s.ids["ua"])
    )
    definition = rule_engine.validate_definition(
        {
            "title": "本地规则历史验收",
            "condition": {
                "op": "compare",
                "source": "WATER",
                "metric_code": 41206,
                "statistic": "LATEST",
                "comparison": "LT",
                "value": "4",
            },
            "severity": "CRITICAL",
            "sustain_seconds": 0,
            "recovery_seconds": 0,
            "stale_after_seconds": 300,
            "unit_ids": [str(unit["unit_id"])],
        }
    )
    rule = {"rule_id": uuid4(), "active_version": 1}

    def result(value, at):
        rows = [
            {
                "event_id": str(uuid4()),
                "unit_id": str(unit["unit_id"]),
                "metric_code": 41206,
                "value_text": str(value),
                "source_type": "DEVICE",
                "quality": "GOOD",
                "calibration_state": "VERIFIED",
                "current_source": True,
                "observed_at": at.isoformat(),
                "received_at": at.isoformat(),
                "point_id": "point",
                "gateway_id": "box",
                "channel_id": "oxygen",
            }
        ]
        return center._result(definition, rows, now=at, unit_id=unit["unit_id"])

    return unit, definition, rule, result


def test_recovered_buffered_event_is_durable_idempotent_and_never_enters_notification_path(
    reads_scene, monkeypatch
):
    scene = reads_scene
    unit, definition, rule, result = scene_values(scene)
    now = datetime.now(UTC)
    opened, closed = now - timedelta(minutes=2), now - timedelta(minutes=1)
    context = {"episode_key": str(uuid4()), "start": opened, "end": closed}
    calls = []
    monkeypatch.setattr(pond_alerts, "_outbox", lambda *args: calls.append(args))

    def emit(tx):
        worker._event(
            tx, rule, unit, result(2, opened), "OPEN", now, definition, {}, history={**context, "at": opened}
        )
        worker._event(
            tx,
            rule,
            unit,
            result(8, closed),
            "RECOVER",
            now,
            definition,
            {},
            history={**context, "at": closed},
        )

    scene.run(emit)
    scene.run(emit)
    rows = scene.sql(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND rule_id=%s",
        (scene.s.ids["org"], rule["rule_id"]),
    )
    assert len(rows) == 1 and rows[0]["status"] == "RECOVERED" and not calls
    assert rows[0]["triggered_at"] == opened and rows[0]["recovered_at"] == closed
    assert (
        rows[0]["evidence"]["history_only"] is True
        and rows[0]["evidence"]["discovered_at"] == now.isoformat()
    )


def test_late_history_does_not_duplicate_an_existing_realtime_episode(reads_scene, monkeypatch):
    scene = reads_scene
    unit, definition, rule, result = scene_values(scene)
    now = datetime.now(UTC)
    opened, closed = now - timedelta(minutes=2), now - timedelta(minutes=1)
    calls = []
    monkeypatch.setattr(pond_alerts, "_outbox", lambda *args: calls.append(args))

    def emit(tx):
        worker._event(
            tx,
            rule,
            unit,
            result(2, opened + timedelta(seconds=20)),
            "OPEN",
            opened + timedelta(seconds=20),
            definition,
            {},
        )
        worker._event(tx, rule, unit, result(8, closed), "RECOVER", closed, definition, {})
        context = {"episode_key": str(uuid4()), "start": opened, "end": closed}
        worker._event(
            tx, rule, unit, result(2, opened), "OPEN", now, definition, {}, history={**context, "at": opened}
        )
        worker._event(
            tx,
            rule,
            unit,
            result(8, closed),
            "RECOVER",
            now,
            definition,
            {},
            history={**context, "at": closed},
        )

    scene.run(emit)
    rows = scene.sql(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND rule_id=%s",
        (scene.s.ids["org"], rule["rule_id"]),
    )
    assert len(rows) == 1 and rows[0]["status"] == "RECOVERED" and len(calls) == 1


def test_late_history_extension_preserves_event_and_prior_interval(reads_scene, monkeypatch):
    scene = reads_scene
    unit, definition, rule, result = scene_values(scene)
    now = datetime.now(UTC)
    calls = []
    monkeypatch.setattr(pond_alerts, "_outbox", lambda *args: calls.append(args))
    first = now - timedelta(minutes=3)
    last = now - timedelta(minutes=1)

    def emit(tx, start, end):
        context = {"episode_key": start.isoformat(), "start": start, "end": end}
        worker._event(
            tx, rule, unit, result(2, start), "OPEN", now, definition, {}, history={**context, "at": start}
        )
        worker._event(
            tx, rule, unit, result(8, end), "RECOVER", now, definition, {}, history={**context, "at": end}
        )

    scene.run(lambda tx: emit(tx, first + timedelta(seconds=20), last - timedelta(seconds=20)))
    scene.run(lambda tx: emit(tx, first, last))
    scene.run(lambda tx: emit(tx, first, last))
    rows = scene.sql(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND rule_id=%s",
        (scene.s.ids["org"], rule["rule_id"]),
    )
    assert (
        len(rows) == 1 and rows[0]["triggered_at"] == first and rows[0]["recovered_at"] == last and not calls
    )
    assert (
        rows[0]["evidence"]["historical_extensions"][0]["previous_interval"]["start"]
        == (first + timedelta(seconds=20)).isoformat()
    )
    scene.run(lambda tx: emit(tx, last - timedelta(seconds=10), last + timedelta(seconds=10)))
    rows = scene.sql(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND rule_id=%s",
        (scene.s.ids["org"], rule["rule_id"]),
    )
    assert len(rows) == 1 and len(rows[0]["evidence"]["historical_extensions"]) == 2 and not calls


def test_timely_received_completed_episode_notifies_once_and_keeps_actual_interval(reads_scene, monkeypatch):
    scene = reads_scene
    unit, definition, rule, result = scene_values(scene)
    now = datetime.now(UTC)
    opened, closed = now - timedelta(seconds=4), now - timedelta(seconds=2)
    context = {"episode_key": str(uuid4()), "start": opened, "end": closed, "notify": True}
    calls = []
    monkeypatch.setattr(pond_alerts, "_outbox", lambda *args: calls.append(args))

    def emit(tx):
        worker._event(
            tx, rule, unit, result(2, opened), "OPEN", now, definition, {}, history={**context, "at": opened}
        )
        worker._event(
            tx,
            rule,
            unit,
            result(8, closed),
            "RECOVER",
            now,
            definition,
            {},
            history={**context, "at": closed},
        )

    scene.run(emit)
    scene.run(emit)
    rows = scene.sql(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND rule_id=%s",
        (scene.s.ids["org"], rule["rule_id"]),
    )
    assert len(rows) == 1 and rows[0]["status"] == "RECOVERED" and len(calls) == 1
    assert (
        rows[0]["triggered_at"] == opened
        and rows[0]["recovered_at"] == closed
        and rows[0]["evidence"]["history_only"] is False
    )
