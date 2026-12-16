"""仅一次性预警审计库内全新UUID数据；事务、CAS、范围、持久事件和发件箱联测。"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from huahai_iot_farm import pond_alerts as p
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository

ROOT = Path(__file__).resolve().parents[2]


def alert_databases():
    if any(os.environ.get(name) for name in (
        "HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE",
    )):
        from test_stock_summary_rehearsal_postgres import rehearsal_dsns

        owner, runtime = rehearsal_dsns()
    else:
        paths = [ROOT / ".local/pond-alerts" / name for name in ["owner-dsn", "runtime-dsn"]]
        if not all(path.exists() for path in paths):
            pytest.skip("一次性预警专库未配置")
        owner, runtime = [path.read_text().strip() for path in paths]
        for dsn in [owner, runtime]:
            cfg = conninfo_to_dict(dsn)
            assert cfg["dbname"].startswith("huahai_farm_audit_pond_alerts_")
            assert cfg["host"] == "127.0.0.1" and cfg["port"] == "55461"
    assert conninfo_to_dict(runtime)["user"] == "huahai_farm_runtime"
    return owner, runtime


@pytest.fixture
def alerts_scene():
    owner, runtime = alert_databases()
    ids = {key: uuid4() for key in ["org", "owner", "peer", "station", "group", "a", "b"]}
    with psycopg.connect(owner) as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'预警本地验证公司')", (ids["org"],)
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["org"],))
        for key, role, scope in [("owner", "COMPANY_ADMIN", "ALL_COMPANY"), ("peer", "FARMER", "SCOPED")]:
            c.execute(
                "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)",
                (ids[key], "预警验证" + key),
            )
            c.execute(
                """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,%s,%s)""",
                (ids["org"], ids[key], role, scope),
            )
        c.execute(
            """INSERT INTO farm.member_permission_overrides
 (organization_id,membership_id,permission_code,allowed,updated_by)
 SELECT %s,membership_id,'iot.alerts.configure',true,%s FROM farm.company_memberships
 WHERE organization_id=%s AND user_id=%s""",
            (ids["org"], ids["owner"], ids["org"], ids["owner"]),
        )
        c.execute(
            """INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)
 VALUES(%s,%s,%s,'预警验证基地','AQUACULTURE')""",
            (ids["station"], ids["org"], str(ids["station"])),
        )
        c.execute(
            """UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY'
 WHERE station_id=%s""",
            (ids["station"],),
        )
        c.execute(
            """INSERT INTO farm.management_groups(group_id,organization_id,station_id,name)
 VALUES(%s,%s,%s,'验证管理组')""",
            (ids["group"], ids["org"], ids["station"]),
        )
        for key, code in [("a", "34"), ("b", "35")]:
            c.execute(
                """INSERT INTO farm.production_units
 (unit_id,organization_id,station_id,group_id,unit_type,name,code) VALUES(%s,%s,%s,%s,'POND',%s,%s)""",
                (ids[key], ids["org"], ids["station"], ids["group"], code + "号塘", code),
            )
        c.execute(
            """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)
 SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s""",
            (ids["org"], ids["a"], ids["owner"], ids["org"], ids["peer"]),
        )
    repo = PostgresFarmRepository(lambda: psycopg.connect(runtime))
    return ids, repo


def configure(repo, ids, unit="a", *, rule_changes=None, **values):
    rule = {
        "rule_id": str(uuid4()),
        "metric_code": 41206,
        "lower": "4",
        "severity": "CRITICAL",
        "sustain_seconds": 0,
        "recovery_seconds": 0,
        "stale_after_seconds": 120,
    }
    rule.update(rule_changes or {})
    body = p.AlertRulesSave(
        client_command_id=uuid4(),
        expected_version=0,
        rules=[rule],
        notification_policy={"mode": "ALL_AUTHORIZED", "repeat_seconds": 60},
        **values,
    )
    result = repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids[unit], body))
    return result, body


def test_postgres_rule_cas_replay_scope_and_no_default_threshold(alerts_scene):
    ids, repo = alerts_scene
    original = repo.run(ids["owner"], ids["org"], lambda tx: p.rules(tx, ids["a"]))
    assert original["rules"] == [] and original["version"] == 0
    assert original["notification_policy"]["mode"] == "ALL_AUTHORIZED"
    first, command = configure(repo, ids)
    assert first["version"] == 1
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], command))["replayed"]
    stale = command.model_copy(update={"client_command_id": uuid4()})
    with pytest.raises(FarmError) as err:
        repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], stale))
    assert err.value.code == "VERSION_CONFLICT"
    with pytest.raises(FarmError) as err:
        repo.run(ids["peer"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], command))
    assert err.value.status == 403
    with pytest.raises(FarmError) as err:
        repo.run(ids["peer"], ids["org"], lambda tx: p.rules(tx, ids["b"]))
    assert err.value.status == 404


def test_postgres_evaluate_and_center_transactional_outbox_recovery_and_offline(alerts_scene):
    ids, repo = alerts_scene
    configure(repo, ids)
    now = datetime.now(UTC)
    state = {
        "observed_at": now.isoformat(),
        "value_text": "3",
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "source_type": "DEVICE",
        "gateway_id": str(uuid4()),
        "point_id": str(uuid4()),
        "channel_id": "do",
        "metric_code": 41206,
        "unit_id": str(ids["a"]),
    }

    def evaluate(at, readings):
        def run(tx):
            real_one = tx.one

            def one(sql, params=()):
                if isinstance(sql, str) and "SELECT farm.overview_iot(" in sql:
                    return {"facts": {"readings": readings, "alerts": []}}
                return real_one(sql, params)

            tx.one = one
            return p.evaluate(tx, now=at)

        return repo.run(ids["owner"], ids["org"], run)

    evaluate(now, [state])
    evaluate(now, [state])
    first = repo.run(ids["peer"], ids["org"], lambda tx: p.center(tx, station_id=ids["station"], now=now))
    assert len(first["items"]) == 1
    event = first["items"][0]
    assert event["base_name"] == "预警验证基地" and event["pond_code"] == "34"
    assert event["alert_type"] == "LOW" and event["status"] == "ACTIVE"
    assert event["notification_generation"] == 1
    outbox = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.all("SELECT * FROM farm.pond_alert_outbox WHERE organization_id=%s", (ids["org"],)),
    )
    assert len(outbox) == 1 and outbox[0]["payload"]["notification_generation"] == 1
    # 同级重复有独立slot但仍同一事件，不把通知回执当成已读/确认。
    evaluate(now + timedelta(seconds=60), [state])
    assert (
        len(
            repo.run(
                ids["owner"],
                ids["org"],
                lambda tx: tx.all(
                    "SELECT * FROM farm.pond_alert_outbox WHERE organization_id=%s", (ids["org"],)
                ),
            )
        )
        == 2
    )
    # 断流只新增数据中断，不解除低氧预警。
    evaluate(now + timedelta(seconds=121), [state])
    active = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, now=now + timedelta(seconds=121)))
    assert {r["alert_type"] for r in active["items"]} == {"LOW", "OFFLINE"}
    evaluate(
        now + timedelta(seconds=122),
        [{**state, "observed_at": (now + timedelta(seconds=122)).isoformat(), "value_text": "6"}],
    )
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"] == []
    history = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))
    assert all(r["status"] == "RECOVERED" for r in history["items"])


def test_postgres_no_probes_and_test_only_cannot_claim_normal_or_send(alerts_scene):
    ids, repo = alerts_scene
    configure(repo, ids)
    # 真正执行现有完整RLS/归属事实桥；该新公司确实没有探头。
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx))
    view = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))
    assert view["items"] == []
    assert view["health"]["units_without_sensors"] == 1
    assert view["health"]["unknown_sensor_units"] == 1
    assert (
        repo.run(
            ids["owner"],
            ids["org"],
            lambda tx: tx.all("SELECT * FROM farm.pond_alert_outbox WHERE organization_id=%s", (ids["org"],)),
        )
        == []
    )


def legacy_source(ids, samples, *, received_at=None):
    """仅专用本地库合成既有V2来源，不接MQTT或物理设备。"""
    actor, gateway, point = uuid4(), uuid4(), uuid4()
    key = uuid4().hex
    start = min(at for at, _ in samples) - timedelta(seconds=1)
    with psycopg.connect(alert_databases()[0]) as c:
        c.execute(
            """INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash)
 VALUES(%s,%s,'预警合成来源','$argon2id$unusable-fixture')""",
            (actor, key),
        )
        c.execute(
            """INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no)
 VALUES(%s,%s,%s,%s,%s)""",
            (gateway, ids["station"], key, key, key),
        )
        c.execute(
            """INSERT INTO iot.gateway_credentials
 (gateway_id,version_no,credential_hash,hash_key_version,valid_from,created_by)
 VALUES(%s,1,%s,'local-test',now()-interval '1 day',%s)""",
            (gateway, "1" * 64, actor),
        )
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        c.execute(
            """INSERT INTO iot.measurement_points(point_id,station_id,name,created_by)
 VALUES(%s,%s,'预警合成探头',%s)""",
            (point, ids["station"], actor),
        )
        c.execute(
            """INSERT INTO farm.unit_point_bindings
 (organization_id,station_id,unit_id,point_id,valid_from) VALUES(%s,%s,%s,%s,%s)""",
            (ids["org"], ids["station"], ids["a"], point, start),
        )
        payload = {
            "buses": [{"bus_id": "rs485-1"}],
            "devices": [
                {
                    "asset_id": key,
                    "point_id": str(point),
                    "enabled": True,
                    "bus_id": "rs485-1",
                    "modbus_address": 1,
                    "channels": [
                        {"channel_id": "do", "channel_key": "do", "binding_revision": 1, "enabled": True}
                    ],
                    "template": {"outputs": [{"channel_key": "do", "metric_code": 41206, "unit": "mg/L"}]},
                }
            ]
        }
        c.execute(
            """INSERT INTO iot.sensor_configuration_versions
 (gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by)
 VALUES(%s,1,%s,%s,%s,%s,%s)""",
            (gateway, key, ids["station"], json.dumps(payload), "1" * 64, actor),
        )
        c.execute(
            """INSERT INTO iot.sensor_configuration_state
 (gateway_id,desired_revision,reported_revision,reported_hash,sync_status)
 VALUES(%s,1,1,%s,'APPLIED')""",
            (gateway, "1" * 64),
        )
        event_ids = []
        for index, (at, value) in enumerate(samples):
            frozen = {
                "gateway_id": str(gateway),
                "station_id": str(ids["station"]),
                "node_id": key,
                "asset_id": key,
                "point_id": str(point),
                "channel_id": "do",
                "binding_revision": 1,
                "config_revision": 1,
                "metric_code": 41206,
                "unit": "mg/L",
                "value": value,
                "source_type": "DEVICE",
                "quality": "GOOD",
                "calibration_state": "VERIFIED",
                "control_eligible": False,
            }
            eid = uuid4()
            c.execute(
                """INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,
 payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at,received_at)
 VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',clock_timestamp(),coalesce(%s,clock_timestamp()))""",
                (
                    eid,
                    gateway,
                    ids["station"],
                    uuid4().hex,
                    "3" * 64,
                    Jsonb(frozen),
                    key.ljust(64, "0"),
                    int(at.timestamp() * 1000) + index,
                    int(at.timestamp() * 1000),
                    received_at,
                ),
            )
            event_ids.append(eid)
    return event_ids


