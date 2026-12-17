"""接入凭据一年有效、在线盒子自动续、到期后延长（迁移 146）。

只在显式指定的本机审计库运行；最后一条另要 HUAI_MQTT_BROKER_TEST=1，用一次性的真 MQTT 服务器。
"""
# ruff: noqa: E501,F401,F811

import os
import secrets
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
import test_device_platform_141_postgres as ops
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from test_device_platform_141_postgres import NOW, act, audits, row, scene, simple_mode
from test_ed2_onboarding_postgres import Broker, WorkerTransaction
from test_ed2_onboarding_postgres import scene as onboarding_scene
from test_gateway_hardware_130_postgres import scene as hardware_scene
from test_gateway_multi_bus_131_postgres import scene as multi_bus_scene
from test_gateway_restart_138_postgres import half_installed, online
from test_gateway_restart_138_postgres import scene as install_scene
from test_pond_maps_postgres import isolated_scene, maps_scene
from test_sensor_initialization_postgres import data

from huahai_iot.credential_migration import _as_first_approved
from huahai_iot.mqtt_identity import ApprovedIdentity, Credential, MqttIdentityLifecycle
from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker
from huahai_iot.mqtt_storage import MQTTStoreRejected, PostgresMQTTStore

NEXT = ops.NEXT
UP = NEXT / "146_mqtt_credential_renewal.sql"
DOWN = NEXT / "rollback/146_mqtt_credential_renewal_down.sql"
DAY = timedelta(days=1)
reason = ops.reason


