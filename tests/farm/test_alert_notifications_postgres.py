"""只新审计库：真实权限/事务/订阅账/静音/并发，微信以内存服务商替身隔离。"""
# ruff: noqa: F811  -- pytest跨文件fixture必须导入，不是测试函数的普通形参覆盖。

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_pond_alerts_postgres import ROOT, alerts_scene, configure  # noqa: F401, F811

from huahai_iot_farm import alert_notifications as n
from huahai_iot_farm import create_farm_app
from huahai_iot_farm import pond_alerts as p
from huahai_iot_farm.repository import serializable


class Provider:
    appid = "wx3532523752fe7543"
    template_id = "synthetic-alert-template"

    def __init__(self, error=None):
        self.calls, self.error = [], error

    def send(self, *, openid, event):
        self.calls.append((openid, event))
        if self.error:
            raise self.error
        return {"status": "ACCEPTED", "provider_message_id": str(len(self.calls))}


def owner_connection():
    dsn = (ROOT / ".local/pond-alerts/owner-dsn").read_text().strip()
    connection = psycopg.connect(dsn)
    assert connection.info.dbname.startswith("huahai_farm_audit_pond_alerts_")
    return connection


def fixture(alerts_scene, tmp_path, *, status="ACTIVE", error=None):
    ids, repo = alerts_scene
    setting, _ = configure(repo, ids)
    provider = Provider(error)
    app = create_farm_app(
        repo.connect_factory,
        private_storage_root=tmp_path,
        local_test_mode=True,
        alert_notification_provider=provider,
    )
    service = app.state.farm_service
    event_id, outbox_id = uuid4(), uuid4()
    rule_id = setting["rules"][0]["rule_id"]
    at = datetime.now(UTC)
    with owner_connection() as c:
        for key in ["owner", "peer"]:
            c.execute(
                "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,%s,%s)",
                (ids[key], provider.appid, str(ids[key])),
            )
        c.execute(
            "INSERT INTO farm.pond_alert_events(event_id,organization_id,unit_id,station_id,"
            "rule_id,rule_version,fingerprint,alert_type,severity,status,metric_code,metric_label,value,unit,"
            "threshold_text,base_name,pond_code,pond_name,title,message,source_type,test_only,"
            "triggered_at,observed_at,updated_at) "
            "VALUES(%s,%s,%s,%s,%s,1,%s,'LOW','WARNING',%s,41206,'溶氧','2.1','mg/L','下限3',"
            "'预警验证基地','34','34号塘','预警','合成接口验收','DEVICE',false,%s,%s,%s) RETURNING *",
            (event_id, ids["org"], ids["a"], ids["station"], rule_id, str(event_id), status, at, at, at),
        ).fetchone()
        c.execute(
            "UPDATE farm.pond_alert_events SET evidence=%s WHERE event_id=%s",
            (Jsonb({"_alert_rule": setting["rules"][0], "current_source": True}), event_id),
        )
        from psycopg.rows import dict_row

        cursor = c.cursor(row_factory=dict_row)
        row = cursor.execute("SELECT * FROM farm.pond_alert_events WHERE event_id=%s", (event_id,)).fetchone()
        payload = serializable(row)
        payload.update(notification_policy={"mode": "ALL_AUTHORIZED"}, type_label="数值偏低")
        c.execute(
            "INSERT INTO farm.pond_alert_outbox(outbox_id,organization_id,event_id,unit_id,channel,"
            "next_attempt_at,payload,created_at) VALUES(%s,%s,%s,%s,'MINIAPP',%s,%s,%s)",
            (outbox_id, ids["org"], event_id, ids["a"], at, Jsonb(payload), at),
        )
    clients = {}
    for key in ["owner", "peer"]:
        client = TestClient(app)
        token = repo.session(ids[key], ids["org"])["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        clients[key] = client
    return ids, repo, provider, service, event_id, outbox_id, clients


def subscribe(clients, ids):
    for client in clients.values():
        response = client.post(
            f"/api/iot/farm/v1/organizations/{ids['org']}/alert-notifications/subscriptions",
            json={"client_command_id": str(uuid4()), "template_results": {Provider.template_id: "accept"}},
        )
        assert response.status_code == 201, response.text


def test_personal_mute_does_not_resolve_event_or_mute_colleague(alerts_scene, tmp_path):
    ids, repo, provider, service, event, _, clients = fixture(alerts_scene, tmp_path)
    subscribe(clients, ids)
    base = f"/api/iot/farm/v1/organizations/{ids['org']}"
    response = clients["peer"].post(
        base + f"/alert-center/{event}/mute",
        json={"client_command_id": str(uuid4()), "notification_generation": 1},
    )
    assert response.status_code == 200 and response.json()["data"]["risk_status"] == "ACTIVE"
    assert clients["peer"].get(base + "/alert-center").json()["data"]["items"][0]["muted"] is True
    assert clients["owner"].get(base + "/alert-center").json()["data"]["items"][0]["muted"] is False
    result = n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"])
    assert result["sent"] == 1 and provider.calls[0][0] == str(ids["owner"])
    assert provider.calls[0][1]["location_label"] == "34号塘"
    assert n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"])["attempted"] == 0


def test_worsening_critical_rule_creates_new_event_after_personal_warning_mute(alerts_scene, tmp_path):
    ids, repo = alerts_scene
    # 全新合成公司、模拟读数和内存供应商；5/3只检验分级流程，不是实际鱼种标准。
    rules = [
        {"rule_id": str(uuid4()), "metric_code": 41206, "lower": lower,
         "severity": severity, "sustain_seconds": 0, "recovery_seconds": 0,
         "stale_after_seconds": 120}
        for lower, severity in [("5", "WARNING"), ("3", "CRITICAL")]
    ]
    command = p.AlertRulesSave(
        client_command_id=uuid4(), expected_version=0, rules=rules,
        notification_policy={"mode": "ALL_AUTHORIZED", "repeat_seconds": 60},
    )
    setting = repo.run(ids["owner"], ids["org"], lambda tx: p.save_rules(tx, ids["a"], command))
    assert setting["protection_summary"]["state"] == "INCOMPLETE"
    assert any(row["code"] == "NO_PROTECTED_SPECIES" for row in setting["protection_summary"]["missing"])
    provider = Provider()
    app = create_farm_app(
        repo.connect_factory, private_storage_root=tmp_path, local_test_mode=True,
        alert_notification_provider=provider,
    )
    service = app.state.farm_service
    clients = {}
    with owner_connection() as connection:
        start = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        for key in ["owner", "peer"]:
            connection.execute(
                "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,%s,%s)",
                (ids[key], provider.appid, str(ids[key])),
            )
    for key in ["owner", "peer"]:
        clients[key] = TestClient(app)
        clients[key].headers["Authorization"] = "Bearer " + repo.session(ids[key], ids["org"])["access_token"]
    gateway, point = uuid4(), uuid4()

    def evaluate(seconds, value):
        at = start + timedelta(seconds=seconds)
        sample = {"observed_at": at.isoformat(), "value_text": value, "quality": "GOOD",
                  "calibration_state": "VERIFIED", "source_type": "DEVICE",
                  "gateway_id": str(gateway), "point_id": str(point), "channel_id": "do",
                  "metric_code": 41206, "unit_id": str(ids["a"])}

        def execute(tx):
            original = tx.one

            def one(sql, params=()):
                if isinstance(sql, str) and "SELECT farm.overview_iot(" in sql:
                    return {"facts": {"readings": [sample], "alerts": []}}
                return original(sql, params)

            tx.one = one
            return p.evaluate(tx, now=at)

        repo.run(ids["owner"], ids["org"], execute)
        return at

    def events():
        return repo.run(ids["owner"], ids["org"], lambda tx: tx.all(
            "SELECT event_id,severity,status,notification_generation FROM farm.pond_alert_events "
            "WHERE organization_id=%s ORDER BY severity", (ids["org"],),
        ))

    subscribe(clients, ids)
    at = evaluate(0, "4")
    warning = events()[0]
    assert warning["severity"] == "WARNING" and warning["status"] == "ACTIVE"
    assert n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"], now=at)["sent"] == 2
    response = clients["peer"].post(
        f"/api/iot/farm/v1/organizations/{ids['org']}/alert-center/{warning['event_id']}/mute",
        json={"client_command_id": str(uuid4()),
              "notification_generation": warning["notification_generation"]},
    )
    assert response.status_code == 200
    subscribe(clients, ids)  # 首次两份授权已消费，后续必须有新的有效一次授权。
    available = repo.run(ids["peer"], ids["org"], lambda tx: tx.all(
        "SELECT grant_id FROM farm.pond_alert_subscriptions WHERE organization_id=%s AND available",
        (ids["org"],),
    ))
    assert len(available) == 1
    peer_grant = available[0]["grant_id"]
    at = evaluate(61, "4")
    assert n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"], now=at)["sent"] == 1
    assert provider.calls[-1][0] == str(ids["owner"])  # 本人静音不影响同事的持续提醒。
    subscribe({"owner": clients["owner"]}, ids)
    at = evaluate(62, "2")
    current = events()
    assert len(current) == 2 and all(row["status"] == "ACTIVE" for row in current)
    critical = next(row for row in current if row["severity"] == "CRITICAL")
    assert critical["event_id"] != warning["event_id"]
    assert critical["notification_generation"] == warning["notification_generation"] == 1
    assert n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"], now=at)["sent"] == 2
    assert {(who, event["severity"]) for who, event in provider.calls[-2:]} == {
        (str(ids["owner"]), "CRITICAL"), (str(ids["peer"]), "CRITICAL"),
    }
    assert len(provider.calls) == 5
    with owner_connection() as connection:
        mute = connection.execute(
            "SELECT event_id,user_id,notification_generation FROM farm.pond_alert_mutes "
            "WHERE organization_id=%s",
            (ids["org"],),
        ).fetchall()
        assert mute == [(UUID(warning["event_id"]), ids["peer"], 1)]
        assert connection.execute(
            "SELECT available FROM farm.pond_alert_subscriptions "
            "WHERE organization_id=%s AND user_id=%s AND grant_id=%s",
            (ids["org"], ids["peer"], UUID(peer_grant)),
        ).fetchone() == (False,)
        assert connection.execute(
            "SELECT count(*) FROM farm.pond_alert_deliveries "
            "WHERE organization_id=%s AND event_id=%s AND status='SENT'",
            (ids["org"], UUID(critical["event_id"])),
        ).fetchone()[0] == 2


def test_recovered_short_alert_still_notifies_and_discloses_recovery(alerts_scene, tmp_path):
    ids, _, provider, service, _, _, clients = fixture(alerts_scene, tmp_path, status="RECOVERED")
    subscribe(clients, ids)
    assert n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"])["sent"] == 2
    assert all("曾" in row[1]["type_label"] and "现已恢复" in row[1]["type_label"] for row in provider.calls)


def test_concurrent_workers_do_not_double_send_and_unknown_not_retried(alerts_scene, tmp_path):
    ids, _, provider, service, _, _, clients = fixture(
        alerts_scene, tmp_path, error=n.WechatDeliveryError("SEND_RESULT_UNKNOWN", unknown=True)
    )
    subscribe(clients, ids)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"]), range(2)))
    assert len(provider.calls) == 2
    n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"])
    assert len(provider.calls) == 2
    with owner_connection() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.pond_alert_deliveries WHERE organization_id=%s "
                "AND status='UNKNOWN'",
                (ids["org"],),
            ).fetchone()[0]
            == 2
        )