def test_durable_stream_catches_short_low_and_recovery_between_polls(alerts_scene):
    ids, repo = alerts_scene
    configure(repo, ids)
    now = datetime.now(UTC) + timedelta(seconds=1)
    events = legacy_source(ids, [(now, "3"), (now + timedelta(seconds=1), "6")])
    stream = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.one(
            "SELECT farm.pond_alert_observations(%s,%s,1) AS value", (ids["a"], now - timedelta(seconds=5))
        )["value"],
    )
    assert stream["has_more"] and len(stream["items"]) == 1
    assert stream["items"][0]["current_source"] is True
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=2)))
    history = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))
    assert len(history["items"]) == 1 and history["items"][0]["status"] == "RECOVERED"
    assert history["items"][0]["alert_type"] == "LOW"
    outbox = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.all("SELECT * FROM farm.pond_alert_outbox WHERE organization_id=%s", (ids["org"],)),
    )
    assert len(outbox) == 1 and outbox[0]["payload"]["status"] == "ACTIVE"
    consumed = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.all(
            "SELECT event_id FROM farm.pond_alert_consumed_observations WHERE organization_id=%s",
            (ids["org"],),
        ),
    )
    assert {r["event_id"] for r in consumed} == {str(eid) for eid in events}
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=3)))
    assert len(repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"]) == 1


@pytest.mark.parametrize("case", ["reversed", "across_pages", "late_sustain_across_pages"])
def test_recovered_offline_upload_is_history_only(alerts_scene, case):
    ids, repo = alerts_scene
    configure(repo, ids, rule_changes={"sustain_seconds": 2} if case == "late_sustain_across_pages" else None)
    start = datetime.now(UTC) + timedelta(seconds=1)
    low = (start, "2")
    normal = (start + timedelta(seconds=3), "8")
    if case == "reversed":
        samples = [normal, low]
    elif case == "late_sustain_across_pages":
        samples = [normal] * 199 + [low, (start + timedelta(seconds=2), "2")]
    else:
        samples = [(start + timedelta(milliseconds=i), "2") for i in range(200)] + [normal]
    legacy_source(ids, samples, received_at=start + timedelta(seconds=10))

    def poll():
        return repo.run(
            ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=start + timedelta(seconds=12))
        )

    def outbox():
        return repo.run(ids["owner"], ids["org"], lambda tx: tx.all(
            "SELECT event_id FROM farm.pond_alert_outbox WHERE organization_id=%s", (ids["org"],)
        ))

    result = poll()
    assert outbox() == []
    if case != "reversed":
        assert result["has_more"]
        assert not poll()["has_more"]
        assert outbox() == []
    history = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"]
    assert [(item["alert_type"], item["status"]) for item in history] == [("LOW", "RECOVERED")]
    assert not poll()["has_more"]
    assert outbox() == []