@pytest.fixture
def renewals(scene):
    s = scene
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED' WHERE organization_id=%s", (s.org,)
        )
        s.station, s.test_station = (
            str(
                c.execute(
                    "INSERT INTO iot.stations(organization_id,station_code,name,station_type,source_type,"
                    "data_truth,status) SELECT %s,%s,'续期基地',station_type,%s,%s,'ACTIVE' "
                    "FROM iot.stations WHERE station_id=%s RETURNING station_id",
                    (s.org, "P146-" + uuid4().hex, source, truth, s.ids["base"]),
                ).fetchone()[0]
            )
            for source, truth in (("DEVICE", "FIELD_UNVERIFIED"), ("TEST_GENERATOR", "TEST_ONLY"))
        )
    s.broker = Broker()
    dsn = Path(os.environ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE"]).read_text()
    s.as_role = lambda role: psycopg.connect(make_conninfo(dsn, options=f"-c role={role}"))
    s.service = MqttIdentityLifecycle(lambda: s.as_role("huahai_mqtt_provisioner"), s.broker)
    yield s
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        for table in ("mqtt_credential_renewals", "mqtt_device_admissions"):
            if c.execute("SELECT to_regclass(%s)", ("iot." + table,)).fetchone()[0]:
                c.execute(
                    f"DELETE FROM iot.{table} WHERE gateway_id IN "
                    "(SELECT gateway_id FROM iot.gateways WHERE node_id LIKE 'p141-%')"
                )


def credentialed(s, name, left, *, hello=NOW, source="DEVICE", policy="DIRECT_LOGIN", **extra):
    """一台凭据已经生效、还剩 left 的盒子，三处到期时间一致，MQTT 账号在假服务器里。"""
    station = s.station if source == "DEVICE" else s.test_station
    b = ops.box(s, name, hello=hello, credential="ACTIVE", station=station, **extra)
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        b.request = str(
            ops.insert(
                c, "iot.mqtt_admin_requests", station_id=station, gateway_id=b.id, actor_id=s.user,
                action="ENROLL", expected_version=0, reason="合成", source_policy=source, status="APPLIED",
                review_policy=policy, reviewer_id=s.user,
                reviewed_at=datetime.now(UTC) - 400 * DAY, review_note="合成", applied_at="now", approved_expires_at="tomorrow",
            )
        )  # fmt: skip
        c.execute(
            "UPDATE iot.mqtt_identities SET approval_id=%s,source_policy=%s WHERE gateway_id=%s",
            (b.request, source, b.id),
        )
        c.execute(
            "INSERT INTO iot.mqtt_device_admissions(request_id,gateway_id,station_id,organization_id,node_id,"
            "credential_version,approved_at,expires_at) SELECT %s,%s,%s,%s,%s,1,reviewed_at,now() "
            "FROM iot.mqtt_admin_requests WHERE id=%s",
            (b.request, b.id, station, s.org, b.node, b.request),
        )
    set_left(s, b, left)
    role = "hh-device-" + UUID(b.id).hex + "-v1"
    s.broker.clients[b.node] = {
        "clientid": b.node, "disabled": False, "groups": [], "roles": [{"rolename": role}],
    }  # fmt: skip
    return b


def set_left(s, b, left):
    """把三处到期时间一起改成还剩 left。"""
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        for table, column, key in PLACES:
            c.execute(f"UPDATE {table} SET {column}=now()+%s WHERE {key}=%s", (left, b.id))


PLACES = (
    ("iot.mqtt_identities", "expires_at", "gateway_id"),
    ("iot.mqtt_device_admissions", "expires_at", "gateway_id"),
    ("iot.mqtt_admin_requests", "approved_expires_at", "gateway_id"),
)


def left_days(s, b):
    """三处各还剩几天；不一致时集合里不止一个数。申请只看凭据现在用的那张，盒子名下可能还有撤销申请。"""
    with s.owner() as c:
        found = set(c.execute(
            "SELECT i.expires_at,a.expires_at,q.approved_expires_at FROM iot.mqtt_identities i "
            "JOIN iot.mqtt_device_admissions a ON a.request_id=i.approval_id "
            "JOIN iot.mqtt_admin_requests q ON q.id=i.approval_id WHERE i.gateway_id=%s", (b.id,),
        ).fetchone())
    assert len(found) == 1
    return (found.pop() - datetime.now(UTC)) / DAY


def renewal_rows(s, b):
    with s.owner() as c:
        return c.execute(
            "SELECT actor_id::text,broker_enable_needed,broker_enabled_at IS NOT NULL "
            "FROM iot.mqtt_credential_renewals WHERE gateway_id=%s ORDER BY created_at",
            (b.id,),
        ).fetchall()


def accepted(s, b):
    """收数程序认不认这台盒子：能走到解析报文那一步就是认。"""
    store = PostgresMQTTStore(lambda: s.as_role("huahai_mqtt"), allow_device=True)
    try:
        store.accept_raw(f"huahai/v1/devices/{b.node}/telemetry", b"{}")
    except MQTTStoreRejected as error:
        return error.reason_code in READ
    except ValueError:
        return True


READ = {"INVALID_PAYLOAD"}


def run_service(s):
    renewed, failed = s.service.renew()
    return renewed, failed + s.service.expire() + s.service.enable_recovered()


def test_new_approvals_last_one_year(renewals):
    s = renewals
    ids = []
    with simple_mode(s):
        ids.append(data(act(s, credentialed(s, "直接批", 100 * DAY), "REVOKE"))["request_id"])
    b = credentialed(s, "双人批", 100 * DAY)
    [ask] = [r for r in data(act(s, b, "REVOKE"))["gateway"]["requests"] if r["status"] == "PENDING_REVIEW"]
    data(act(s, b, "APPROVE", person=s.second, request_id=ask["request_id"], version=ask["version"]))
    ids.append(ask["request_id"])
    with s.owner() as c:
        for request in ids:
            assert c.execute(
                "SELECT status,approved_expires_at-reviewed_at BETWEEN '360 days' AND '367 days' "
                "FROM iot.mqtt_admin_requests WHERE id=%s",
                (request,),
            ).fetchone() == ("APPROVED", True)


def test_first_install_lasts_one_year_and_password_file_still_matches(install_scene, monkeypatch):
    """真走一遍装机；续期、到期、延长、重新启用也都用线上同样的数据库角色。"""
    s = install_scene
    _, (state, box) = half_installed(s, monkeypatch)
    gateway = state["gateway_id"]

    def current():
        return s.conn.execute(
            "SELECT i.approval_id,i.node_id,i.username,i.client_id,i.credential_version,i.expires_at,"
            "a.expires_at,q.approved_expires_at,i.status FROM iot.mqtt_identities i "
            "JOIN iot.mqtt_device_admissions a ON a.request_id=i.approval_id "
            "JOIN iot.mqtt_admin_requests q ON q.id=i.approval_id WHERE i.gateway_id=%s",
            (gateway,),
        ).fetchone()

    first = current()
    assert 360 * DAY < first[5] - datetime.now(UTC) < 367 * DAY

    def move(days):
        s.conn.execute("SET LOCAL session_replication_role=replica")
        for table, column, key in PLACES:
            s.conn.execute(f"UPDATE {table} SET {column}=now()+%s WHERE {key}=%s", (days * DAY, gateway))
        s.conn.execute("SET LOCAL session_replication_role=origin")

    def desired(found):
        return ApprovedIdentity(UUID(gateway), *found[:6], source_policy="DEVICE")

    # 假装这份密码文件就是按“还剩 29 天”那次批准写的
    move(29)
    vault = s.provisioner.vault
    (vault.directory / f"{first[0]}.json").unlink()
    password = vault.get_or_create(desired(current()))
    service = MqttIdentityLifecycle(
        lambda: WorkerTransaction(s.conn, "huahai_mqtt_provisioner"), s.provisioner.broker
    )
    assert service.renew() == ([], [])  # 还没装成的不续，凭据由收尾停掉
    assert online(s, state, box) == (True, "READY")
    assert service.renew() == ([], [])  # 装好后还没打过招呼
    s.conn.execute(
        "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,boot_id,"
        "last_hello_at) VALUES(%s,%s,1,'n','b',now())",
        (gateway, first[1]),
    )
    assert service.renew() == ([gateway], [])
    renewed = current()
    assert renewed[5] == renewed[6] == renewed[7] and renewed[5] - datetime.now(UTC) > 360 * DAY
    with pytest.raises(ValueError, match="frozen approval"):
        vault.get_or_create(desired(renewed))
    with WorkerTransaction(s.conn, "huahai_mqtt_provisioner") as c:
        original = _as_first_approved(c, desired(renewed))
        wrong = _as_first_approved(c, ApprovedIdentity(
            UUID(gateway), renewed[0], renewed[1], renewed[2], "other", renewed[4], renewed[5],
            source_policy="DEVICE",
        ))  # fmt: skip
    assert vault.get_or_create(original) == password
    with pytest.raises(ValueError, match="frozen approval"):
        vault.get_or_create(wrong)  # 别的字段照样核对


def test_automatic_renewal_conditions(renewals):
    s = renewals
    due = credentialed(s, "该续", 29 * DAY)
    by_reading = credentialed(s, "只有读数", 29 * DAY, hello=None, reading=timedelta(hours=1))
    same = {
        "还早": credentialed(s, "还早", 31 * DAY),
        "离线": credentialed(s, "离线", 29 * DAY, hello=timedelta(hours=25)),
        "盒子时间跑到以后": credentialed(s, "时钟", 29 * DAY, hello=None, reading=timedelta(hours=-5)),
        "隔离": credentialed(s, "隔离", 29 * DAY, auth="QUARANTINED"),
        "停用": credentialed(s, "停用", 29 * DAY, auth="REVOKED"),
        "没装成": credentialed(s, "没装成", 29 * DAY, phase="WAITING_DEVICE", ready=False),
        "测试来源": credentialed(s, "测试来源", 29 * DAY, source="TEST_ONLY"),
        "试点审批": credentialed(s, "试点", 29 * DAY, policy="PILOT_ADMIN"),
        "有申请": credentialed(s, "有申请", 29 * DAY),
        "报废": credentialed(s, "报废", 29 * DAY, plan=False),
    }
    ops.retire(s, same["报废"], "SCRAPPED")
    revoked = credentialed(s, "撤销", 29 * DAY)
    ops.stop_credential(s, revoked, "REVOKE")
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        ops.insert(
            c, "iot.mqtt_admin_requests", station_id=s.station, gateway_id=same["有申请"].id,
            actor_id=s.user, action="ROTATE", reason="合成", source_policy="DEVICE", expected_version=1,
            status="PENDING_REVIEW",
        )  # fmt: skip
        pending = "SELECT status FROM iot.mqtt_identities WHERE gateway_id=%s"
    renewed, failed = s.service.renew()
    assert set(renewed) == {due.id, by_reading.id} and failed == []
    for b in (due, by_reading):
        assert 360 < left_days(s, b) < 367 and accepted(s, b)
        assert renewal_rows(s, b) == [(None, False, False)]
    for name, b in same.items():
        assert renewal_rows(s, b) == [], name
        with s.owner() as c:
            days = (
                c.execute("SELECT expires_at FROM iot.mqtt_identities WHERE gateway_id=%s", (b.id,)).fetchone()[0]
                - datetime.now(UTC)
            ) / DAY
        assert days < 32, name
    assert renewal_rows(s, revoked) == []
    with s.owner() as c:
        assert c.execute(pending, (revoked.id,)).fetchone() == ("REVOKED",)
        [found] = c.execute(
            "SELECT actor_type,context->>'approval_id',context#>>'{before,identity_expires_at}'<"
            "context#>>'{after,identity_expires_at}' FROM iot.audit_logs "
            "WHERE action='mqtt.credential.extend' AND object_id=%s",
            (due.id,),
        ).fetchall()
    assert found == ("SYSTEM", due.request, True)
    assert s.service.renew() == ([], [])


def test_only_the_function_can_move_the_three_dates(renewals):
    s = renewals
    b = credentialed(s, "直接改", 29 * DAY)
    for role in ("huahai_mqtt_provisioner", None):
        for table, column, key in PLACES:
            with s.owner() as c, pytest.raises(psycopg.Error):
                if role:
                    c.execute(f"SET LOCAL ROLE {role}")
                c.execute(f"UPDATE {table} SET {column}={column}+interval '1 day' WHERE {key}=%s", (b.id,))
    assert 28 < left_days(s, b) < 30
    for role in ("huahai_mqtt", "huahai_farm_runtime", "huahai_admin_login", "huahai_mqtt_provisioner"):
        with s.as_role(role) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT iot.mqtt_extend_identity(%s,NULL,'越权',gen_random_uuid())", (b.id,))
    for role in ("huahai_mqtt", "huahai_farm_runtime", "huahai_admin_login", "huahai_admin_data_rpc_owner"):
        with s.as_role(role) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT iot.mqtt_extend_identity_auto(%s)", (b.id,))
    # 同一事务里有续期记录，也只放行那个时间，顺手改别的列不行
    for change in ("expires_at='{new}',node_id='x'", "expires_at='{new}'::timestamptz+interval '1 day'"):
        with s.owner() as c, pytest.raises(psycopg.Error, match="immutable|read only"):
            new = c.execute(
                "INSERT INTO iot.mqtt_credential_renewals(gateway_id,approval_id,old_expires_at,new_expires_at,"
                "reason) SELECT gateway_id,request_id,expires_at,expires_at+interval '1 year','合成' "
                "FROM iot.mqtt_device_admissions WHERE gateway_id=%s RETURNING new_expires_at",
                (b.id,),
            ).fetchone()[0]
            c.execute(
                f"UPDATE iot.mqtt_device_admissions SET {change.format(new=new)} WHERE gateway_id=%s", (b.id,)
            )


def test_extend_after_expiry_turns_the_mqtt_account_back_on(renewals):
    s = renewals
    b, early = credentialed(s, "到期", -DAY), credentialed(s, "还没到", 60 * DAY)
    assert not accepted(s, b)
    assert run_service(s) == ([], [])
    assert s.broker.clients[b.node]["disabled"] is True
    item = row(s, b)
    assert (item["credential_state"], "EXTEND" in item["actions"]) == ("EXPIRED", True)
    done = data(act(s, b, "EXTEND", why="现场要继续用"))["gateway"]
    assert done["credential_state"] == "OK" and "EXTEND" not in done["actions"]
    assert 360 < left_days(s, b) < 367
    assert audits(s, b) == [("DEVICE_PLATFORM_EXTEND", "现场要继续用", s.user)]
    # 数据库先提交，账号由到期服务随后启用；服务器一时连不上就下一轮再来
    assert s.broker.clients[b.node]["disabled"] is True
    assert renewal_rows(s, b) == [(s.user, True, False)]
    client = s.broker.clients.pop(b.node)
    assert run_service(s) == ([], [b.id])
    s.broker.clients[b.node] = client
    assert run_service(s) == ([], [])
    assert client["disabled"] is False and accepted(s, b)
    assert renewal_rows(s, b) == [(s.user, True, True)]

    assert row(s, early)["credential_state"] == "OK" and "EXTEND" not in row(s, early)["actions"]
    assert reason(act(s, early, "EXTEND"), 409) == "STATE_TRANSITION_INVALID"
    assert act(s, b, "REISSUE").status_code == 422


def test_revoked_is_never_extended_or_enabled(renewals):
    s = renewals
    b = credentialed(s, "撤销过", -DAY)
    run_service(s)
    data(act(s, b, "EXTEND"))
    ops.stop_credential(s, b, "REVOKE", expired=True)  # 延长以后、账号启用以前被人撤销
    assert run_service(s) == ([], []) and s.broker.clients[b.node]["disabled"] is True
    item = row(s, b)
    assert (item["credential_state"], item["credential_expires_at"]) == ("REVOKED", None)
    assert "EXTEND" not in item["actions"]
    assert reason(act(s, b, "EXTEND"), 409) == "STATE_TRANSITION_INVALID"
    with s.as_role("huahai_admin_data_rpc_owner") as c:
        assert c.execute(
            "SELECT iot.mqtt_extend_identity(%s,%s,'合成',gen_random_uuid())", (b.id, s.user)
        ).fetchone() == ("NOT_ELIGIBLE",)


def ask_revoke(s, b, status, *, version=1):
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        decided = status not in {"PENDING_REVIEW", "CANCELLED"}
        return ops.insert(
            c, "iot.mqtt_admin_requests", station_id=s.station, gateway_id=b.id, actor_id=s.user,
            action="REVOKE", expected_version=version, reason="盒子丢了", source_policy="DEVICE", status=status,
            review_policy="DIRECT_LOGIN", reviewer_id=s.user if decided else None,
            reviewed_at="now" if decided else None, approved_expires_at="tomorrow" if decided else None,
        )  # fmt: skip


def test_a_failed_revoke_still_stops_renewal_and_extension(renewals, tmp_path):
    s = renewals
    online = credentialed(s, "撤销没做成", 29 * DAY)
    stopped = credentialed(s, "撤销没做成已到期", -DAY)
    for b in (online, stopped):
        ask_revoke(s, b, "FAILED")
    assert run_service(s) == ([], [])
    assert renewal_rows(s, online) == [] and 28 < left_days(s, online) < 30
    for b, state in ((online, "EXPIRING"), (stopped, "EXPIRED")):
        item = row(s, b)
        assert item["credential_state"] == state and "EXTEND" not in item["actions"]
        assert [(r["action"], r["status"]) for r in item["requests"]][0] == ("REVOKE", "FAILED")
        assert reason(act(s, b, "EXTEND"), 409) == "STATE_TRANSITION_INVALID"
        with s.as_role("huahai_admin_data_rpc_owner") as c:  # 不靠按钮挡，函数自己也拒绝
            assert c.execute(
                "SELECT iot.mqtt_extend_identity(%s,%s,'合成',gen_random_uuid())", (b.id, s.user)
            ).fetchone() == ("NOT_ELIGIBLE",)
    assert run_service(s) == ([], []) and s.broker.clients[stopped.node]["disabled"] is True
    with simple_mode(s):
        for b in (online, stopped):
            assert "REVOKE" in row(s, b)["actions"]
            assert data(act(s, b, "REVOKE"))["gateway"]["requests"][0]["status"] == "APPROVED"
    worker = MQTTProvisionWorker(
        lambda: s.as_role("huahai_mqtt_provisioner"), s.broker, FileCredentialVault(tmp_path / "vault")
    )
    for _ in range(2):
        assert worker.process_once()["status"] == "APPLIED"
    for b in (online, stopped):
        assert row(s, b)["credential_state"] == "REVOKED" and s.broker.clients[b.node]["disabled"] is True


def test_rejected_cancelled_and_older_revokes_do_not_count(renewals):
    s = renewals
    boxes = [credentialed(s, "撤销" + n, 29 * DAY) for n in ("驳回", "取消", "上一版")]
    for b, status, version in zip(boxes, ("REJECTED", "CANCELLED", "FAILED"), (1, 1, 0), strict=True):
        ask_revoke(s, b, status, version=version)
        assert "EXTEND" in row(s, b)["actions"]
    renewed, failed = run_service(s)
    assert set(renewed) == {b.id for b in boxes} and failed == []


def test_account_stays_off_while_a_revoke_is_open_or_failed(renewals):
    s = renewals
    b = credentialed(s, "延长后又撤销", -DAY)
    run_service(s)
    data(act(s, b, "EXTEND"))
    request = ask_revoke(s, b, "PENDING_REVIEW")
    for status in ("PENDING_REVIEW", "APPROVED", "APPLYING", "FAILED"):
        with s.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute(
                "UPDATE iot.mqtt_admin_requests SET status=%s,reviewer_id=actor_id,reviewed_at=now(),"
                "approved_expires_at=now()+interval '1 day' WHERE id=%s",
                (status, request),
            )
        assert run_service(s) == ([], []) and s.broker.clients[b.node]["disabled"] is True, status
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.mqtt_admin_requests SET status='CANCELLED' WHERE id=%s", (request,))
    assert run_service(s) == ([], []) and s.broker.clients[b.node]["disabled"] is False


def test_extend_is_not_offered_when_it_would_be_refused(renewals):
    s = renewals
    b = credentialed(s, "白给按钮", 29 * DAY)
    assert "EXTEND" in row(s, b)["actions"]
    for table, column, good, bad, key, value in (
        ("iot.mqtt_identities", "sync_status", "SYNCED", "FAILED", "gateway_id", b.id),
        ("iot.stations", "status", "ACTIVE", "MAINTENANCE", "station_id", s.station),
        ("iot.organizations", "status", "ACTIVE", "SUSPENDED", "organization_id", s.org),
    ):
        offered = []
        for wanted in (bad, good):
            with s.owner() as c:
                c.execute("SET LOCAL session_replication_role=replica")
                c.execute(f"UPDATE {table} SET {column}=%s WHERE {key}=%s", (wanted, value))
            offered.append("EXTEND" in row(s, b)["actions"])
        assert offered == [False, True], table


def test_reviewer_account_only_matters_before_it_takes_effect(renewals):
    s = renewals
    b = credentialed(s, "审批人走了", 60 * DAY)
    valid = "SELECT iot.mqtt_request_review_valid(%s)"
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iam.admin_users SET status='DISABLED' WHERE user_id=%s", (s.user,))
        waiting = ops.insert(
            c, "iot.mqtt_admin_requests", station_id=s.station, gateway_id=b.id, actor_id=s.user,
            action="ROTATE", expected_version=1, reason="合成", source_policy="DEVICE", status="APPROVED",
            review_policy="DIRECT_LOGIN", reviewer_id=s.user, reviewed_at="now", review_note="合成",
            approved_expires_at="tomorrow",
        )  # fmt: skip
        assert c.execute(valid, (b.request,)).fetchone() == (True,)
        assert c.execute(valid, (waiting,)).fetchone() == (False,)
    assert accepted(s, b)


def test_everyone_at_once(renewals):
    s = renewals
    b = credentialed(s, "一起点", -DAY)
    version = row(s, b)["version"]
    jobs = [
        lambda: act(s, b, "EXTEND", version=version).status_code,
        lambda: act(s, b, "EXTEND", version=version, person=s.second).status_code,
        lambda: run_service(s)[1],
        lambda: run_service(s)[1],
    ]
    with ThreadPoolExecutor(4) as pool:
        assert [f.result() for f in [pool.submit(job) for job in jobs]] == [200, 200, [], []]
    assert run_service(s) == ([], [])
    assert len(renewal_rows(s, b)) == 1 and 360 < left_days(s, b) < 367
    assert s.broker.clients[b.node]["disabled"] is False and accepted(s, b)


def test_renewal_never_interrupts_ingest(renewals):
    s = renewals
    b = credentialed(s, "边收边续", 29 * DAY)
    stop, refused = threading.Event(), []

    def ingest():
        while not stop.is_set():
            if not accepted(s, b):
                refused.append(1)

    with ThreadPoolExecutor(2) as pool:
        running = [pool.submit(ingest) for _ in range(2)]
        try:
            done = 0
            for _ in range(25):
                done += s.service.renew() == ([b.id], [])
                set_left(s, b, 29 * DAY)
        finally:
            stop.set()
        [job.result() for job in running]
    assert done >= 20 and refused == []


def test_farm_side_sees_its_own_boxes(renewals):
    s = renewals
    boxes = {
        "OK": credentialed(s, "正常", 60 * DAY), "EXPIRING": credentialed(s, "快到期", 29 * DAY),
        "EXPIRED": credentialed(s, "到期", -DAY), "REVOKED": credentialed(s, "撤销", 60 * DAY),
        "NONE": ops.box(s, "没凭据", phase="DRAFT", ready=False),
    }  # fmt: skip
    ops.stop_credential(s, boxes["REVOKED"], "REVOKE")
    half = credentialed(s, "没装成", 29 * DAY, phase="CANCELLED", ready=False)
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.mqtt_identities SET status='REVOKED' WHERE gateway_id=%s", (half.id,))
    with s.as_role("huahai_farm_runtime") as c:
        read = "SELECT gateway_id::text,credential_state,credential_expires_at FROM farm.gateway_credential_expiry()"
        assert c.execute(read).fetchall() == []
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(uuid4()),))
        assert c.execute(read).fetchall() == []
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (s.org,))
        found = {r[0]: r[1:] for r in c.execute(read).fetchall()}
    for state, b in {**boxes, "NONE ": half}.items():
        assert found[b.id][0] == state.strip() == row(s, b)["credential_state"]
        assert (found[b.id][1] is None) == (state.strip() in {"REVOKED", "NONE"})


