"""平台运维的“程序版本”“接入排查”（迁移 141）：权限、查找、三段、默认名单、八种操作、回退。

只在显式指定的本机审计库运行；全部经真实后台 HTTP 入口和线上同一登录角色。
"""
# ruff: noqa: E501,F401,F811

import contextlib
import hashlib
import os
import secrets
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
import test_sensor_platform_139_postgres as models_139  # noqa: E402
from test_gateway_hardware_130_postgres import run_file  # noqa: E402
from test_pond_maps_postgres import isolated_scene, maps_scene  # noqa: E402
from test_sensor_initialization_postgres import data, setup_sensor_initial_scene  # noqa: E402

from huahai_iot_admin.security import token_hash  # noqa: E402
from huahai_iot_farm.device_state import DELAYED_AFTER, OFFLINE_AFTER  # noqa: E402

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "141_device_platform_ops.sql"
DOWN = NEXT / "rollback/141_device_platform_ops_down.sql"
LIST = "/device-platform/gateways"
VERSIONS = "/device-platform/gateway-versions"
CODES = [*models_139.CODES, "gateway:create", "gateway:activate"]
NOW, SILENT = timedelta(0), OFFLINE_AFTER + timedelta(minutes=5)
reason = models_139.reason


@pytest.fixture
def scene(maps_scene, monkeypatch):
    monkeypatch.setattr(models_139, "CODES", CODES)
    owner_dsn = conninfo_to_dict(Path(os.environ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE"]).read_text())
    admin_dsn = make_conninfo(**{**owner_dsn, "user": "huahai_admin_login"})
    with maps_scene.owner() as c:
        models_139.seed(c)
    s = setup_sensor_initial_scene(maps_scene, admin_dsn=admin_dsn)
    s.admin_dsn = admin_dsn
    s.owner, s.app, s.org = maps_scene.owner, s.client.app, s.ids["org"]
    s.mark = uuid4().hex[:10]
    with s.owner() as c:
        people = [
            models_139.account(c, platform=True),
            models_139.account(c, platform=True),
            models_139.account(c, s.org),
        ]
    s.platform, s.second, s.boss = (models_139.Person(s, *p) for p in people)
    with s.owner() as c:
        s.user, s.second_user = (
            str(c.execute("SELECT user_id FROM iam.admin_users WHERE login_name=%s", (p[0],)).fetchone()[0])
            for p in people[:2]
        )
    yield s
    s.client.close()
    clean(s)


def clean(s):
    """造的盒子全删掉：留着的话，别的用例的后台程序会领到这些会话和申请。"""
    mine = "gateway_id IN (SELECT gateway_id FROM iot.gateways WHERE node_id LIKE 'p141-%')"
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        for table in ("gateway_onboarding_events", "gateway_onboarding_actions"):
            c.execute(f"DELETE FROM iot.{table} WHERE session_id IN (SELECT id FROM iot.gateway_onboardings WHERE {mine})")
        c.execute(
            f"DELETE FROM iot.mqtt_request_decisions WHERE request_id IN (SELECT id FROM iot.mqtt_admin_requests WHERE {mine})"
        )
        for table in (
            "farm.gateway_pond_targets",
            *("iot." + name for name in (
                "gateway_onboardings", "mqtt_admin_requests", "mqtt_identities", "sensor_control_state",
                "channel_public_latest", "sensor_app_gateway_state", "sensor_app_gateway_capabilities",
                "sensors", "gateway_credentials", "gateways",
            )),
        ):  # fmt: skip
            c.execute(f"DELETE FROM {table} WHERE {mine}")


def box(s, name, *, phase="READY", ready=True, hello=None, reading=None, plan=True, auth="ACTIVE",
        credential=None, station=None, org=None, error=None):  # fmt: skip
    """放一台盒子；hello、reading 是“多久以前”，None 就是从来没有。"""
    gateway, node, uid = str(uuid4()), "p141-" + uuid4().hex, uuid4().hex[:24]
    station, org = station or s.ids["base"], org or s.org
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,display_name,serial_no,auth_status) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (gateway, station, "CODE-" + node, node, f"{name}{s.mark}", "SN-" + node, auth),
        )
        session = None
        if credential:
            c.execute(
                "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_status,"
                "source_policy,credential_version,expires_at) SELECT %s,%s,%s,%s,%s,'SYNCED',"
                "iot.mqtt_station_source_policy(%s),1,now()+interval '1 day'",
                (gateway, node, node, node, credential, station),
            )
        if phase:
            session = str(
                c.execute(
                    "INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,phase,key_hash,hardware_hash,"
                    "credential_version,error_code,ready_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() END) RETURNING id",
                    (gateway, station, s.ids["actor"], phase, secrets.token_hex(32),
                     hashlib.sha256(uid.encode()).hexdigest(), 1 if credential else None, error, ready),
                ).fetchone()[0]
            )  # fmt: skip
        if plan:
            c.execute(
                "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,"
                "onboarding_id) VALUES(%s,%s,%s,%s,%s,%s)",
                (org, station, s.ids["unit"], gateway, s.ids["actor"], session),
            )
        if hello is not None:
            c.execute(
                "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,boot_id,"
                "last_hello_at) VALUES(%s,%s,1,'n','b',now()-%s)",
                (gateway, node, hello),
            )
        if reading is not None:
            c.execute(
                "INSERT INTO iot.channel_public_latest(gateway_id,station_id,channel_id,config_revision,event_id,"
                "observed_at_ms,storage_ts_ms,frozen) SELECT %s,%s,'ch',1,gen_random_uuid(),at,at,'{}' "
                "FROM (SELECT (extract(epoch FROM now()-%s)*1000)::bigint AS at) t",
                (gateway, station, reading),
            )
    return SimpleNamespace(id=gateway, node=node, uid=uid, name=f"{name}{s.mark}", session=session)