def test_unavailable_late_replay_records_review_without_blocking_live_poll(alerts_scene, monkeypatch):
    from huahai_iot_farm import alert_rule_center

    ids, repo = alerts_scene
    configure(repo, ids, rule_changes={"sustain_seconds": 2})
    start = datetime.now(UTC) + timedelta(seconds=1)
    normal = (start + timedelta(seconds=3), "8")
    events = legacy_source(
        ids, [normal] * 199 + [(start, "2"), (start + timedelta(seconds=2), "2")],
        received_at=start + timedelta(seconds=10),
    )
    monkeypatch.setattr(alert_rule_center, "live_observations", lambda *a: ([], True))
    for expected in (True, False):
        result = repo.run(
            ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=start + timedelta(seconds=12))
        )
        assert result["has_more"] is expected

    def stored(tx):
        outcome = tx.one(
            "SELECT outcome FROM farm.pond_alert_consumed_observations "
            "WHERE organization_id=%s AND event_id=%s",
            (ids["org"], events[-1]),
        )
        evaluation = tx.one(
            "SELECT evaluation_state FROM farm.pond_alert_evaluations WHERE unit_id=%s", (ids["a"],)
        )
        return outcome["outcome"], evaluation["evaluation_state"]

    assert repo.run(ids["owner"], ids["org"], stored) == ["HISTORY_REVIEW_REQUIRED", "UNKNOWN"]