def test_restart_keeps_unconfirmed_send_and_dispatches_remaining_recipient(alerts_scene, tmp_path):
    ids, repo, interrupted, service, _, box, clients = fixture(
        alerts_scene, tmp_path, error=SystemExit("本地模拟发送后进程退出")
    )
    subscribe(clients, ids)
    actor = {"user_id": ids["owner"]}
    with pytest.raises(SystemExit):
        n.dispatch_once(service, actor, ids["org"])
    assert len(interrupted.calls) == 1
    resumed = Provider()
    fresh = create_farm_app(repo.connect_factory, private_storage_root=tmp_path, local_test_mode=True,
                            alert_notification_provider=resumed).state.farm_service
    assert n.dispatch_once(fresh, actor, ids["org"])["sent"] == 1
    assert n.dispatch_once(fresh, actor, ids["org"])["attempted"] == 0
    assert len(resumed.calls) == 1 and interrupted.calls[0][0] != resumed.calls[0][0]
    with owner_connection() as c:
        deliveries = c.execute(
            "SELECT status,reason,retryable FROM farm.pond_alert_deliveries "
            "WHERE organization_id=%s AND outbox_id=%s ORDER BY status", (ids["org"], box)
        ).fetchall()
        assert deliveries == [("SENT", None, False), ("UNKNOWN", "SEND_RESULT_UNKNOWN", False)]
        assert c.execute(
            "SELECT status,last_error FROM farm.pond_alert_outbox WHERE outbox_id=%s", (box,)
        ).fetchone() == ("FAILED", "CHECK_DELIVERY_RESULTS")