def retire(s, b, disposition, org=None):
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        insert(
            c, "farm.collection_changes", organization_id=org or s.org, operation="CREATE", change_kind="RETIRE",
            occurred_at="now", submitted_by=s.s.ids["user"], original_author_id=s.s.ids["user"], reason=disposition,
            review_requirement="EXEMPT", payload={"disposition": disposition, "gateway_id": b.id},
            resources=[{"kind": "GATEWAY", "id": b.id}],
        )  # fmt: skip


def find(s, q, person=None, **params):
    return data((person or s.platform).get(LIST, q=q, **params))["items"]


def row(s, b):
    [item] = find(s, b.id)
    return item


def act(s, b, action, *, person=None, key=None, version=None, why="现场核对过", **extra):
    version = row(s, b)["version"] if version is None else version
    body = {"action": action, "version": version, "reason": why, **extra}
    return (person or s.platform).send("POST", f"{LIST}/{b.id}/actions", body, key)


def audits(s, b):
    with s.owner() as c:
        return c.execute(
            "SELECT context->>'reason_code',context->>'reason',actor_id FROM iot.audit_logs "
            "WHERE action='device.platform.action' AND object_id=%s ORDER BY occurred_at",
            (b.id,),
        ).fetchall()


def auth_status(s, b):
    with s.owner() as c:
        return c.execute("SELECT auth_status FROM iot.gateways WHERE gateway_id=%s", (b.id,)).fetchone()[0]


def test_only_platform_people(scene):
    s = scene
    b = box(s, "越权", hello=NOW)
    screen = insurer_screen(s)
    for person in (s.boss, screen):
        expected = "INSURER_SCREEN_ONLY" if person is screen else "ROLE_FORBIDDEN"
        assert reason(person.get(VERSIONS), 403) == expected
        assert reason(person.get(LIST), 403) == expected
        assert reason(act(s, b, "QUARANTINE", person=person, version=1), 403) == expected
    assert auth_status(s, b) == "ACTIVE"


def insurer_screen(s):
    login, password = "scr_" + secrets.token_hex(6), "Screen-" + secrets.token_urlsafe(12) + "1a"
    insurer = data(s.platform.send("POST", "/insurers", {"name": "合成保险" + s.mark}), 201)
    body = {"name": "会议室大屏", "login_name": login, "password": password}
    data(s.platform.send("POST", f"/insurers/{insurer['insurer_id']}/display-accounts", body), 201)
    return models_139.Person(s, login, password)