OBJECTS = """SELECT md5(string_agg(p.oid::regprocedure::text||md5(prosrc)||proowner::text||
  (SELECT string_agg(x::text,',' ORDER BY x::text) FROM unnest(proacl) x),'|' ORDER BY p.oid::regprocedure::text))
  FROM pg_proc p WHERE pronamespace::regnamespace::text IN ('iot','iam','farm','admin_rpc')"""


def test_up_down_up_keeps_renewed_boxes_online(renewals):
    s = renewals
    auto, script = credentialed(s, "续过", 29 * DAY), credentialed(s, "脚本续过", 300 * DAY)
    gone, waiting = credentialed(s, "审批人走了", 60 * DAY), credentialed(s, "等启用", -DAY)
    s.service.renew()
    s.service.expire()
    data(act(s, waiting, "EXTEND"))
    with s.owner() as c:
        c.execute(
            "INSERT INTO iot.audit_logs(trace_id,actor_type,actor_id,action,object_type,object_id,context) "
            "VALUES(gen_random_uuid(),'SYSTEM','script','mqtt.credential.extend','mqtt_identity',%s,%s)",
            (script.id, Jsonb({
                "approval_id": script.request,
                "before": {"identity_expires_at": "2026-12-31T00:00:00+00:00"},
            })),
        )  # fmt: skip
    down, up = DOWN.read_text(encoding="utf-8"), UP.read_text(encoding="utf-8")
    with s.owner() as c:
        c.autocommit = True
        contract = "SELECT farm._history_contract_ok(),farm._history_contract_hash()"
        before, applied = c.execute(contract).fetchone(), c.execute(OBJECTS).fetchone()
        with pytest.raises(psycopg.errors.RaiseException, match="等着重新启用"):
            c.execute(down)
        c.execute("ROLLBACK")
        assert s.service.enable_recovered() == []
        c.execute(up)
        assert c.execute(OBJECTS).fetchone() == applied and c.execute(contract).fetchone() == before
        try:
            c.execute(down)
            rolled_back = c.execute(OBJECTS).fetchone()
            c.execute(down)
            assert c.execute(OBJECTS).fetchone() == rolled_back != applied
            assert c.execute(contract).fetchone() == before
            assert c.execute(
                "SELECT count(*) FROM pg_proc WHERE prosrc LIKE '%%mqtt_renewal_allows%%' "
                "OR proname LIKE 'mqtt\\_extend%%' OR proname='gateway_credential_expiry'"
            ).fetchone() == (0,)
            for b in (auto, script, gone, waiting):
                assert accepted(s, b), b.name
            assert s.service.renew() == ([], [])  # 新代码碰到回退后的库：不续，也不报错
            due = credentialed(s, "回退后", 29 * DAY)
            assert "EXTEND" not in row(s, due)["actions"]
            assert reason(act(s, due, "EXTEND"), 409) == "STATE_TRANSITION_INVALID"
            with s.owner() as d:  # 回退时有在用的盒子审批人停用了，也不能断线
                d.execute("SET LOCAL session_replication_role=replica")
                d.execute("UPDATE iam.admin_users SET status='DISABLED' WHERE user_id=%s", (s.user,))
            c.execute(up)
            c.execute(down)
            assert accepted(s, gone)
        finally:
            c.execute(up)
        assert c.execute(OBJECTS).fetchone() == applied
        assert c.execute(
            "SELECT old_expires_at='2026-12-31T00:00:00+00:00' FROM iot.mqtt_credential_renewals WHERE gateway_id=%s",
            (script.id,),
        ).fetchall() == [(True,)]