def test_stream_batch_does_not_advance_to_latest_before_pending_low(alerts_scene):
    ids, repo = alerts_scene
    configure(repo, ids)
    now = datetime.now(UTC) + timedelta(seconds=1)
    samples = [(now + timedelta(milliseconds=10 * i), "3" if i == 200 else "6") for i in range(202)]
    legacy_source(ids, samples)
    first = repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=3)))
    assert first["has_more"]
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"] == []
    second = repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=4)))
    assert not second["has_more"]
    history = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"]
    assert len(history) == 1 and history[0]["status"] == "RECOVERED"


def test_device_rebinding_does_not_send_old_pond_observation_to_new_pond(alerts_scene):
    ids, repo = alerts_scene
    configure(repo, ids)
    configure(repo, ids, "b")
    now = datetime.now(UTC)
    events = legacy_source(ids, [(now, "3")])
    with psycopg.connect(alert_databases()[0]) as c:
        # 当前归属RPC使用数据库时钟，夹具也据此证明换塘已经生效。
        moved_at = c.execute("SELECT clock_timestamp()").fetchone()[0]
        point = c.execute(
            "SELECT frozen->>'point_id' FROM iot.channel_ingest WHERE event_id=%s", (events[0],)
        ).fetchone()[0]
        c.execute(
            """UPDATE farm.unit_point_bindings SET valid_until=%s
 WHERE organization_id=%s AND point_id=%s""",
            (moved_at, ids["org"], point),
        )
        c.execute(
            """INSERT INTO farm.unit_point_bindings
 (organization_id,station_id,unit_id,point_id,valid_from) VALUES(%s,%s,%s,%s,%s)""",
            (ids["org"], ids["station"], ids["b"], point, moved_at),
        )
    current = repo.run(ids["owner"], ids["org"], lambda tx: tx.one(
        """SELECT now() AS checked_at,array_agg(unit_id ORDER BY unit_id) AS units
 FROM farm.unit_point_bindings WHERE organization_id=%s AND point_id=%s
 AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())""", (ids["org"], point)))
    assert datetime.fromisoformat(current["checked_at"]) >= moved_at
    assert current["units"] == [str(ids["b"])]
    # 历史读数在换塘前；当前归属已变化，A和B都不应把它当成当前低氧。
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=3)))
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"] == []