def test_restart_after_confirmed_sends_preserves_sent_batch(alerts_scene, tmp_path):
    ids, _, provider, service, _, box, clients = fixture(alerts_scene, tmp_path)
    subscribe(clients, ids)
    actor = {"user_id": ids["owner"]}
    assert n.dispatch_once(service, actor, ids["org"])["sent"] == 2
    # 模拟进程在两份回执提交后、批次状态提交前退出的数据库状态。
    with owner_connection() as c:
        c.execute(
            "UPDATE farm.pond_alert_outbox SET status='PENDING',next_attempt_at=now() WHERE outbox_id=%s", (box,)
        )
    assert n.dispatch_once(service, actor, ids["org"])["attempted"] == 0
    assert len(provider.calls) == 2
    with owner_connection() as c:
        assert c.execute(
            "SELECT status,last_error FROM farm.pond_alert_outbox WHERE outbox_id=%s", (box,)
        ).fetchone() == ("SENT", None)


def test_demo_scope_and_configuration_and_unauthorized_mute(alerts_scene, tmp_path):
    ids, _, _, _, event, _, clients = fixture(alerts_scene, tmp_path)
    base = f"/api/iot/farm/v1/organizations/{ids['org']}"
    demo = clients["peer"].get(base + "/alert-center/demo")
    assert demo.status_code == 200, demo.text
    value = demo.json()["data"]
    assert value["mode"] == "DEMO_ONLY" and value["policy"]["sends_wechat"] is False
    assert {row["unit_id"] for row in value["items"]} == {str(ids["a"])}
    assert all(row["test_only"] and row["show_base_name"] is False for row in value["items"])
    assert value["location_context"]["single_base"]
    bad = clients["peer"].post(
        base + f"/alert-center/{event}/mute",
        json={"client_command_id": str(uuid4()), "notification_generation": 2},
    )
    assert bad.status_code == 409
    forbidden = clients["peer"].get(base + "/alert-center?unit_id=" + str(ids["b"]))
    assert forbidden.status_code == 404