def test_find_by_any_number_across_companies_and_after_detach(scene):
    s = scene
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        org = str(
            c.execute(
                "INSERT INTO iot.organizations(name,status) VALUES(%s,'ACTIVE') RETURNING organization_id",
                ("别家" + s.mark,),
            ).fetchone()[0]
        )
        station = str(
            c.execute(
                "INSERT INTO iot.stations(organization_id,station_code,name,station_type,source_type,status) "
                "SELECT %s,%s,'别家基地',station_type,source_type,status FROM iot.stations WHERE station_id=%s RETURNING station_id",
                (org, "P141-" + s.mark, s.ids["base"]),
            ).fetchone()[0]
        )
    away = box(s, "拆回", hello=NOW, plan=False, station=station, org=org)
    retire(s, away, "DETACHED", org)
    box(s, "别的", hello=NOW)
    for q in (away.name, "SN-" + away.node, "CODE-" + away.node.upper(), away.uid, away.uid.upper(), away.id):
        [item] = find(s, q)
        assert (item["gateway_id"], item["organization_id"]) == (away.id, org), q
    assert (item["retirement"], item["unit_id"], item["problem"]) == ("DETACHED", None, None)
    assert away.uid not in str(item) and hashlib.sha256(away.uid.encode()).hexdigest() not in str(item)
    assert find(s, "%" + s.mark) == []  # 百分号只当普通字


def test_three_stages_point_at_the_broken_one(scene):
    s = scene
    cases = {
        "WRITTEN": box(s, "没写进去", phase="PROVISIONING", ready=False),
        "ONLINE": box(s, "没联网", phase="WAITING_DEVICE", ready=False),
        "DATA": box(s, "没数据", hello=NOW, reading=SILENT),
        None: box(s, "正常", hello=NOW, reading=NOW),
    }
    stages = {
        "WRITTEN": (False, False, False),
        "ONLINE": (True, False, False),
        "DATA": (True, True, False),
        None: (True, True, True),
    }
    for stopped_at, b in cases.items():
        item = row(s, b)
        assert (item["stopped_at"], tuple(item["stages"][k] for k in ("written", "online", "data"))) == (
            stopped_at,
            stages[stopped_at],
        )


def test_interrupted_write_is_not_written(scene):
    s = scene
    for phase in ("WAITING_DEVICE", "INSTALLING", "CANCELLED"):
        b = box(s, "写断了" + phase, phase=phase, ready=False, error="LOCAL_INSTALL_INTERRUPTED")
        with s.owner() as c:
            c.execute(
                "INSERT INTO iot.gateway_onboarding_events(session_id,source,previous_phase,phase,reason_code) "
                "VALUES(%s,'ADMIN','INSTALLING','WAITING_DEVICE','LOCAL_INSTALL_INTERRUPTED')",
                (b.session,),
            )
        item = row(s, b)
        assert (item["stopped_at"], item["stages"]["written"]) == ("WRITTEN", False), phase


def stop_credential(s, b, cause, *, expired=False):
    """凭据停掉以后库里的样子：人撤销会换成撤销那条申请，自然到期只改状态、申请还是原来那条。"""
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        request = insert(
            c, "iot.mqtt_admin_requests", station_id=s.ids["base"], gateway_id=b.id, actor_id=s.user,
            action=cause, reason="合成", status="APPLIED", reviewer_id=s.second_user, reviewed_at="now",
            review_note="合成", approved_expires_at="now", applied_at="now",
        )  # fmt: skip
        c.execute(
            "UPDATE iot.mqtt_identities SET status='REVOKED',approval_id=%s,"
            "expires_at=now()+%s*interval '1 day' WHERE gateway_id=%s",
            (request, -1 if expired else 1, b.id),
        )


def test_revoked_box_leaves_the_default_list_but_expired_one_stays(scene):
    s = scene
    revoked, late, expired = (
        box(s, n, hello=SILENT, credential="ACTIVE") for n in ("人撤销", "撤销后又过期", "自然到期")
    )
    half = box(s, "取消了没装成", phase="CANCELLED", ready=False, credential="REVOKED")
    before = row(s, expired)
    stop_credential(s, revoked, "REVOKE")
    stop_credential(s, late, "REVOKE", expired=True)
    stop_credential(s, expired, "ENROLL", expired=True)
    for b in (revoked, late):
        item = row(s, b)
        assert (item["auth_status"], item["problem"]) == ("REVOKED", None)
        assert not {"QUARANTINE", "RELEASE", "REISSUE", "REVOKE"} & set(item["actions"])
    item = row(s, expired)
    assert (item["auth_status"], item["problem"]) == (before["auth_status"], before["problem"]) == (
        "ACTIVE", "OFFLINE",
    )  # fmt: skip
    assert "QUARANTINE" in item["actions"]
    assert {i["gateway_id"] for i in find(s, s.mark, problem=True)} == {half.id, expired.id}
    # 没装成的凭据由收尾自动停掉，还能重新装，仍算没装完
    assert row(s, half)["auth_status"] == "ACTIVE"