def test_evaluation_rollback_keeps_event_ledger_and_outbox_atomic(alerts_scene):
    ids, repo = alerts_scene
    configure(repo, ids)
    now = datetime.now(UTC) + timedelta(seconds=1)
    legacy_source(ids, [(now, "3")])

    def abort(tx):
        p.evaluate(tx, now=now + timedelta(seconds=1))
        raise RuntimeError("本地故障注入")

    with pytest.raises(RuntimeError, match="本地故障注入"):
        repo.run(ids["owner"], ids["org"], abort)
    for table in ["pond_alert_events", "pond_alert_outbox", "pond_alert_consumed_observations"]:
        assert (
            repo.run(
                ids["owner"],
                ids["org"],
                lambda tx, table=table: tx.all(
                    f"SELECT * FROM farm.{table} WHERE organization_id=%s", (ids["org"],)
                ),
            )
            == []
        )
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=1)))
    assert len(repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"]) == 1


def test_all_rules_disabled_is_not_a_stale_worker_or_missing_sensor(alerts_scene):
    ids, repo = alerts_scene
    configured, command = configure(repo, ids)
    now = datetime.now(UTC)
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now))
    disabled = p.AlertRulesSave(
        **{
            **command.model_dump(),
            "client_command_id": uuid4(),
            "expected_version": configured["version"],
            "rules": [{**rule.model_dump(), "enabled": False} for rule in command.rules],
        }
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], disabled))
    after_disable = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, now=now))
    assert after_disable["health"]["units_without_sensors"] == 0
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=1)))
    view = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, now=now + timedelta(seconds=120)))
    assert view["health"]["evaluation_state"] == "NOT_STARTED"
    assert view["health"]["rule_count"] == 0
    assert view["health"]["units_without_sensors"] == 0
    assert view["health"]["stale_units"] == 0
    original = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.all(
            "SELECT * FROM farm.pond_alert_evaluations WHERE organization_id=%s", (ids["org"],)
        ),
    )
    repo.run(
        ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=1000), test_only=True)
    )
    assert (
        repo.run(
            ids["owner"],
            ids["org"],
            lambda tx: tx.all(
                "SELECT * FROM farm.pond_alert_evaluations WHERE organization_id=%s", (ids["org"],)
            ),
        )
        == original
    )


@pytest.mark.parametrize("inactive_kind", ["unit", "station"])
def test_inactive_units_or_stations_do_not_make_worker_health_stale(alerts_scene, inactive_kind):
    ids, repo = alerts_scene
    configure(repo, ids)
    now = datetime.now(UTC)
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now))
    with psycopg.connect(alert_databases()[0]) as c:
        if inactive_kind == "unit":
            c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (ids["a"],))
        else:
            c.execute("UPDATE iot.stations SET status='INACTIVE' WHERE station_id=%s", (ids["station"],))
    view = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, now=now + timedelta(seconds=120)))
    assert view["health"]["evaluation_state"] == "NOT_STARTED"
    assert view["health"]["rule_count"] == 0