def test_current_company_policy_disable_cancels_pending_dispatch(alerts_scene, tmp_path):
    ids, _, provider, service, _, _, clients = fixture(alerts_scene, tmp_path)
    subscribe(clients, ids)
    with owner_connection() as c:
        c.execute(
            "UPDATE farm.pond_alert_settings SET notification_policy=%s WHERE organization_id=%s",
            (Jsonb({"mode": "DISABLED"}), ids["org"]),
        )
    assert n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"])["attempted"] == 0
    assert provider.calls == []


def test_reject_during_send_cannot_be_revived_by_retryable_failure(alerts_scene, tmp_path):
    ids, _, provider, service, _, _, clients = fixture(alerts_scene, tmp_path)
    subscribe(clients, ids)

    def rejected_then_failed(*, openid, event):
        who = "owner" if openid == str(ids["owner"]) else "peer"
        base = f"/api/iot/farm/v1/organizations/{ids['org']}"
        response = clients[who].post(
            base + "/alert-notifications/subscriptions",
            json={"client_command_id": str(uuid4()), "template_results": {Provider.template_id: "reject"}},
        )
        assert response.status_code == 201
        raise n.WechatDeliveryError("WECHAT_45009", retryable=True)

    provider.send = rejected_then_failed
    n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"])
    with owner_connection() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.pond_alert_subscriptions WHERE organization_id=%s AND available",
                (ids["org"],),
            ).fetchone()[0]
            == 0
        )


def test_definite_unsent_error_preserves_grant_but_unknown_does_not(alerts_scene, tmp_path):
    ids, _, _, service, _, _, clients = fixture(
        alerts_scene, tmp_path, error=n.WechatDeliveryError("INVALID_EVENT")
    )
    subscribe(clients, ids)
    n.dispatch_once(service, {"user_id": ids["owner"]}, ids["org"])
    with owner_connection() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.pond_alert_subscriptions WHERE organization_id=%s AND available",
                (ids["org"],),
            ).fetchone()[0]
            == 2
        )


def test_location_uses_full_permission_scope_not_current_filter(alerts_scene, tmp_path):
    ids, _, _, _, _, _, clients = fixture(alerts_scene, tmp_path)
    base2, group2, pond2 = uuid4(), uuid4(), uuid4()
    with owner_connection() as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'第二基地','AQUACULTURE')",
            (base2, ids["org"], str(base2)),
        )
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,'二组')",
            (group2, ids["org"], base2),
        )
        c.execute(
            "INSERT INTO farm.production_units"
            "(unit_id,organization_id,station_id,group_id,unit_type,name,code) "
            "VALUES(%s,%s,%s,%s,'POND','1号塘','1')",
            (pond2, ids["org"], base2, group2),
        )
    url = f"/api/iot/farm/v1/organizations/{ids['org']}/alert-center?unit_id={ids['a']}"
    owner = clients["owner"].get(url).json()["data"]
    peer = clients["peer"].get(url).json()["data"]
    assert owner["location_context"]["single_base"] is False
    assert owner["items"][0]["show_base_name"] is True
    assert peer["location_context"]["single_base"] is True
    assert peer["items"][0]["show_base_name"] is False
    assert peer["items"][0]["location_label"] == "34号塘"