def test_unfinished_box_cannot_be_quarantined(scene):
    s = scene
    for phase in ("DRAFT", "WAITING_DEVICE", "CANCELLED"):
        b = box(s, "装到一半" + phase, phase=phase, ready=False)
        before = row(s, b)["actions"]
        assert "QUARANTINE" not in before
        assert reason(act(s, b, "QUARANTINE"), 409) == "STATE_TRANSITION_INVALID"
        assert auth_status(s, b) == "ACTIVE" and row(s, b)["actions"] == before and audits(s, b) == []


def test_default_list_is_unfinished_and_offline_with_paging(scene):
    s = scene
    unfinished = box(s, "装一半", phase="PROVISIONING", ready=False)
    offline = box(s, "离线", hello=SILENT, reading=SILENT)
    online = box(s, "在线", hello=OFFLINE_AFTER - timedelta(minutes=5), reading=NOW)
    isolated = box(s, "已停", hello=SILENT, auth="QUARANTINED")
    seen, cursor = {}, None
    while True:
        page = data(s.platform.get(LIST, limit=1, **({"cursor": cursor} if cursor else {})))
        assert len(page["items"]) <= 1
        for item in page["items"]:
            assert item["gateway_id"] not in seen
            seen[item["gateway_id"]] = item["problem"]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert (seen[unfinished.id], seen[offline.id]) == ("INSTALLING", "OFFLINE")
    assert online.id not in seen and isolated.id not in seen
    assert {i["gateway_id"] for i in find(s, s.mark)} >= {unfinished.id, offline.id, online.id, isolated.id}
    assert {i["gateway_id"] for i in find(s, s.mark, problem=True)} == {unfinished.id, offline.id}


def test_offline_box_cannot_get_new_credentials(scene):
    s = scene
    quiet = DELAYED_AFTER + timedelta(minutes=5)
    for b in (box(s, "离线换", hello=SILENT, credential="ACTIVE"), box(s, "半天没动", hello=quiet, credential="ACTIVE")):
        item = row(s, b)
        assert "REISSUE" not in item["actions"] and item["reissue_blocked"] == "OFFLINE"
        assert reason(act(s, b, "REISSUE"), 409) == "DEVICE_OFFLINE"
    never = box(s, "没上线过", phase="WAITING_DEVICE", ready=False, hello=NOW, credential="ACTIVE")
    assert "REISSUE" not in row(s, never)["actions"]
    assert reason(act(s, never, "REISSUE"), 409) == "STATE_TRANSITION_INVALID"
    with s.owner() as c:
        assert c.execute(
            "SELECT count(*) FROM iot.mqtt_admin_requests WHERE gateway_id=%s", (never.id,)
        ).fetchone() == (0,)


def test_reissue_needs_a_second_person_and_can_be_cancelled(scene):
    s = scene
    b = box(s, "换凭据", hello=NOW, credential="ACTIVE")
    done = data(act(s, b, "REISSUE"))
    [ask] = done["gateway"]["requests"]
    assert (ask["action"], ask["status"], ask["can_approve"], ask["can_cancel"]) == (
        "ROTATE", "PENDING_REVIEW", False, True,
    )  # fmt: skip
    mine = {"request_id": ask["request_id"], "version": ask["version"]}
    assert reason(act(s, b, "APPROVE", **mine), 409) == "STATE_TRANSITION_INVALID"
    assert reason(act(s, b, "APPROVE", person=s.second, **{**mine, "version": 99}), 409) == "VERSION_CONFLICT"
    done = data(act(s, b, "APPROVE", person=s.second, **mine))
    [ask] = done["gateway"]["requests"]
    assert ask["status"] == "APPROVED"
    done = data(act(s, b, "CANCEL_REQUEST", request_id=ask["request_id"], version=ask["version"]))
    assert done["gateway"]["requests"][0]["status"] == "CANCELLED"
    assert [a[0] for a in audits(s, b)] == [
        "DEVICE_PLATFORM_REISSUE", "DEVICE_PLATFORM_APPROVE", "DEVICE_PLATFORM_CANCEL_REQUEST",
    ]  # fmt: skip