@pytest.mark.parametrize("initial_value", ["3", "6"])
def test_previously_monitored_source_moved_out_does_not_open_old_pond_offline(alerts_scene, initial_value):
    ids, repo = alerts_scene
    configure(repo, ids)
    now = datetime.now(UTC)
    events = legacy_source(ids, [(now, initial_value)])
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=1)))
    before = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.all("SELECT * FROM farm.pond_alert_outbox WHERE organization_id=%s", (ids["org"],)),
    )
    with psycopg.connect(alert_databases()[0]) as c:
        # 以RPC使用的数据库时钟登记已完成迁出，避免宿主机时钟的毫秒偏差。
        moved_at = c.execute("SELECT clock_timestamp()").fetchone()[0]
        point = c.execute(
            "SELECT frozen->>'point_id' FROM iot.channel_ingest WHERE event_id=%s", (events[0],)
        ).fetchone()[0]
        c.execute(
            """UPDATE farm.unit_point_bindings SET valid_until=%s
 WHERE organization_id=%s AND point_id=%s""",
            (moved_at, ids["org"], point),
        )
        c.execute(
            """INSERT INTO farm.unit_point_bindings
 (organization_id,station_id,unit_id,point_id,valid_from) VALUES(%s,%s,%s,%s,%s)""",
            (ids["org"], ids["station"], ids["b"], point, moved_at),
        )
    current = repo.run(ids["owner"], ids["org"], lambda tx: tx.one(
        """SELECT now() AS checked_at,array_agg(unit_id ORDER BY unit_id) AS units
 FROM farm.unit_point_bindings WHERE organization_id=%s AND point_id=%s
 AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())""", (ids["org"], point)))
    assert datetime.fromisoformat(current["checked_at"]) >= moved_at
    assert current["units"] == [str(ids["b"])]
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=now + timedelta(seconds=121)))
    history = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, unit_id=ids["a"], status="ALL"))[
        "items"
    ]
    assert not any(e["alert_type"] == "OFFLINE" for e in history)
    if initial_value == "3":
        assert len(history) == 1 and history[0]["status"] == "ACTIVE"
        assert history[0]["evidence"]["current_source"] is False
    assert (
        repo.run(
            ids["owner"],
            ids["org"],
            lambda tx: tx.all("SELECT * FROM farm.pond_alert_outbox WHERE organization_id=%s", (ids["org"],)),
        )
        == before
    )


def evaluate_readings(repo, ids, at, readings):
    def run(tx):
        actual = tx.one

        def one(sql, params=()):
            if isinstance(sql, str) and "SELECT farm.overview_iot(" in sql:
                return {"facts": {"readings": readings, "alerts": []}}
            return actual(sql, params)

        tx.one = one
        return p.evaluate(tx, now=at)

    return repo.run(ids["owner"], ids["org"], run)


def semantic_reading(ids, at, value):
    return {
        "observed_at": at.isoformat(),
        "value_text": value,
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "source_type": "DEVICE",
        "gateway_id": "semantic-gateway",
        "point_id": "semantic-point",
        "channel_id": "do",
        "metric_code": 41206,
        "unit_id": str(ids["a"]),
    }


def test_unrelated_rule_update_preserves_active_oxygen_event(alerts_scene):
    ids, repo = alerts_scene
    initial, command = configure(repo, ids)
    now = datetime.now(UTC) + timedelta(seconds=1)
    current = semantic_reading(ids, now, "3")
    evaluate_readings(repo, ids, now, [current])
    event = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"][0]
    ph = {**command.rules[0].model_dump(), "rule_id": uuid4(), "metric_code": 41202, "lower": "6"}
    changed = p.AlertRulesSave(
        **{
            **command.model_dump(),
            "client_command_id": uuid4(),
            "expected_version": initial["version"],
            "rules": [command.rules[0].model_dump(), ph],
        }
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], changed))
    evaluate_readings(repo, ids, now + timedelta(seconds=1), [current])
    after = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"]
    assert len(after) == 1 and after[0]["alert_id"] == event["alert_id"]
    assert after[0]["status"] == "ACTIVE" and after[0]["evidence"]["_alert_rule"] == initial["rules"][0]


def test_policy_and_other_metric_updates_keep_oxygen_sustain_and_recovery_timers(alerts_scene):
    ids, repo = alerts_scene
    oxygen = {
        "rule_id": uuid4(),
        "metric_code": 41206,
        "lower": "4",
        "severity": "CRITICAL",
        "sustain_seconds": 10,
        "recovery_seconds": 10,
        "stale_after_seconds": 120,
    }
    first = p.AlertRulesSave(
        client_command_id=uuid4(),
        expected_version=0,
        rules=[oxygen],
        notification_policy={"mode": "ALL_AUTHORIZED", "repeat_seconds": 60},
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], first))
    now = datetime.now(UTC) + timedelta(seconds=1)
    evaluate_readings(repo, ids, now, [semantic_reading(ids, now, "3")])
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"] == []
    policy = p.AlertRulesSave(
        **{
            **first.model_dump(),
            "client_command_id": uuid4(),
            "expected_version": 1,
            "notification_policy": {"mode": "ALL_AUTHORIZED", "repeat_seconds": 120},
        }
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], policy))
    evaluate_readings(
        repo, ids, now + timedelta(seconds=10), [semantic_reading(ids, now + timedelta(seconds=10), "3")]
    )
    active = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"]
    assert len(active) == 1
    evaluate_readings(
        repo, ids, now + timedelta(seconds=20), [semantic_reading(ids, now + timedelta(seconds=20), "6")]
    )
    ph = {**oxygen, "rule_id": uuid4(), "metric_code": 41202, "lower": "6"}
    unrelated = p.AlertRulesSave(
        **{**policy.model_dump(), "client_command_id": uuid4(), "expected_version": 2, "rules": [oxygen, ph]}
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], unrelated))
    evaluate_readings(
        repo, ids, now + timedelta(seconds=30), [semantic_reading(ids, now + timedelta(seconds=30), "6")]
    )
    history = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"]
    assert len(history) == 1 and history[0]["alert_id"] == active[0]["alert_id"]
    assert history[0]["status"] == "RECOVERED"