@pytest.mark.skipif(os.getenv("HUAI_MQTT_BROKER_TEST") != "1", reason="要一次性的真 MQTT 服务器")
def test_expiry_service_against_a_real_broker(renewals, monkeypatch, tmp_path, capsys):
    s = renewals
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from test_mqtt_broker import Client, main

    from huahai_iot import mqtt_identity_expiry as cli
    from huahai_iot.mqtt_identity import DynamicSecurityBroker, IdentitySyncError

    b = credentialed(s, "真服务器", 29 * DAY)

    def hook(port, ca, **kwargs):
        control, password = kwargs["control"], secrets.token_urlsafe(32)
        request, response = "$CONTROL/dynamic-security/v1", "$CONTROL/dynamic-security/v1/response"
        acls = [("publishClientSend", request), ("publishClientReceive", response), ("subscribeLiteral", response)]
        control({"command": "createRole", "rolename": "t146",
                 "acls": [{"acltype": kind, "topic": topic, "allow": True} for kind, topic in acls]})  # fmt: skip
        control({"command": "createClient", "username": "t146", "clientid": "t146", "password": password,
                 "roles": [{"rolename": "t146"}]})  # fmt: skip
        secret = Credential.generate()
        broker = DynamicSecurityBroker("localhost", port, ca, "t146", password, "t146")
        desired = ApprovedIdentity(
            UUID(b.id), UUID(b.request), b.node, b.node, b.node, 1, datetime.now(UTC) + DAY, source_policy="DEVICE"
        )
        MqttIdentityLifecycle(None, broker)._broker_apply(desired, secret, True)
        broker.close()
        monkeypatch.setattr(cli, "postgres_connection_factory", lambda *a: s.service.connect)
        monkeypatch.setattr(cli, "read_secret_file", lambda *a, **k: password)
        monkeypatch.setattr(sys, "argv", [
            "expiry", "--host", "localhost", "--port", str(port), "--ca-file", str(ca), "--username", "t146",
            "--client-id", "t146", "--password-file", "unused",
        ])  # fmt: skip
        live = Client(port, ca, b.node, secret.value, b.node)
        assert live.reason == 0
        assert cli.main() == 0 and left_days(s, b) > 360
        assert not live.disconnected.wait(1)  # 续期时盒子不掉线
        set_left(s, b, -DAY)
        assert cli.main() == 0 and live.disconnected.wait(8)
        live.close()
        data(act(s, b, "EXTEND"))
        blocked = Client(port, ca, b.node, secret.value, b.node)
        assert blocked.reason != 0
        blocked.close()
        assert cli.main() == 0
        again = Client(port, ca, b.node, secret.value, b.node)  # 原来的密码，盒子不用动
        assert again.reason == 0 and accepted(s, b)
        again.close()
        assert password not in capsys.readouterr().out

    main(hook)