def test_quarantine_replays_once_and_checks_version(scene):
    s = scene
    b = box(s, "隔离", hello=NOW)
    version, key = row(s, b)["version"], uuid4().hex
    assert reason(act(s, b, "QUARANTINE", version=version + 1), 409) == "VERSION_CONFLICT"
    assert auth_status(s, b) == "ACTIVE"
    assert act(s, b, "QUARANTINE", why=" ").status_code == 422
    first = data(act(s, b, "QUARANTINE", key=key, version=version, why="盒子丢了"))
    assert first["gateway"]["auth_status"] == auth_status(s, b) == "QUARANTINED"
    assert data(act(s, b, "QUARANTINE", key=key, version=version, why="盒子丢了")) == first
    assert reason(act(s, b, "QUARANTINE", key=key, version=version, why="换了原因"), 409) == "IDEMPOTENCY_KEY_REUSED"
    assert audits(s, b) == [("DEVICE_PLATFORM_QUARANTINE", "盒子丢了", s.user)]


@contextlib.contextmanager
def simple_mode(s):
    """线上是简化管理模式，测试库默认没开。"""
    sql = "INSERT INTO iot.simple_device_management(singleton,enabled,reason) VALUES(true,%s,%s)"
    with s.owner() as c:
        before = c.execute("SELECT enabled,reason FROM iot.simple_device_management").fetchone()
        c.execute("DELETE FROM iot.simple_device_management")
        c.execute(sql, (True, "合成测试"))
    try:
        yield
    finally:
        with s.owner() as c:
            c.execute("DELETE FROM iot.simple_device_management")
            if before:
                c.execute(sql, before)


def test_revoke_is_approved_at_once_in_simple_mode(scene):
    s = scene
    b = box(s, "撤销", hello=SILENT, credential="ACTIVE")
    with simple_mode(s):
        done = data(act(s, b, "REVOKE", why="盒子被偷"))
    [ask] = done["gateway"]["requests"]
    assert (ask["action"], ask["status"], ask["request_id"]) == ("REVOKE", "APPROVED", done["request_id"])
    assert "REVOKE" not in done["gateway"]["actions"]
    assert audits(s, b) == [("DEVICE_PLATFORM_REVOKE", "盒子被偷", s.user)]


def test_retire_legacy_then_quarantine(scene):
    s = scene
    b = box(s, "旧登记", hello=NOW)
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,modbus_address,status) "
            "VALUES(%s,%s,41206,1,'ACTIVE'),(%s,%s,41206,2,'ACTIVE')",
            (b.id, s.mark + "-1", b.id, s.mark + "-2"),
        )
    item = row(s, b)
    assert [x["sensor_code"] for x in item["legacy_sensors"]] == [s.mark + "-1", s.mark + "-2"]
    assert "RETIRE_LEGACY" in item["actions"] and "QUARANTINE" not in item["actions"]
    assert reason(act(s, b, "QUARANTINE"), 409) == "GATEWAY_ACTIVE_SENSORS_PRESENT"
    item = data(act(s, b, "RETIRE_LEGACY", why="旧登记没用了"))["gateway"]
    assert item["legacy_sensors"] == [] and "QUARANTINE" in item["actions"]
    with s.owner() as c:
        assert c.execute(
            "SELECT count(*) FROM iot.sensors WHERE gateway_id=%s AND status='INACTIVE'", (b.id,)
        ).fetchone() == (2,)
    assert audits(s, b) == [("DEVICE_PLATFORM_RETIRE_LEGACY", "旧登记没用了", s.user)]


def legacy_credential(s, b):
    with s.owner() as c:
        c.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,"
            "valid_until,created_by) VALUES(%s,1,%s,'v1',now()-interval '1 day',now()+interval '1 day',%s)",
            (b.id, hashlib.sha256(b.id.encode()).hexdigest(), s.ids["actor"]),
        )


def second_approves(s, ask):
    """系统指定的审批人可能是库里别的平台账号，换成第二个人。"""
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iam.change_requests SET intended_applier_id=%s WHERE request_id=%s",
            (s.second_user, ask["request_id"]),
        )


def direct(s, person, sql, params):
    """绕过网页：拿这个人的登录会话、用后台登录角色直接调数据库函数。"""
    [token] = {c.value for c in person.http.cookies.jar if "session" in c.name}
    with psycopg.connect(s.admin_dsn) as c:
        c.execute("SELECT iam.authorize_request(%s,'gateway.activate',NULL,NULL)", (token_hash(token),))
        return c.execute(sql, params).fetchone()[0]