def test_notification_policy_update_does_not_hide_pending_short_durable_alert(alerts_scene):
    ids, repo = alerts_scene
    initial, command = configure(repo, ids)
    now = datetime.now(UTC)
    legacy_source(ids, [(now, "3"), (now + timedelta(milliseconds=1), "6")])
    changed = p.AlertRulesSave(
        **{
            **command.model_dump(),
            "client_command_id": uuid4(),
            "expected_version": initial["version"],
            "notification_policy": {"mode": "ALL_AUTHORIZED", "repeat_seconds": 120},
        }
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], changed))
    repo.run(
        ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=datetime.now(UTC) + timedelta(seconds=1))
    )
    history = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx, status="ALL"))["items"]
    assert len(history) == 1 and history[0]["status"] == "RECOVERED"


def test_rule_changed_away_and_back_cannot_resurrect_old_sustain_timer(alerts_scene):
    ids, repo = alerts_scene
    oxygen = {
        "rule_id": uuid4(),
        "metric_code": 41206,
        "lower": "4",
        "severity": "CRITICAL",
        "sustain_seconds": 10,
        "recovery_seconds": 10,
        "stale_after_seconds": 120,
    }
    original = p.AlertRulesSave(
        client_command_id=uuid4(),
        expected_version=0,
        rules=[oxygen],
        notification_policy={"mode": "ALL_AUTHORIZED", "repeat_seconds": 60},
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], original))
    now = datetime.now(UTC)
    evaluate_readings(repo, ids, now, [semantic_reading(ids, now, "3")])
    for version, lower in [(1, "5"), (2, "4")]:
        command = p.AlertRulesSave(
            **{
                **original.model_dump(),
                "client_command_id": uuid4(),
                "expected_version": version,
                "rules": [{**oxygen, "lower": lower}],
            }
        )
        repo.run(ids["owner"], ids["org"], lambda tx, command=command: p.save_rules(tx, ids["a"], command))
    # 先扫仍新鲜但发生在本代规则启用前的旧latest，再接收新读数。
    evaluate_readings(repo, ids, now + timedelta(seconds=1), [semantic_reading(ids, now, "3")])
    states = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.all(
            "SELECT state FROM farm.pond_alert_states WHERE organization_id=%s AND unit_id=%s",
            (ids["org"], ids["a"]),
        ),
    )
    assert len(states) == 1
    assert states[0]["state"]["bad_since"] == states[0]["state"]["_rule_started_at"]
    assert states[0]["state"]["reading"]["observed_at"] == now.isoformat()
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"] == []
    evaluate_readings(
        repo, ids, now + timedelta(seconds=10), [semantic_reading(ids, now + timedelta(seconds=10), "3")]
    )
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"] == []
    evaluate_readings(
        repo, ids, now + timedelta(seconds=20), [semantic_reading(ids, now + timedelta(seconds=20), "3")]
    )
    active = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"]
    assert len(active) == 1 and active[0]["alert_type"] == "LOW"


def publish_latest(event_id):
    """专用新库中发布合成持久事实的最新投影，不mock业务读取RPC。"""
    with psycopg.connect(alert_databases()[0]) as c:
        c.execute(
            """INSERT INTO iot.channel_public_latest
 (gateway_id,station_id,channel_id,config_revision,event_id,observed_at_ms,storage_ts_ms,frozen)
 SELECT gateway_id,station_id,frozen->>'channel_id',(frozen->>'config_revision')::bigint,
 event_id,observed_at_ms,storage_ts_ms,frozen FROM iot.channel_ingest WHERE event_id=%s
 ON CONFLICT(gateway_id,channel_id,config_revision) DO UPDATE SET event_id=excluded.event_id,
 observed_at_ms=excluded.observed_at_ms,storage_ts_ms=excluded.storage_ts_ms,frozen=excluded.frozen""",
            (event_id,),
        )


