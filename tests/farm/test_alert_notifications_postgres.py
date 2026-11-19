"""只新审计库：真实权限/事务/订阅账/静音/并发，微信以内存服务商替身隔离。"""
# ruff: noqa: F811  -- pytest跨文件fixture必须导入，不是测试函数的普通形参覆盖。

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_pond_alerts_postgres import ROOT, alerts_scene, configure  # noqa: F401, F811

from huahai_iot_farm import alert_notifications as n
from huahai_iot_farm import create_farm_app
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