def test_one_platform_person_releases_in_simple_mode(scene):
    s = scene
    with simple_mode(s):
        b = box(s, "点错了", hello=NOW, credential="ACTIVE")
        data(act(s, b, "QUARANTINE", why="点错了"))
        item = row(s, b)
        assert item["auth_status"] == "QUARANTINED" and "RELEASE" in item["actions"]
        assert act(s, b, "RELEASE", why=" ").status_code == 422
        assert reason(act(s, b, "RELEASE", version=item["version"] - 1), 409) == "VERSION_CONFLICT"
        key = uuid4().hex
        first = data(act(s, b, "RELEASE", key=key, version=item["version"], why="盒子没问题"))
        assert first["gateway"]["auth_status"] == auth_status(s, b) == "ACTIVE"
        assert first["gateway"]["requests"] == [] and "RELEASE" not in first["gateway"]["actions"]
        assert first["gateway"]["version"] == item["version"] + 1
        assert data(act(s, b, "RELEASE", key=key, version=item["version"], why="盒子没问题")) == first
        assert row(s, b)["version"] == first["gateway"]["version"]
        assert audits(s, b) == [
            ("DEVICE_PLATFORM_QUARANTINE", "点错了", s.user), ("DEVICE_PLATFORM_RELEASE", "盒子没问题", s.user),
        ]  # fmt: skip
        old = box(s, "有旧凭据", hello=NOW, auth="QUARANTINED")
        legacy_credential(s, old)
        away = box(s, "拆回的", hello=NOW, auth="QUARANTINED", plan=False)
        retire(s, away, "DETACHED")
        for other in (old, away):
            data(act(s, other, "RELEASE"))
            assert auth_status(s, other) == "ACTIVE"


def test_release_refused_for_scrapped_revoked_and_unfinished(scene):
    s = scene
    scrapped = box(s, "报废", hello=NOW, auth="QUARANTINED", plan=False)
    retire(s, scrapped, "SCRAPPED")
    revoked = box(s, "撤销过", hello=NOW, auth="QUARANTINED", credential="ACTIVE")
    stop_credential(s, revoked, "REVOKE")
    half = box(s, "没装成", phase="CANCELLED", ready=False, auth="QUARANTINED")
    with simple_mode(s):
        for b in (scrapped, revoked, half):
            legacy_credential(s, b)
            assert "RELEASE" not in row(s, b)["actions"]
            assert reason(act(s, b, "RELEASE"), 409) == "STATE_TRANSITION_INVALID"
            assert auth_status(s, b) == "QUARANTINED" and audits(s, b) == []


def test_release_is_only_for_platform_people(scene):
    s = scene
    b = box(s, "别人来解除", hello=NOW, auth="QUARANTINED")
    with s.owner() as c:
        models_139.grants(c, s.ids["actor"], s.org, CODES)
    officer, version = models_139.Person(s, s.ids["login"], s.password), row(s, b)["version"]
    call = (
        "SELECT admin_rpc.platform_gateway_action(%s::uuid,'RELEASE',NULL,'越权',%s,%s,%s,%s)",
        (b.id, version, OFFLINE_AFTER, DELAYED_AFTER, Jsonb({"command_id": str(uuid4()), "audit_event": {}})),
    )
    with simple_mode(s):
        for person in (s.boss, officer, insurer_screen(s)):
            assert act(s, b, "RELEASE", person=person, version=version).status_code == 403
            with pytest.raises(psycopg.errors.RaiseException, match="FORBIDDEN|REQUIRED|DENIED"):
                direct(s, person, *call)
            assert auth_status(s, b) == "QUARANTINED" and audits(s, b) == []
        direct(s, s.platform, *call)  # 同样的调法，平台人员能成，说明上面是因为身份被拒
    assert auth_status(s, b) == "ACTIVE"