def append_observation(event_id, at, value):
    with psycopg.connect(alert_databases()[0]) as c:
        new_id = uuid4()
        c.execute(
            """INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,
 payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at)
 SELECT %s,gateway_id,station_id,%s,payload_hash,'{}',frozen||%s,stream_key,%s,%s,'STORED',clock_timestamp()
 FROM iot.channel_ingest WHERE event_id=%s""",
            (
                new_id,
                uuid4().hex,
                Jsonb({"value": value}),
                int(at.timestamp() * 1000),
                int(at.timestamp() * 1000),
                event_id,
            ),
        )
    publish_latest(new_id)
    return new_id


def test_rule_activation_immediately_evaluates_two_seconds_old_latest_zero_sustain(alerts_scene):
    ids, repo = alerts_scene
    observed = datetime.now(UTC) - timedelta(seconds=2)
    event_id = legacy_source(ids, [(observed, "3")])[0]
    publish_latest(event_id)
    configure(repo, ids)
    # 原始入库和最新投影都已在启用前存在；真实RPC读取而非mock。
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx))
    active = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"]
    assert len(active) == 1 and active[0]["alert_type"] == "LOW"
    actual = datetime.fromtimestamp(int(observed.timestamp() * 1000) / 1000, UTC)
    assert p.instant(active[0]["observed_at"]) == actual
    assert active[0]["value"] == "3"
    assert p.instant(active[0]["triggered_at"]) > actual


def test_rule_activation_sustain_uses_activation_anchor_and_old_polls_do_not_accumulate(alerts_scene):
    ids, repo = alerts_scene
    observed = datetime.now(UTC) - timedelta(seconds=2)
    event_id = legacy_source(ids, [(observed, "3")])[0]
    publish_latest(event_id)
    oxygen = {
        "rule_id": uuid4(),
        "metric_code": 41206,
        "lower": "4",
        "severity": "CRITICAL",
        "sustain_seconds": 10,
        "recovery_seconds": 10,
        "stale_after_seconds": 120,
    }
    command = p.AlertRulesSave(
        client_command_id=uuid4(),
        expected_version=0,
        rules=[oxygen],
        notification_policy={"mode": "ALL_AUTHORIZED", "repeat_seconds": 60},
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], command))
    effective = p.instant(
        repo.run(
            ids["owner"],
            ids["org"],
            lambda tx: tx.one(
                "SELECT updated_at FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=%s",
                (ids["org"], ids["a"]),
            ),
        )["updated_at"]
    )
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=effective + timedelta(seconds=1)))
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=effective + timedelta(seconds=20)))
    assert repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"] == []
    state = repo.run(
        ids["owner"],
        ids["org"],
        lambda tx: tx.one(
            "SELECT state FROM farm.pond_alert_states WHERE organization_id=%s AND unit_id=%s",
            (ids["org"], ids["a"]),
        ),
    )["state"]
    assert p.instant(state["bad_since"]) == effective
    assert p.instant(state["last_observed_at"]) == datetime.fromtimestamp(
        int(observed.timestamp() * 1000) / 1000, UTC
    )
    sample_at = effective + timedelta(seconds=20)
    append_observation(event_id, sample_at, "3")
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx, now=sample_at + timedelta(seconds=1)))
    active = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"]
    assert len(active) == 1 and active[0]["alert_type"] == "LOW"


def test_rule_activation_expired_latest_is_offline_not_current_threshold_value(alerts_scene):
    ids, repo = alerts_scene
    observed = datetime.now(UTC) - timedelta(seconds=121)
    event_id = legacy_source(ids, [(observed, "3")])[0]
    publish_latest(event_id)
    configure(repo, ids)
    repo.run(ids["owner"], ids["org"], lambda tx: p.evaluate(tx))
    active = repo.run(ids["owner"], ids["org"], lambda tx: p.center(tx))["items"]
    assert len(active) == 1 and active[0]["alert_type"] == "OFFLINE"
    assert p.instant(active[0]["observed_at"]) == datetime.fromtimestamp(
        int(observed.timestamp() * 1000) / 1000, UTC
    )