def test_direct_release_cancels_the_waiting_request(scene):
    s = scene
    b = box(s, "旧申请", hello=NOW, auth="QUARANTINED")
    legacy_credential(s, b)
    [ask] = data(act(s, b, "RELEASE"))["gateway"]["requests"]
    second_approves(s, ask)
    with simple_mode(s):
        done = data(act(s, b, "RELEASE", person=s.second))  # 不是提申请的那个人
        assert [(r["request_id"], r["status"], r["can_approve"]) for r in done["gateway"]["requests"]] == [
            (ask["request_id"], "CANCELLED", False)
        ]
        data(act(s, b, "QUARANTINE"))  # 再隔离以后，那条旧申请也不能把它放出来
    with s.owner() as c:
        payload_hash = c.execute(
            "SELECT payload_hash FROM iam.change_requests WHERE request_id=%s", (ask["request_id"],)
        ).fetchone()[0]
    mine = {"request_id": ask["request_id"], "version": ask["version"]}
    assert act(s, b, "APPROVE", person=s.second, **mine).status_code == 409
    for sql in (
        "SELECT admin_rpc.review_change_request(%s::uuid,%s::uuid,'APPROVE',%s,now(),%s)",
        "SELECT admin_rpc.apply_gateway_change_request(%s::uuid,%s::uuid,%s,NULL,NULL,now(),%s)",
    ):
        with pytest.raises(psycopg.errors.RaiseException, match="CHANGE_REQUEST_STATE_CONFLICT"):
            command = Jsonb({"route_key": "t141", "audit_event": {}})
            direct(s, s.second, sql, (ask["request_id"], s.second_user, payload_hash, command))
    assert auth_status(s, b) == "QUARANTINED"


def test_release_goes_through_the_two_person_change(scene):
    s = scene
    plain = box(s, "没有旧凭据", hello=NOW, auth="QUARANTINED")
    assert "RELEASE" not in row(s, plain)["actions"]
    assert reason(act(s, plain, "RELEASE"), 409) == "STATE_TRANSITION_INVALID"
    b = box(s, "解除隔离", hello=NOW, auth="QUARANTINED")
    legacy_credential(s, b)
    done = data(act(s, b, "RELEASE", why="盒子找回来了"))
    [ask] = done["gateway"]["requests"]
    assert (ask["kind"], ask["status"], ask["can_approve"]) == ("RELEASE", "PENDING_REVIEW", False)
    assert auth_status(s, b) == "QUARANTINED" and "RELEASE" not in done["gateway"]["actions"]
    mine = {"request_id": ask["request_id"], "version": ask["version"]}
    assert reason(act(s, b, "APPROVE", **mine), 409) == "STATE_TRANSITION_INVALID"
    second_approves(s, ask)
    done = data(act(s, b, "APPROVE", person=s.second, why="核对过是同一台", **mine))
    assert done["gateway"]["requests"][0]["status"] == "APPLIED"
    assert auth_status(s, b) == "ACTIVE"
    assert [a[:2] for a in audits(s, b)] == [
        ("DEVICE_PLATFORM_RELEASE", "盒子找回来了"), ("DEVICE_PLATFORM_APPROVE", "核对过是同一台"),
    ]  # fmt: skip


def test_restart_install(scene):
    s = scene
    b = box(s, "重新装", phase="CANCELLED", ready=False)
    item = row(s, b)
    assert item["onboarding"]["restartable"] is True and item["actions"][0] == "RESTART_INSTALL"
    done = data(act(s, b, "RESTART_INSTALL"))
    assert done["session_id"] not in (None, b.session)
    assert done["gateway"]["onboarding"]["phase"] == "DRAFT" and done["gateway"]["onboarding"]["mine"] is True
    assert "RESTART_INSTALL" not in done["gateway"]["actions"]


def test_versions_by_model(scene):
    s = scene
    latest, unknown = "9." + s.mark + ".2", box(s, "没报过", hello=NOW)
    old, new, gone = (box(s, n, hello=NOW, plan=n != "拆走的") for n in ("旧版", "新版", "拆走的"))
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        releases = version_rows(c, s, [old.id, gone.id], [new.id], "9." + s.mark + ".1", latest)
        odd = box(s, "没有安装包", hello=NOW)
        insert(c, "iot.sensor_app_gateway_state", gateway_id=odd.id, active_release_id=releases[0])
        insert(c, "iot.sensor_app_gateway_capabilities", gateway_id=odd.id, hardware="P141-X")
    groups = {g["hardware"]: g for g in data(s.platform.get(VERSIONS))}
    box_group = groups["ED2-V1"]
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        for table in ("gateway_install_bundles", "sensor_app_releases"):
            c.execute(f"DELETE FROM iot.{table} WHERE release_id=ANY(%s)", (releases,))
    assert (box_group["display_name"], box_group["latest_version"]) == ("ED2 V1", latest)
    assert box_group["up_to_date"] >= 1
    [item] = [x for x in box_group["behind"] if x["gateway_id"] in (old.id, new.id, gone.id)]
    assert (item["gateway_id"], item["organization_id"], item["name"], item["version"]) == (
        old.id, s.org, old.name, "9." + s.mark + ".1",
    )  # fmt: skip
    assert unknown.id in {x["gateway_id"] for x in groups[None]["unknown"]}
    assert groups["P141-X"]["latest_version"] is None and groups["P141-X"]["up_to_date"] == 0
    assert [(x["gateway_id"], x["version"]) for x in groups["P141-X"]["unknown"]] == [
        (odd.id, "9." + s.mark + ".1")
    ]


def version_rows(c, s, behind, current, old_version, new_version):
    """两版程序、各自的安装包；哪些盒子在用哪一版。"""
    made = []
    for version, boxes, age in ((old_version, behind, 1), (new_version, current, 0)):
        release = str(uuid4())
        made.append(release)
        insert(c, "iot.sensor_app_releases", release_id=release, version=version)
        c.execute(
            "UPDATE iot.sensor_app_releases SET registered_at=now()+interval '1 year'-%s WHERE release_id=%s",
            (timedelta(days=age), release),
        )
        firmware = c.execute(
            "SELECT vendor_firmware FROM iot.gateway_hardware_profiles WHERE hardware='ED2-V1' AND status='ACTIVE' LIMIT 1"
        ).fetchone()[0]
        insert(c, "iot.gateway_install_bundles", release_id=release, hardware="ED2-V1", vendor_firmware=firmware, manifest={})
        for gateway in boxes:
            insert(c, "iot.sensor_app_gateway_state", gateway_id=gateway, active_release_id=release)
            insert(c, "iot.sensor_app_gateway_capabilities", gateway_id=gateway, hardware="ED2-V1")
    return made


def insert(c, table, **values):
    """只为查询造行：没给的必填列按类型补一个合规的空值。"""
    schema, name = table.split(".")
    for column, kind in c.execute(
        "SELECT column_name,data_type FROM information_schema.columns WHERE table_schema=%s AND table_name=%s "
        "AND is_nullable='NO' AND column_default IS NULL AND is_identity='NO'",
        (schema, name),
    ).fetchall():
        if column not in values:
            values[column] = FILL[kind]()
    values = {k: Jsonb(v) if isinstance(v, (dict, list)) else v for k, v in values.items()}
    return c.execute(
        f"INSERT INTO {table}({','.join(values)}) VALUES({','.join(['%s'] * len(values))}) RETURNING *",
        tuple(values.values()),
    ).fetchone()[0]


FILL = {
    "uuid": lambda: str(uuid4()),
    "text": lambda: secrets.token_hex(32),
    "character": lambda: secrets.token_hex(32),
    "character varying": lambda: "1.0",
    "jsonb": list,
    "bytea": lambda: b"x",
    "integer": lambda: 1,
    "bigint": lambda: 1,
    "boolean": lambda: True,
    "timestamp with time zone": lambda: "now",
}


GRANTED = [
    "mqtt_admin_requests.action", "mqtt_admin_requests.id",
    "mqtt_identities.approval_id", "mqtt_identities.gateway_id", "mqtt_identities.status",
]  # fmt: skip


def test_up_down_up(scene):
    s = scene
    count = (
        "SELECT count(*) FROM pg_proc WHERE proname LIKE 'platform\\_gateway\\_%' OR proname='platform_person_name'"
    )
    with s.owner() as c:
        c.autocommit = True
        contract = "SELECT farm._history_contract_ok(),farm._history_contract_hash()"
        before = c.execute(contract).fetchone()
        for path, expected in ((DOWN, 0), (DOWN, 0), (UP, 6), (UP, 6)):
            c.execute(path.read_text(encoding="utf-8"))
            assert c.execute(count).fetchone()[0] == expected
            assert c.execute(
                "SELECT (SELECT array_agg(table_name||'.'||column_name ORDER BY table_name,column_name) FROM information_schema.column_privileges "
                "WHERE grantee='huahai_farm_iot_read_owner' AND table_name IN ('mqtt_identities','mqtt_admin_requests')),"
                "(SELECT count(*) FROM pg_policies WHERE policyname='farm_platform_ops_read')"
            ).fetchone() == ((GRANTED, 2) if expected else (None, 0))
        assert c.execute(contract).fetchone() == before
    assert find(s, s.mark) == []
